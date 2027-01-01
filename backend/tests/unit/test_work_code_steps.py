"""HRP-1383: a breakdown marks the step the description says code does -
``by_code`` and ``code_name`` from the first call to the applied step. What
the mark then does is ``coverage.compute``'s (HRP-1324, HRP-1416)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from app.modules.ai import llm_client
from app.modules.demo.seed_data_work import WORK_CONTAINERS, preset_breakdown
from app.modules.primitives import catalog_data
from app.modules.public_check import service as public_check
from app.modules.work import _examples, coverage, prompts, service, tasks
from app.modules.work.schemas import (
    CODE_NAME_MAX,
    DecomposedStep,
    DecompositionSchema,
    ReclassifyRequest,
    StepClassification,
    StepCreate,
    StepUpdate,
)

from tests.unit._work_factories import _container
from tests.unit._work_factories import no_mapping_enqueue as _quiet
from tests.unit._work_factories import seeded as _seeded

no_mapping_enqueue = _quiet
seeded = _seeded


@pytest.fixture(autouse=True)
def no_result_cache(monkeypatch):
    async def _miss(_key):
        return None

    async def _forget(_key, _payload):
        return None

    monkeypatch.setattr(tasks, "_cached_breakdown", _miss)
    monkeypatch.setattr(tasks, "_remember_breakdown", _forget)


def _model(*steps):
    """The model's two answers. A step: what the first call says of it, the
    codes and the responsibility the second one gives it."""

    def _answer(*_args, schema=None, **_kwargs):
        if schema is DecompositionSchema:
            return schema.model_validate(
                {
                    "steps": [
                        {
                            "title": f"Step {n}",
                            "hours_per_run": 1,
                            "runs_per_year": 12,
                            **said,
                        }
                        for n, (said, _codes, _resp) in enumerate(steps, start=1)
                    ]
                }
            )
        return schema.model_validate(
            {
                "steps": [
                    {
                        "primitives": codes,
                        "responsibility": responsibility,
                        # Not asked for: an answer that carries them anyway
                        # must not overwrite the first call's.
                        "by_code": False,
                        "code_name": "SQL",
                        "evidence": [],
                    }
                    for _said, codes, responsibility in steps
                ]
            }
        )

    return _answer


async def _broken_down(db, tenant, user, session_factory, *steps, container=None):
    """A breakdown run by the worker and applied: the payload's steps and
    the coverage rows, in order, and the container."""
    c = container or await _container(db, tenant, user)
    sess = await service.create_session(db, tenant.id, user.id, c.id)
    with patch.object(llm_client, "generate_json", side_effect=_model(*steps)):
        result = await tasks.execute_session(session_factory, sess.id)
    assert result["status"] == "ready"
    await db.refresh(sess)
    await service.apply_session(
        db, tenant.id, sess.id, idempotency_key=uuid.uuid4().hex, force=True
    )
    rows = (await coverage.compute(db, tenant.id, c.id))["steps"]
    return sess.payload["steps"], rows, c


def _mark(step) -> tuple[bool, str | None]:
    return step["by_code"], step["code_name"]


PYTHON = {"by_code": True, "code_name": "Python"}


class TestTheAnswer:
    def test_absent_or_null_is_no_code(self):
        for said in ({}, {"by_code": None}, {"by_code": None, "code_name": None}):
            step = DecomposedStep(title="t", **said)
            assert (step.by_code, step.code_name) == (False, None), said

    def test_an_odd_flag_is_read_not_refused(self):
        for value, read in (
            (True, True),
            ("true", True),
            (" True ", True),
            (False, False),
            ("false", False),
            ("", False),
            ("Python", False),
            (["yes"], False),
        ):
            assert DecomposedStep(title="t", by_code=value).by_code is read, value

    def test_a_name_without_the_flag_is_dropped(self):
        for said in ({}, {"by_code": None}, {"by_code": False}):
            assert (
                DecomposedStep(title="t", code_name="Python", **said).code_name is None
            )

    def test_a_name_is_put_on_one_line_and_cut_not_refused(self):
        def name(value):
            return DecomposedStep(title="t", by_code=True, code_name=value).code_name

        assert name("  Python ") == "Python"
        assert name("sync\norders\r\n.py") == "sync orders .py"
        assert name("a\u2028b\u2029c\x00d\te") == "a b c d e"
        assert name("x" * 500) == "x" * CODE_NAME_MAX
        # Cut in a space: no trailing one is left.
        assert name("x" * (CODE_NAME_MAX - 1) + " y") == "x" * (CODE_NAME_MAX - 1)
        # Invisible characters and lone surrogates go, alone or in a name.
        assert name("\u202ePy\u200bthon\ud800\ufeff") == "Python"
        for empty in (None, "", "  \n ", "\u200b", "\ud800", 3, ["Python"]):
            assert name(empty) is None, empty
        # What is stored is what the panel would take by hand.
        for value in ("a\u2028b\x00c", "x" * 500):
            assert StepUpdate(code_name=name(value)).code_name == name(value)

    def test_the_second_call_carries_neither_field(self):
        assert not {"by_code", "code_name"} & set(StepClassification.model_fields)

    async def test_a_name_in_another_script_is_kept_as_written(self):
        """The name is quoted from the source, so it is no evidence of the
        language the steps came back in, and costs no retry."""
        name = "\u0421\u0432\u0435\u0440\u043a\u0430"
        steps = [DecomposedStep(title="Export the data", by_code=True, code_name=name)]
        dumped = [s.model_dump() for s in steps]
        assert dumped[0]["code_name"] == name
        assert tasks._in_content_language(dumped, "en")


class TestThePrompt:
    def test_the_rule_names_what_is_code_and_what_is_not(self):
        system = prompts.build_system_prompt(catalog_data.PRIMITIVES)
        for phrase in (
            "- `by_code`: true only when the source says outright",
            "a script, a program written for it, a macro, a scheduled (cron) job",
            "a software robot (RPA) that works in the systems",
            "a scenario built in n8n, Make or Zapier",
            "a person who starts it or checks the result afterwards does not change",
            # Its hours: a script takes no person's time, and 0 is no estimate.
            "the time the same work would take a person by hand",
            "in doubt false",
            "a person who does the work in Excel, with SQL or in a system",
            "a ready-made system or service that does the step by itself",
            "a bot that talks to people, an AI assistant or a model - that is AI",
            "a step whose result is code",
            "a wish or a plan to automate the step later",
            "- `code_name`: only with `by_code` true",
            "exactly as the source writes it, never translated",
            '"script", "program", "robot" or "macro" alone is not a name',
            # The step stays in scope: the operation's own code.
            "it gets the code of that operation by the conventions, not an empty list",
        ):
            assert phrase in system, phrase

    def test_the_second_call_is_told_it_has_neither_field(self):
        task = prompts.classify_system_blocks(catalog_data.PRIMITIVES)[1]
        assert (
            "no `hours_per_run`, `runs_per_year`, `phase`, `by_code` or `code_name`"
            in task
        )

    def test_one_example_shows_the_mark_and_its_description_says_so(self):
        marked = [
            (question["description"], step)
            for question, answer in _examples.EXAMPLES
            for step in answer["steps"]
            if "by_code" in step or "code_name" in step
        ]
        assert [_mark(step) for _d, step in marked] == [(True, "Python")]
        description, step = marked[0]
        assert "a Python script then logs the outcome" in description
        assert step["primitives"], "a code step is in scope"

    def test_the_same_text_is_asked_again_under_the_new_prompt(self, monkeypatch):
        def key():
            return tasks.breakdown_cache_key(
                {"type": "process", "title": "T", "description": "D"},
                tenant_id="t",
                language="English.",
                model="m",
                catalog="c",
            )

        assert prompts.PROMPT_VERSION == "v2work.v17"
        now = key()
        monkeypatch.setattr(prompts, "PROMPT_VERSION", "v2work.v16")
        assert key() != now


class TestTheAppliedStep:
    async def test_code_does_the_step_the_description_gives_to_code(
        self, db, tenant, user, seeded, session_factory
    ):
        payload, rows, _c = await _broken_down(
            db,
            tenant,
            user,
            session_factory,
            (PYTHON, ["P1"], "none"),
            ({"by_code": True}, ["P1"], "none"),
            ({}, ["P1"], "none"),
        )
        assert [_mark(s) for s in payload] == [
            (True, "Python"),
            (True, None),
            (False, None),
        ]
        assert [_mark(r) for r in rows] == [_mark(s) for s in payload]
        assert all(r["agent"] for r in rows)
        assert [r["code_does"] for r in rows] == [True, True, False]

    async def test_a_checked_step_is_drafted_by_code(
        self, db, tenant, user, seeded, session_factory
    ):
        _payload, rows, _c = await _broken_down(
            db,
            tenant,
            user,
            session_factory,
            (PYTHON, ["P1"], "formal"),
            (PYTHON, ["P1"], "regulatory"),
        )
        for row in rows:
            assert (row["mode"], row["code_does"]) == ("review_required", True)
            assert _mark(row) == (True, "Python")
            assert coverage.bucket_of(row) == "to_review"

    async def test_the_mark_is_kept_and_silent_without_an_ai_role(
        self, db, tenant, user, seeded, session_factory
    ):
        """People's by its codes (P6), or an AI step no role takes (P5+P9):
        stored past the check a PATCH makes, and nothing follows from it."""
        _payload, rows, _c = await _broken_down(
            db,
            tenant,
            user,
            session_factory,
            (PYTHON, ["P6"], "none"),
            (PYTHON, ["P5", "P9"], "none"),
        )
        judged, roleless = rows
        assert judged["mode"] == "blocked_judgment"
        assert roleless["mode"] in coverage.CANDIDATE_MODES
        assert roleless["agent"] is None
        for row in rows:
            assert _mark(row) == (True, "Python")
            assert row["code_does"] is False
            assert coverage.bucket_of(row) == "stays"

    async def test_a_new_breakdown_replaces_the_marks_made_by_hand(
        self, db, tenant, user, seeded, session_factory
    ):
        c = await _container(db, tenant, user)
        old = await service.create_step(
            db, tenant.id, c.id, StepCreate(title="Old", primitive_codes=["P1"])
        )
        await service.update_step(
            db, tenant.id, old["id"], StepUpdate(by_code=True, code_name="Go")
        )
        _payload, rows, _c = await _broken_down(
            db,
            tenant,
            user,
            session_factory,
            ({}, ["P1"], "none"),
            (PYTHON, ["P1"], "none"),
            container=c,
        )
        assert [_mark(r) for r in rows] == [(False, None), (True, "Python")]

    async def test_not_done_by_code_takes_the_mark_off(
        self, db, tenant, user, seeded, session_factory
    ):
        _payload, rows, c = await _broken_down(
            db, tenant, user, session_factory, (PYTHON, ["P1"], "none")
        )
        assert not {"bots", "instructions"} & set(rows[0]["open_items"])
        # What the panel's "Not done by code" sends.
        await service.update_step(
            db,
            tenant.id,
            rows[0]["step_id"],
            StepUpdate(by_code=False, code_name=None, manual_agent_id=None),
        )
        (row,) = (await coverage.compute(db, tenant.id, c.id))["steps"]
        assert (*_mark(row), row["code_does"]) == (False, None, False)
        assert {"bots", "instructions"} <= set(row["open_items"])

    async def test_a_reclassification_neither_sets_nor_clears_the_mark(
        self, db, tenant, user, seeded, session_factory
    ):
        steps = ((PYTHON, ["P1"], "none"), ({}, ["P1"], "none"))
        _payload, rows, c = await _broken_down(
            db, tenant, user, session_factory, *steps
        )
        for row, said in zip(rows, steps, strict=True):
            with patch.object(llm_client, "generate_json", side_effect=_model(said)):
                await service.reclassify_step(
                    db,
                    tenant.id,
                    row["step_id"],
                    ReclassifyRequest(comment="A script does it"),
                )
        rows = (await coverage.compute(db, tenant.id, c.id))["steps"]
        assert [_mark(r) for r in rows] == [(True, "Python"), (False, None)]


def test_the_demo_preset_carries_no_mark():
    presets = [spec for spec in WORK_CONTAINERS if spec.get("preset_steps")]
    assert presets
    for spec in presets:
        payload = preset_breakdown(spec, "en")
        assert payload is not None
        assert not any("by_code" in step for step in payload["steps"])


async def test_the_public_check_shows_the_same_page(
    db, tenant, user, seeded, session_factory
):
    """The result page of a marked breakdown is the one of the same steps
    unmarked: the hours, the shares and every frozen step."""
    pages = []
    for said in (PYTHON, {}):
        steps = [(said, codes, "none") for codes in (["P1"], ["P1"], ["P5"], ["P6"])]
        _payload, rows, c = await _broken_down(
            db, tenant, user, session_factory, *steps
        )
        assert rows[0]["code_does"] is bool(said)
        computed = await coverage.compute(
            db, tenant.id, c.id, people=False, hours_need_role=False
        )
        stored = {
            s["id"]: SimpleNamespace(**s)
            for s in await service.list_steps(db, tenant.id, c.id)
        }
        catalog = {
            p["code"]: (p["kind"], p["ai_verdict"]) for p in catalog_data.PRIMITIVES
        }
        page = public_check.build_result(computed, stored, catalog, {"hourly_rate": 50})
        pages.append(page.model_dump())
    assert pages[0]["hours"]["moves"] > 0
    assert pages[0] == pages[1]
