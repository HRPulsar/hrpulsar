"""HRP-755 / HRP-775: AI decomposition sessions — one active run per
container, the worker's two phases (split, then classify the fixed list)
with their happy and failure paths, the reaper, idempotent apply, the
comment-driven reclassification of one step, and the few-shot corpus
staying English and on-catalog."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from app.core import billing_hooks
from app.core.errors import AppError
from app.modules.ai import llm_client
from app.modules.company.subject_areas import SUBJECT_AREAS
from app.modules.primitives import catalog_data
from app.modules.work import _examples, coverage, prompts, service, tasks
from app.modules.work.models import WorkDecompositionSession, WorkStep
from app.modules.work.schemas import (
    PHASE_MAX,
    ContainerCreate,
    DecomposedStep,
    DecompositionSchema,
    ReclassifyRequest,
    SessionRead,
    StepClassification,
    StepCreate,
    StepUpdate,
)
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Phase one (split): the codes here are the first guess the second phase
# replaces - deliberately wrong, so a test that sees them knows phase two
# did not run.
_PAYLOAD = {
    "steps": [
        {
            "title": "Intake of the request through a structured form",
            # HRP-1280: the split names the stage; the third step names none.
            "phase": "Intake",
            "primitives": ["P5"],
            "responsibility": "none",
            "output_type": "draft",
        },
        {
            "title": "Signature by the authorised signatory",
            "phase": "Sign-off",
            "primitives": ["P6"],
            "responsibility": "none",
            "output_type": "draft",
        },
        {
            "title": "Check against the playbook",
            "primitives": ["P4"],
            "responsibility": "none",
            "output_type": "draft",
            "hours_per_run": 2,
            "runs_per_year": 250,
        },
    ]
}
# Phase two (classify): one entry per step, in order, with the evidence
# per code (HRP-776).
_CLASSES = {
    "steps": [
        {
            "primitives": ["P1"],
            "responsibility": "none",
            "output_type": "draft",
            # HRP-1281: the business function, from this call.
            "subject_area": "legal",
            "evidence": [
                {"code": "P1", "quote": "logs the request", "confidence": 0.9}
            ],
        },
        # No capability, no evidence - but the key is there: the schema
        # requires it since v2work.v8, so an answer shaped like the split
        # examples fails validation instead of landing without confidence.
        {
            "primitives": [],
            "responsibility": "regulatory",
            "output_type": "external_change",
            "evidence": [],
        },
        # P99 is not in the catalog: dropped with its evidence, the step is
        # kept. P2 is a guess below the tentative threshold.
        {
            "primitives": ["P2", "P99"],
            "responsibility": "none",
            "output_type": "draft",
            # Not a key of the list: no area, the paid answer stands.
            "subject_area": "Retail",
            "evidence": [
                {"code": "P2", "quote": "against our playbook", "confidence": 0.6},
                {"code": "P99", "quote": "x", "confidence": 1.0},
                {"code": "P2", "quote": "a duplicate is ignored", "confidence": 0.1},
            ],
        },
    ]
}


def _ok(*_args, schema=None, **_kwargs):
    """Answers by the schema asked for: the split or the classification."""
    if schema is DecompositionSchema:
        return schema.model_validate(_PAYLOAD)
    return schema.model_validate(_CLASSES)


def _fail(*_args, **_kwargs):
    raise RuntimeError("synthetic LLM outage")


@pytest.fixture
async def primitives(db: AsyncSession):
    await db.execute(catalog_data.seed_insert())
    await db.commit()


@pytest.fixture(autouse=True)
def no_result_cache(monkeypatch):
    """HRP-921: the worker answers a text it has broken down before from
    Redis, which outlives a test run - and every container here has the
    same text. The cache's own tests are in test_work_tasks_generation.py."""

    async def _miss(_key):
        return None

    async def _forget(_key, _payload):
        return None

    monkeypatch.setattr(tasks, "_cached_breakdown", _miss)
    monkeypatch.setattr(tasks, "_remember_breakdown", _forget)


async def _container(db: AsyncSession, tenant, user, **overrides):
    data = ContainerCreate(
        **{
            "type": "process",
            "title": "Contract review",
            "description": "Legal reviews every counterparty contract before signature.",
            **overrides,
        }
    )
    return await service.create_container(db, tenant.id, data, user_id=user.id)


class TestCorpus:
    def test_examples_are_english_and_on_catalog(self):
        codes = {p["code"] for p in catalog_data.PRIMITIVES}
        for question, answer in _examples.EXAMPLES:
            assert question["title"] and question["description"]
            assert answer["steps"], question["title"]
            for step in answer["steps"]:
                assert set(step["primitives"]) <= codes, step
                assert step["responsibility"] in prompts.RESPONSIBILITIES
                assert step["output_type"] in prompts.OUTPUT_TYPES
        # Cyrillic anywhere in backend/** fails the public sync guard
        # (scripts/sync_repos.sh); the translated corpus is the file most
        # likely to pick some up.
        modules = Path(_examples.__file__).parent.parent
        for path in list(modules.glob("work/*.py")) + list(
            modules.glob("primitives/*.py")
        ):
            assert not re.search(r"[\u0400-\u04ff]", path.read_text()), path.name

    def test_examples_show_the_phase_rule(self):
        """HRP-1280: the few-shot answers are what the model copies - every
        step named a stage, one stage a run of steps, 2 to 6 of them."""
        for question, answer in _examples.EXAMPLES:
            phases = [step["phase"] for step in answer["steps"]]
            assert all(p and len(p.split()) <= 3 for p in phases), question["title"]
            runs = [p for i, p in enumerate(phases) if i == 0 or p != phases[i - 1]]
            assert len(runs) == len(set(runs)), question["title"]
            assert 2 <= len(runs) <= 6, question["title"]
        system = prompts.build_system_prompt(catalog_data.PRIMITIVES)
        assert "`phase`: a short name, one to three words" in system
        assert prompts.PROMPT_VERSION == "v2work.v17"

    def test_the_classification_takes_a_known_area_and_drops_the_rest(self):
        """HRP-1281: a key off the list, in another case or empty costs the
        step its area, not the paid answer."""
        base = {"evidence": []}
        assert StepClassification(**base, subject_area=" Sales ").subject_area == (
            "sales"
        )
        # A label written out instead of its key is still that key.
        for near in ("Customer support", "customer-support", " CUSTOMER_SUPPORT"):
            assert StepClassification(**base, subject_area=near).subject_area == (
                "customer_support"
            )
        for odd in ("retail", "", None, 3, "Data & analytics"):
            assert StepClassification(**base, subject_area=odd).subject_area is None
        assert StepClassification(**base).subject_area is None

    def test_the_classify_task_names_every_area_and_the_examples_use_them(self):
        task = prompts.classify_system_blocks(catalog_data.PRIMITIVES)[1]
        assert all(f"`{key}`" in task for key in SUBJECT_AREAS)
        used = {s["subject_area"] for _q, a in _examples.EXAMPLES for s in a["steps"]}
        assert None in used and used - {None} <= set(SUBJECT_AREAS)
        assert prompts.PROMPT_VERSION == "v2work.v17"

    def test_a_reclassification_request_says_what_the_comment_may_do(self):
        """HRP-1328: the comment gives codes to a step that had none, changes
        the output type and may be quoted - said in the request, so the
        breakdown's own classification prompt is what it was. Every
        reclassification carries a comment, so the request also says what a
        comment does not do: the conventions' empty list stands."""
        container = {"type": "process", "title": "T", "description": "D", "goal": None}
        steps = [{"title": "One"}, {"title": "Send it"}]
        commented = prompts.build_classify_user_prompt(
            container, steps, only=1, comment="A bot sends it"
        )
        for phrase in (
            "Comment from the company on this step: A bot sends it",
            "counts as part of this step's description",
            # When, how often, which of our own people and with what tool
            # change nothing...
            "the conventions hold as they are, their empty list included",
            "which of the company's own people does it",
            "changes nothing in the codes",
            "a person using a tool or a service is still the doer",
            # ...and the comment changes the codes three ways, each by the
            # conventions. One: it describes work - an open list.
            "The comment changes the codes in three cases",
            "it describes work done in the step",
            "any work the conventions give a code to",
            "even where the title alone would get an empty list",
            # Two: it says the step is no work with a capability - codes go.
            "only a signature under a decision already made, or an approval "
            "made by an outside party",
            "an empty list, even where the title alone would get codes",
            # Three: a program as the doer - on a step that would stay empty
            # and is no signature or approval; a step with codes keeps them.
            "only for a step the conventions would leave with an empty list",
            "a step that has codes keeps them whatever runs it",
            "unless the step is a signature or an approval",
            "a script, a bot or another program carries the step out on its own",
            "the code of that operation by the conventions",
            "`output_type`: `draft` when the comment says the result stays inside",
            "A comment that says neither leaves it",
            # One evidence rule, for the description and the comment together.
            "a verbatim fragment of the description or of the comment",
            "a code you can tie to a fragment of neither gets confidence 0.5 or lower",
        ):
            assert phrase in commented, phrase
        # Which code an operation gets is the conventions' to say: the rules
        # name none of the catalog's, so no code here can drift from it.
        named = [
            p["code"]
            for p in catalog_data.PRIMITIVES
            if re.search(rf"\b{re.escape(p['code'])}\b", prompts._COMMENT_RULES)
        ]
        assert named == []
        # No comment, no rules: the whole list, or one step asked for again.
        for plain in (
            prompts.build_classify_user_prompt(container, steps),
            prompts.build_classify_user_prompt(container, steps, only=1),
        ):
            assert "the comment" not in plain
        task = prompts.classify_system_blocks(catalog_data.PRIMITIVES)[1]
        assert "would get an empty list" not in task
        # The task block keeps its own wording of the rule the request restates.
        assert (
            "A code you cannot tie to a fragment of the description gets "
            "confidence 0.5 or lower" in task
        )
        assert prompts.PROMPT_VERSION == "v2work.v17"

    def test_a_phase_is_trimmed_and_cut_not_refused(self):
        """A paid answer is not failed over a stage name: blank is none and
        an over-long one is cut where a hand-typed one is refused."""
        step = {"title": "t"}
        assert DecomposedStep(**step, phase="  Intake ").phase == "Intake"
        assert DecomposedStep(**step, phase="  ").phase is None
        assert DecomposedStep(**step, phase="x" * 200).phase == "x" * PHASE_MAX
        assert StepUpdate(phase=" Close ").phase == "Close"
        assert StepUpdate(phase="").phase is None
        with pytest.raises(ValidationError):
            StepCreate(title="t", phase="x" * (PHASE_MAX + 1))

    def test_system_prompt_lists_every_code_and_the_rules(self):
        system = prompts.build_system_prompt(catalog_data.PRIMITIVES)
        for p in catalog_data.PRIMITIVES:
            assert f"- {p['code']} - " in system
        for phrase in (
            "do not improve",
            "empty list where the conventions say so",
            "kind: boundary",
            "property of the step",
            # rounds 2-3 (decision 2026-09-09): sign-off inside the step,
            # responsibility hints; since v2work.v9 (HRP-961) the code
            # boundaries come from the conventions module - approval on
            # the merits is P6, people by judgment are P8, posting is P3,
            # registering from documents is P1
            "stays inside that step",
            "chooses on the merits and answers for the risk is P6",
            "party outside the company",
            "Choosing a person by skills, load and relationships",
            "a category, a level, a queue, an account - is P3",
            "Moving fields from a document or a conversation into a system is P1",
            "`formal` when someone other than the doer",
            "Example 6 output",
        ):
            assert phrase in system, phrase
        # HRP-775: the second pass carries the same rules plus the task
        # that pins the list.
        classify = prompts.build_classify_system_prompt(catalog_data.PRIMITIVES)
        assert classify.startswith(system)
        assert "exactly one entry per step" in classify
        user = prompts.build_classify_user_prompt(
            {"type": "process", "title": "T", "description": "D", "goal": None},
            [{"title": "One", "description": "first"}, {"title": "Two"}],
            only=1,
            comment="It is a supplier conversation",
        )
        assert "1. One - first\n2. Two" in user
        assert "Classify only step 2: Two" in user
        assert "Comment from the company on this step: It is a supplier" in user
        assert "Classify all 2 steps" in prompts.build_classify_user_prompt(
            {"title": "T"}, [{"title": "One"}, {"title": "Two"}]
        )
        # The few-shot corpus must not contradict the rules it accompanies.
        for _question, answer in _examples.EXAMPLES:
            for step in answer["steps"]:
                if "P7" in step["primitives"]:
                    assert "manager" not in step["title"].lower(), step["title"]


class TestSessions:
    async def test_one_active_per_container(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        first = await service.create_session(db, tenant.id, user.id, c.id)
        assert first.status == "pending"
        assert first.base_snapshot["container"]["title"] == "Contract review"
        assert first.params["billing_action"] == "work_decomposition.start"
        # The rollback of the refused insert expires every loaded row, the
        # fixtures included; keep plain ids around.
        tenant_id, user_id, container_id, first_id = tenant.id, user.id, c.id, first.id

        with pytest.raises(HTTPException) as exc:
            await service.create_session(db, tenant_id, user_id, container_id)
        assert exc.value.status_code == 409

        await service.cancel_session(db, tenant_id, first_id)
        second = await service.create_session(db, tenant_id, user_id, container_id)
        assert second.id != first_id

        # A drafted run nobody applied holds the slot with its own message.
        second.status = "ready"
        await db.commit()
        with pytest.raises(HTTPException) as exc:
            await service.create_session(db, tenant_id, user_id, container_id)
        assert (
            exc.value.detail == AppError("work_decomposition_pending_apply", 409).detail
        )

    async def test_archived_container_takes_no_session(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        c.status = "archived"
        await db.commit()
        with pytest.raises(HTTPException) as exc:
            await service.create_session(db, tenant.id, user.id, c.id)
        assert exc.value.status_code == 409

    async def test_needs_a_description(self, db, tenant, user, primitives):
        # The API refuses a blank one (HRP-1055); a row from before may lack it.
        c = await _container(db, tenant, user)
        for legacy in (None, "   "):
            c.description = legacy
            await db.commit()
            with pytest.raises(HTTPException) as exc:
                await service.create_session(db, tenant.id, user.id, c.id)
            assert exc.value.status_code == 422

    async def test_the_read_keeps_the_price_to_itself(
        self, db, tenant, user, primitives
    ):
        """``params`` carries the price pinned for the charge; that is our
        bookkeeping, not something a reader of the breakdown is shown."""
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id, cost=12.5)
        assert sess.params["cost"] == 12.5
        assert SessionRead.model_validate(sess).params == {
            "billing_action": service.BILLING_ACTION_START
        }

    async def test_cancel_revokes_the_task(
        self, db, tenant, user, primitives, monkeypatch
    ):
        from app.core import celery_app as celery_module

        revoked: list[str] = []
        monkeypatch.setattr(
            celery_module.celery.control,
            "revoke",
            lambda task_id, **kw: revoked.append(task_id),
        )
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        sess.celery_task_id = "task-1"
        await db.commit()
        cancelled = await service.cancel_session(db, tenant.id, sess.id)
        assert cancelled.status == "cancelled"
        assert cancelled.phase is None
        assert revoked == ["task-1"]
        # Idempotent: a second cancel neither fails nor revokes again.
        await service.cancel_session(db, tenant.id, sess.id)
        assert revoked == ["task-1"]


class TestWorker:
    async def test_ready_payload_keeps_only_catalog_codes(
        self, db, tenant, user, primitives, session_factory
    ):
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        with patch.object(llm_client, "generate_json", side_effect=_ok):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "ready"
        await db.refresh(sess)
        assert sess.status == "ready"
        assert sess.llm_model
        steps = sess.payload["steps"]
        # Codes, responsibility and output type come from phase two; the
        # titles and the scales from phase one.
        assert [s["primitives"] for s in steps] == [["P1"], [], ["P2"]]
        assert steps[1]["responsibility"] == "regulatory"
        assert steps[1]["output_type"] == "external_change"
        assert [s["title"] for s in steps] == [s["title"] for s in _PAYLOAD["steps"]]
        assert (steps[2]["hours_per_run"], steps[2]["runs_per_year"]) == (2, 250)
        assert (steps[0]["hours_per_run"], steps[0]["runs_per_year"]) == (None, None)
        # HRP-1280: the stage from phase one; none named is none.
        assert [s["phase"] for s in steps] == ["Intake", "Sign-off", None]
        assert sess.phase is None
        # HRP-1281: the area from phase two; one off the list is none.
        assert [s["subject_area"] for s in steps] == ["legal", None, None]
        # Evidence follows the kept codes: one entry per code, unknown and
        # duplicate entries dropped.
        assert steps[0]["evidence"] == [
            {"code": "P1", "quote": "logs the request", "confidence": 0.9}
        ]
        assert steps[1]["evidence"] == []
        assert steps[2]["evidence"] == [
            {"code": "P2", "quote": "against our playbook", "confidence": 0.6}
        ]

    def test_normalise_cuts_long_quotes(self):
        out = tasks._normalise(
            [
                {
                    "title": "t",
                    "primitives": ["P1"],
                    "evidence": [{"code": "P1", "quote": "q" * 900, "confidence": 1}],
                }
            ],
            {"P1"},
        )
        assert len(out["steps"][0]["evidence"][0]["quote"]) == tasks.QUOTE_MAX

    def test_normalise_drops_estimates_that_are_not_numbers(self):
        """``json`` accepts NaN and Infinity, and the estimates are
        unbounded on purpose - an unusable one is dropped like any other
        out-of-range value, never raised over a paid answer."""
        out = tasks._normalise(
            [
                {
                    "title": "t",
                    "primitives": [],
                    "hours_per_run": float("nan"),
                    "runs_per_year": float("nan"),
                },
                {
                    "title": "u",
                    "primitives": [],
                    "hours_per_run": float("inf"),
                    "runs_per_year": float("inf"),
                },
            ],
            set(),
        )
        assert [(s["hours_per_run"], s["runs_per_year"]) for s in out["steps"]] == [
            (None, None),
            (None, None),
        ]

    async def test_second_phase_keeps_count_and_order(
        self, db, tenant, user, primitives, session_factory, monkeypatch
    ):
        """A classification with the wrong number of entries is a parse
        error: nothing is paired with the wrong step and nothing is billed.
        Meanwhile the row shows the phase in flight."""
        monkeypatch.setattr(tasks, "_max_attempts", lambda _settings: 1)
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        phases: list[str | None] = []

        async def _short(*_a, schema=None, **_k):
            async with session_factory() as other:
                row = await other.get(WorkDecompositionSession, sess.id)
                phases.append(row.phase)
            if schema is DecompositionSchema:
                return schema.model_validate(_PAYLOAD)
            return schema.model_validate({"steps": _CLASSES["steps"][:2]})

        with patch.object(llm_client, "generate_json", side_effect=_short):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "error"
        assert phases == ["splitting", "classifying"]
        await db.refresh(sess)
        assert (sess.error_code, sess.payload, sess.phase) == (
            "parse_error",
            None,
            None,
        )
        assert "classifying" in sess.error_message

    async def test_the_session_says_how_many_estimates_were_dropped(
        self, auth_client, db, tenant, user, primitives, session_factory
    ):
        """HRP-1327: the run's payload carries the count, and the session
        endpoint hands it out - a step without hours is explained without
        the worker's log."""
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        estimates = ({"hours_per_run": 0.004}, {"hours_per_run": 0}, {})

        def _answer(*_a, schema=None, **_k):
            if schema is not DecompositionSchema:
                return schema.model_validate(_CLASSES)
            steps = [
                {**step, "runs_per_year": 250, **hours}
                for step, hours in zip(_PAYLOAD["steps"], estimates, strict=True)
            ]
            return schema.model_validate({"steps": steps})

        with patch.object(llm_client, "generate_json", side_effect=_answer):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "ready"
        # The worker wrote through its own session; the request shares ``db``.
        await db.refresh(sess)
        read = await auth_client.get(f"/api/work/decomposition/sessions/{sess.id}")
        assert read.status_code == 200, read.text
        payload = read.json()["payload"]
        assert payload["dropped"] == {"hours_per_run": 1, "runs_per_year": 0}
        # Seconds of work are hours all the same; a zero is dropped; the
        # third step keeps the number it was given.
        assert [s["hours_per_run"] for s in payload["steps"]] == [
            tasks.HOURS_PER_RUN_MIN,
            None,
            2,
        ]

    async def test_cancel_between_phases_is_not_billed(
        self, db, tenant, user, primitives, session_factory
    ):
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        consumed: list[str] = []

        async def _split_then_cancel(*_a, schema=None, **_k):
            assert schema is DecompositionSchema, "phase two must not run"
            async with session_factory() as other:
                row = await other.get(WorkDecompositionSession, sess.id)
                row.status = "cancelled"
                await other.commit()
            return schema.model_validate(_PAYLOAD)

        async def _consume(*_a, **_k):
            consumed.append("x")

        with (
            patch.object(llm_client, "generate_json", side_effect=_split_then_cancel),
            patch.object(billing_hooks, "consume_action", side_effect=_consume),
        ):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "cancelled"
        assert consumed == []
        await db.refresh(sess)
        assert sess.payload is None

    async def test_a_run_cancelled_during_the_model_call_is_not_cached(
        self, db, tenant, user, primitives, session_factory, monkeypatch
    ):
        # Review 01.10 (HRP-921): the answer went into the cache before the
        # guarded flip, so a run cancelled during classification - billed
        # nothing - served the next run on the same text from the cache, free.
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        remembered: list[dict] = []

        async def _remember(_key, payload):
            remembered.append(payload)

        monkeypatch.setattr(tasks, "_remember_breakdown", _remember)

        async def _cancel_while_classifying(*_a, schema=None, **_k):
            if schema is DecompositionSchema:
                return schema.model_validate(_PAYLOAD)
            async with session_factory() as other:
                row = await other.get(WorkDecompositionSession, sess.id)
                row.status = "cancelled"
                await other.commit()
            return _ok(schema=schema)

        with patch.object(
            llm_client, "generate_json", side_effect=_cancel_while_classifying
        ):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "cancelled"
        assert remembered == []

    # HRP-987: a model gone with no replacement is the same kind of refusal.
    @pytest.mark.parametrize(
        "code", ["ai_no_allowed_processor", "ai_model_unavailable"]
    )
    async def test_a_refusal_is_the_code_of_the_session(
        self, db, tenant, user, primitives, session_factory, monkeypatch, code
    ):
        # Review 01.10 (HRP-1005): a workspace whose processor list allows
        # no provider ended as service_error - "try later" - which no retry
        # fixes.
        from app.core.errors import AppError
        from app.modules.ai import providers as ai_providers

        refusal = AppError(code, 409, model="m")

        async def refuse(*_a, **_k):
            raise refusal

        monkeypatch.setattr(ai_providers, "resolve_generation_target", refuse)
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "error"
        await db.refresh(sess)
        assert (sess.error_code, sess.error_message) == (code, refusal.detail)

    async def test_failure_marks_error_without_payload(
        self, db, tenant, user, primitives, session_factory, monkeypatch
    ):
        monkeypatch.setattr(tasks, "_max_attempts", lambda _settings: 1)
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        with patch.object(llm_client, "generate_json", side_effect=_fail):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "error"
        await db.refresh(sess)
        assert sess.status == "error"
        assert sess.error_code == "service_error"
        assert sess.payload is None
        # The container is free for the next attempt.
        await service.create_session(db, tenant.id, user.id, c.id)

    async def test_cancel_before_llm_skips_the_call(
        self, db, tenant, user, primitives, session_factory
    ):
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        sess.status = "cancelled"
        await db.commit()

        def _boom(*_a, **_k):
            raise AssertionError("LLM must not be called")

        with patch.object(llm_client, "generate_json", side_effect=_boom):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "cancelled"

    async def test_cancel_during_llm_is_not_billed(
        self, db, tenant, user, primitives, session_factory
    ):
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        consumed: list[str] = []

        async def _cancel_then_answer(*_a, schema=None, **_k):
            if schema is DecompositionSchema:
                return schema.model_validate(_PAYLOAD)
            # The cancel lands during the second call.
            async with session_factory() as other:
                row = await other.get(WorkDecompositionSession, sess.id)
                assert row is not None
                row.status = "cancelled"
                await other.commit()
            return schema.model_validate(_CLASSES)

        async def _consume(*_a, **_k):
            consumed.append("x")

        with (
            patch.object(llm_client, "generate_json", side_effect=_cancel_then_answer),
            patch.object(billing_hooks, "consume_action", side_effect=_consume),
        ):
            result = await tasks.execute_session(session_factory, sess.id)
        assert result["status"] == "cancelled"
        assert consumed == []
        await db.refresh(sess)
        assert sess.status == "cancelled"
        assert sess.payload is None

    async def test_start_reserves_credits_and_the_failure_releases(
        self, auth_client, db, tenant, user, primitives, session_factory, monkeypatch
    ):
        """HRP-547: the one-active-run guard is per container, so without a
        hold a tenant starts one run per container and every one of them
        passes the same balance check before the first worker deducts
        anything. The hold is taken at the start and dropped by the run
        that ends without a charge."""
        from app.core import task_enqueue

        class _Result:
            id = "celery-task-id"

        monkeypatch.setattr(task_enqueue, "enqueue_task", lambda *a, **k: _Result())
        monkeypatch.setattr(tasks, "_max_attempts", lambda _settings: 1)
        reserved: list[dict] = []
        released: list[dict] = []

        async def _reserve(_db, _tenant_id, _user_id, action, **kw):
            reserved.append({"action": action, **kw})

        async def _release(_db, _tenant_id, **kw):
            released.append(kw)
            return 1

        c = await _container(db, tenant, user)
        with (
            patch.object(billing_hooks, "reserve_action", side_effect=_reserve),
            patch.object(billing_hooks, "release_action", side_effect=_release),
        ):
            started = await auth_client.post(
                "/api/work/decomposition/sessions", json={"container_id": str(c.id)}
            )
            assert started.status_code == 201, started.text
            session_id = uuid.UUID(started.json()["id"])
            [hold] = reserved
            # The hold names the run and is priced like the charge it will
            # settle; it lives as long as the reaper leaves the run alone.
            assert hold["action"] == service.BILLING_ACTION_START
            assert hold["entity_type"] == service.DECOMPOSITION_RESERVE_ENTITY
            assert hold["entity_id"] == session_id
            assert hold["ttl"] == timedelta(minutes=tasks.REAPER_STUCK_AGE_MINUTES)
            assert hold["amount_override"] == await billing_hooks.resolve_cost(
                db, tenant.id, service.BILLING_ACTION_START
            )
            assert released == []

            with patch.object(llm_client, "generate_json", side_effect=_fail):
                result = await tasks.execute_session(session_factory, session_id)
        assert result["status"] == "error"
        assert released == [
            {
                "entity_type": service.DECOMPOSITION_RESERVE_ENTITY,
                "entity_id": session_id,
                "action": service.BILLING_ACTION_START,
            }
        ]

    async def test_failure_message_keeps_the_provider_text_out(
        self, db, tenant, user, primitives, session_factory, monkeypatch
    ):
        """``error_message`` is shown to everyone who reads the container;
        a provider message can quote the prompt or a response body from
        whatever the endpoint really is."""
        monkeypatch.setattr(tasks, "_max_attempts", lambda _settings: 1)
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        with patch.object(llm_client, "generate_json", side_effect=_fail):
            await tasks.execute_session(session_factory, sess.id)
        await db.refresh(sess)
        assert sess.error_message == "Decomposition failed while splitting"

    async def test_reaper_flips_only_stale_running_rows(
        self, db, tenant, user, primitives, session_factory
    ):
        c = await _container(db, tenant, user)
        stale_sess = await service.create_session(db, tenant.id, user.id, c.id)
        fresh_c = await _container(db, tenant, user, title="Fresh")
        fresh_sess = await service.create_session(db, tenant.id, user.id, fresh_c.id)
        stale = datetime.now(UTC) - timedelta(
            minutes=tasks.REAPER_STUCK_AGE_MINUTES + 5
        )
        await db.execute(
            WorkDecompositionSession.__table__.update()
            .where(WorkDecompositionSession.id == stale_sess.id)
            .values(status="running", updated_at=stale)
        )
        await db.execute(
            WorkDecompositionSession.__table__.update()
            .where(WorkDecompositionSession.id == fresh_sess.id)
            .values(status="running")
        )
        # A pending row the broker lost holds the slot just the same.
        lost_c = await _container(db, tenant, user, title="Lost")
        lost_sess = await service.create_session(db, tenant.id, user.id, lost_c.id)
        await db.execute(
            WorkDecompositionSession.__table__.update()
            .where(WorkDecompositionSession.id == lost_sess.id)
            .values(updated_at=stale)
        )
        await db.commit()
        result = await tasks._reap_stuck_sessions_body(session_factory)
        assert result["reaped"] >= 2
        await db.refresh(stale_sess)
        await db.refresh(fresh_sess)
        await db.refresh(lost_sess)
        assert (stale_sess.status, stale_sess.error_code) == ("error", "reaped_stuck")
        assert (lost_sess.status, lost_sess.error_code) == ("error", "reaped_stuck")
        assert fresh_sess.status == "running"


class TestReclassify:
    async def _two_steps(self, db, tenant, user):
        c = await _container(db, tenant, user)
        first = await service.create_step(
            db,
            tenant.id,
            c.id,
            StepCreate(title="Log the request", primitive_codes=["P1"]),
        )
        second = await service.create_step(
            db,
            tenant.id,
            c.id,
            StepCreate(title="Talk to the supplier", primitive_codes=["P5", "P8"]),
        )
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        return c, first, second

    async def test_reclassify_changes_only_its_step(self, db, tenant, user, primitives):
        c, first, second = await self._two_steps(db, tenant, user)
        # A confirmed code the model keeps loses its confirmation: the
        # reclassification is a new claim.
        await service.confirm_step_primitive(db, tenant.id, second["id"], "P5")
        seen: list[tuple[str, int]] = []

        def _answer(prompt, *_a, schema=None, **_k):
            seen.append((prompt, schema.model_fields["steps"].metadata[0].min_length))
            return schema.model_validate(
                {
                    "steps": [
                        {
                            "primitives": ["P5", "P7", "P99"],
                            "responsibility": "reputational",
                            "output_type": "external_change",
                            "evidence": [
                                {
                                    "code": "P5",
                                    "quote": "written up",
                                    "confidence": 0.6,
                                },
                                {
                                    "code": "P7",
                                    "quote": "negotiation",
                                    "confidence": 0.7,
                                },
                            ],
                        }
                    ]
                }
            )

        with patch.object(llm_client, "generate_json", side_effect=_answer):
            updated = await service.reclassify_step(
                db,
                tenant.id,
                second["id"],
                ReclassifyRequest(comment="An open-ended negotiation with a supplier"),
            )
        prompt, count = seen[0]
        assert count == 1
        assert "1. Log the request\n2. Talk to the supplier" in prompt
        assert "Classify only step 2: Talk to the supplier" in prompt
        assert "open-ended negotiation" in prompt
        assert updated["primitive_codes"] == ["P5", "P7"]
        assert updated["capabilities"] == [
            {
                "code": "P5",
                "confidence": 0.6,
                "quote": "written up",
                "confirmed": False,
            },
            {
                "code": "P7",
                "confidence": 0.7,
                "quote": "negotiation",
                "confirmed": False,
            },
        ]
        assert updated["responsibility"] == "reputational"
        assert updated["output_type"] == "external_change"
        assert updated["state"] == "tenant_edited"
        # HRP-945: the company's comment is kept on the step, with its time.
        stored = await db.scalar(
            select(WorkStep)
            .where(WorkStep.id == second["id"])
            .execution_options(populate_existing=True)
        )
        assert (
            stored.classification_comment == "An open-ended negotiation with a supplier"
        )
        assert stored.reclassified_at is not None
        steps = {s["id"]: s for s in await service.list_steps(db, tenant.id, c.id)}
        assert steps[first["id"]]["primitive_codes"] == ["P1"]
        assert steps[first["id"]]["state"] == "accepted"
        await db.refresh(c)
        assert c.status == "draft"

    @staticmethod
    def _sales(*_a, schema=None, **_k):
        return schema.model_validate(
            {
                "steps": [
                    {
                        "primitives": ["P7"],
                        "subject_area": "sales",
                        "evidence": [
                            {"code": "P7", "quote": "supplier", "confidence": 0.8}
                        ],
                    }
                ]
            }
        )

    async def test_reclassify_names_the_area_of_a_step_left_to_the_model(
        self, db, tenant, user, primitives
    ):
        """HRP-1281: a re-run of one step names its business function."""
        _c, _first, second = await self._two_steps(db, tenant, user)
        with patch.object(llm_client, "generate_json", side_effect=self._sales):
            updated = await service.reclassify_step(
                db, tenant.id, second["id"], ReclassifyRequest(comment="A sale")
            )
        assert updated["subject_area"] == "sales"

    @pytest.mark.parametrize("picked", ["legal", None])
    async def test_reclassify_keeps_an_area_picked_by_hand(
        self, db, tenant, user, primitives, picked
    ):
        """A hand pick - an area or «any department» - outranks the model."""
        _c, _first, second = await self._two_steps(db, tenant, user)
        if picked is None:
            await service.update_step(
                db, tenant.id, second["id"], StepUpdate(subject_area="legal")
            )
        await service.update_step(
            db, tenant.id, second["id"], StepUpdate(subject_area=picked)
        )
        with patch.object(llm_client, "generate_json", side_effect=self._sales):
            updated = await service.reclassify_step(
                db, tenant.id, second["id"], ReclassifyRequest(comment="A sale")
            )
        assert updated["subject_area"] == picked
        assert updated["primitive_codes"] == ["P7"]

    async def test_reclassify_classifies_a_step_typed_in_without_codes(
        self, db, tenant, user, primitives
    ):
        """HRP-944: even an empty answer is a classification - the step
        stops being ``unclassified``."""
        c, _first, _second = await self._two_steps(db, tenant, user)
        typed = await service.create_step(
            db, tenant.id, c.id, StepCreate(title="Sign the order")
        )

        def _empty(_prompt, *_a, schema=None, **_k):
            return schema.model_validate(
                {
                    "steps": [
                        {
                            "primitives": [],
                            "responsibility": "formal",
                            "output_type": "external_change",
                            "evidence": [],
                        }
                    ]
                }
            )

        async def _verdict():
            with patch.object(coverage, "_schedule_mapping", new=AsyncMock()):
                result = await coverage.compute(db, tenant.id, c.id)
            return next(s for s in result["steps"] if s["step_id"] == typed["id"])[
                "verdict"
            ]

        assert await _verdict() == "unclassified"
        with patch.object(llm_client, "generate_json", side_effect=_empty):
            await service.reclassify_step(
                db, tenant.id, typed["id"], ReclassifyRequest(comment="a signature")
            )
        assert await _verdict() == "out_of_scope"

    async def test_reclassify_by_a_comment_gives_codes_and_another_output_type(
        self, auth_client, db, tenant, user, primitives
    ):
        """HRP-1328: a step the breakdown left without codes gets them from
        the company's comment, its output type follows the comment, and the
        answer of ``POST /steps/{id}/reclassify`` already carries both."""
        c, _first, _second = await self._two_steps(db, tenant, user)
        sent = await service.create_step(
            db, tenant.id, c.id, StepCreate(title="Email the issue")
        )

        def _answer(codes, output_type, quote=None):
            def _reply(prompt, *_a, schema=None, **_k):
                seen.append(prompt)
                return schema.model_validate(
                    {
                        "steps": [
                            {
                                "primitives": codes,
                                "responsibility": "reputational",
                                "output_type": output_type,
                                "evidence": [
                                    {"code": code, "quote": quote, "confidence": 0.82}
                                    for code in codes
                                ],
                            }
                        ]
                    }
                )

            return _reply

        async def _verdict():
            with patch.object(coverage, "_schedule_mapping", new=AsyncMock()):
                result = await coverage.compute(db, tenant.id, c.id)
            return next(s for s in result["steps"] if s["step_id"] == sent["id"])[
                "verdict"
            ]

        seen: list[str] = []
        # As the breakdown leaves a step that only carries out a decision.
        with patch.object(
            llm_client, "generate_json", side_effect=_answer([], "external_change")
        ):
            empty = await service.reclassify_step(
                db, tenant.id, sent["id"], ReclassifyRequest(comment="the send")
            )
        assert empty["primitive_codes"] == []
        assert await _verdict() == "out_of_scope"

        comment = "A bot picks the segment by the sending rules; the editor checks"
        with patch.object(
            llm_client,
            "generate_json",
            side_effect=_answer(["P3"], "draft", "picks the segment by the sending"),
        ):
            answered = await auth_client.post(
                f"/api/work/steps/{sent['id']}/reclassify", json={"comment": comment}
            )
        assert answered.status_code == 200, answered.text
        updated = answered.json()
        # The request told the model what the comment may do.
        assert f"Comment from the company on this step: {comment}" in seen[-1]
        assert "would get an empty list" in seen[-1]
        assert updated["primitive_codes"] == ["P3"]
        assert updated["capabilities"] == [
            {
                "code": "P3",
                "confidence": 0.82,
                "quote": "picks the segment by the sending",
                "confirmed": False,
            }
        ]
        assert updated["output_type"] == "draft"
        stored = await db.scalar(
            select(WorkStep)
            .where(WorkStep.id == sent["id"])
            .execution_options(populate_existing=True)
        )
        assert (stored.output_type, stored.classification_comment) == ("draft", comment)
        assert await _verdict() != "out_of_scope"

    async def test_reclassify_failure_leaves_the_step(
        self, db, tenant, user, primitives
    ):
        c, _first, second = await self._two_steps(db, tenant, user)
        with (
            patch.object(llm_client, "generate_json", side_effect=_fail),
            pytest.raises(HTTPException) as exc,
        ):
            await service.reclassify_step(
                db, tenant.id, second["id"], ReclassifyRequest(comment="x")
            )
        assert exc.value.status_code == 502
        # The provider's own words stay in the log, not in the answer.
        assert "synthetic LLM outage" not in str(exc.value.detail)
        steps = {s["id"]: s for s in await service.list_steps(db, tenant.id, c.id)}
        assert steps[second["id"]]["primitive_codes"] == ["P5", "P8"]
        assert steps[second["id"]]["state"] == "accepted"


class TestApply:
    async def _ready_session(self, db, tenant, user, container):
        sess = await service.create_session(db, tenant.id, user.id, container.id)
        sess.status = "ready"
        sess.payload = {
            "steps": [
                {
                    **s,
                    **c,
                    "primitives": [p for p in c["primitives"] if p != "P99"],
                    # As the worker writes it: an area off the list is none.
                    "subject_area": StepClassification(**c).subject_area,
                }
                for s, c in zip(_PAYLOAD["steps"], _CLASSES["steps"], strict=True)
            ]
        }
        await db.commit()
        return sess

    async def test_apply_is_idempotent_and_replaces_steps(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        manual = await service.create_step(
            db, tenant.id, c.id, StepCreate(title="Old manual step")
        )
        sess = await self._ready_session(db, tenant, user, c)

        with pytest.raises(HTTPException) as exc:
            await service.apply_session(
                db, tenant.id, uuid.uuid4(), idempotency_key="k1"
            )
        assert exc.value.status_code == 404

        # The manual step is ``tenant_edited``, so the replace is a discard
        # and has to be confirmed.
        result = await service.apply_session(
            db, tenant.id, sess.id, idempotency_key="k1", force=True
        )
        assert len(result["created_steps"]) == 3
        assert result["container_id"] == str(c.id)
        steps = await service.list_steps(db, tenant.id, c.id)
        assert [s["position"] for s in steps] == [1, 2, 3]
        assert {s["state"] for s in steps} == {"system_suggested"}
        assert steps[2]["primitive_codes"] == ["P2"]
        assert (steps[2]["hours_per_run"], steps[2]["runs_per_year"]) == (2, 250)
        # HRP-776: the links carry the model's confidence and quote.
        assert steps[0]["capabilities"] == [
            {
                "code": "P1",
                "confidence": 0.9,
                "quote": "logs the request",
                "confirmed": False,
            }
        ]
        assert steps[2]["capabilities"][0]["confidence"] == 0.6
        # HRP-1280: the phase travels from the payload to the step and its row.
        assert [s["phase"] for s in steps] == ["Intake", "Sign-off", None]
        rows = (await coverage.compute(db, tenant.id, c.id))["steps"]
        assert [r["phase"] for r in rows] == ["Intake", "Sign-off", None]
        # HRP-1281: so does the area, as the model's, not a hand pick.
        assert [s["subject_area"] for s in steps] == ["legal", None, None]
        assert [r["subject_area"] for r in rows] == ["legal", None, None]
        # HRP-1383: a session from before the mark carries no such keys.
        assert "by_code" not in sess.payload["steps"][0]
        assert {(s["by_code"], s["code_name"]) for s in steps} == {(False, None)}
        assert manual["id"] not in {s["id"] for s in steps}
        await db.refresh(c)
        assert c.source == "ai"

        again = await service.apply_session(
            db, tenant.id, sess.id, idempotency_key="k1", force=True
        )
        assert again == result
        assert len(await service.list_steps(db, tenant.id, c.id)) == 3

        with pytest.raises(HTTPException) as exc:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k2")
        assert exc.value.status_code == 409

    async def test_apply_refuses_another_tenants_session(
        self, db, tenant, user, primitives
    ):
        """The tenant is part of the lookup, not a check on the row it
        returned: a stranger's session is never locked in the first place."""
        from app.modules.company.models import Tenant

        c = await _container(db, tenant, user)
        sess = await self._ready_session(db, tenant, user, c)
        other = Tenant(
            name=f"Other {uuid.uuid4().hex[:6]}", slug=f"other-{uuid.uuid4().hex[:8]}"
        )
        db.add(other)
        await db.commit()
        with pytest.raises(HTTPException) as exc:
            await service.apply_session(db, other.id, sess.id, idempotency_key="k1")
        assert exc.value.status_code == 404

    async def test_apply_drops_codes_retired_since_ready(
        self, db, tenant, user, primitives
    ):
        from app.modules.primitives.models import Primitive

        c = await _container(db, tenant, user)
        sess = await self._ready_session(db, tenant, user, c)
        await db.execute(
            Primitive.__table__.update()
            .where(Primitive.code == "P2")
            .values(retired_in="v9")
        )
        await db.commit()
        try:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k1")
            steps = await service.list_steps(db, tenant.id, c.id)
            assert [s["primitive_codes"] for s in steps] == [["P1"], [], []]
        finally:
            await db.execute(
                Primitive.__table__.update()
                .where(Primitive.code == "P2")
                .values(retired_in=None)
            )
            await db.commit()

    async def test_apply_refuses_archived_and_resets_accepted(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        await service.create_step(db, tenant.id, c.id, StepCreate(title="old"))
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        sess = await self._ready_session(db, tenant, user, c)
        await service.apply_session(db, tenant.id, sess.id, idempotency_key="k1")
        await db.refresh(c)
        # A new breakdown is a new draft: accept has to happen again.
        assert c.status == "draft"

        # Archived after the draft was ready: the paid answer stays, apply waits.
        sess2 = await self._ready_session(db, tenant, user, c)
        c.status = "archived"
        await db.commit()
        with pytest.raises(HTTPException) as exc:
            await service.apply_session(db, tenant.id, sess2.id, idempotency_key="k2")
        assert exc.value.status_code == 409

    async def test_apply_will_not_silently_discard_paid_work(
        self, db, tenant, user, primitives
    ):
        """A generated SKILL.md and the hire needs of the steps that go:
        the first blocks the replace until it is confirmed, the second is
        pruned with the steps so coverage stops offering the same handoff."""
        from app.modules.work.models import WorkHireNeed, WorkStepSkill

        c = await _container(db, tenant, user)
        kept = await service.create_step(
            db, tenant.id, c.id, StepCreate(title="Sign the file")
        )
        db.add(
            WorkStepSkill(
                tenant_id=tenant.id,
                step_id=kept["id"],
                status="ready",
                content="# SKILL.md",
                catalog_version=catalog_data.CATALOG_VERSION,
            )
        )
        need = WorkHireNeed(
            tenant_id=tenant.id,
            container_id=c.id,
            step_ids=[str(kept["id"])],
            label="hire",
        )
        db.add(need)
        await db.commit()
        need_id = need.id
        sess = await self._ready_session(db, tenant, user, c)

        with pytest.raises(HTTPException) as exc:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k1")
        assert exc.value.status_code == 409
        assert exc.value.code == "work_apply_would_discard"
        # Refused, not half-done: the draft and the steps are untouched.
        assert len(await service.list_steps(db, tenant.id, c.id)) == 1
        await db.refresh(sess)
        assert sess.status == "ready"

        await service.apply_session(
            db, tenant.id, sess.id, idempotency_key="k1", force=True
        )
        assert len(await service.list_steps(db, tenant.id, c.id)) == 3
        # Nothing points at the deleted step any more.
        assert await db.get(WorkHireNeed, need_id) is None

    async def test_apply_needs_ready(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        with pytest.raises(HTTPException) as exc:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k1")
        assert exc.value.status_code == 409
        assert (
            await db.execute(select(WorkStep.id).where(WorkStep.container_id == c.id))
        ).first() is None


class TestRouter:
    async def test_a_refused_hold_says_so_on_the_session(
        self, auth_client, db, tenant, user, monkeypatch
    ):
        """402 on the way out (HRP-854): the row carries the refusal's code,
        so a reader in another locale gets "credit limit reached" in their
        own words; the en message stays as the fallback for old rows."""
        c = await _container(db, tenant, user)
        container_id = c.id

        async def _refuse(*_args, **_kwargs):
            raise AppError("credits_limit_reached", 402)

        with patch.object(billing_hooks, "reserve_action", side_effect=_refuse):
            res = await auth_client.post(
                "/api/work/decomposition/sessions",
                json={"container_id": str(container_id)},
            )
        assert res.status_code == 402
        sess = (
            await db.execute(
                select(WorkDecompositionSession).where(
                    WorkDecompositionSession.container_id == container_id
                )
            )
        ).scalar_one()
        assert (sess.status, sess.error_code) == ("error", "credits_limit_reached")
        assert sess.error_message == "Could not start the decomposition"

        # A code outside the row's check constraint degrades to the generic
        # one instead of losing the whole write to a CheckViolation.
        await service.fail_session(db, sess.id, "x", code="definitely_unknown")
        await db.refresh(sess)
        assert (sess.error_code, sess.error_message) == ("service_error", "x")

    async def test_the_demo_preset_starts_without_a_precheck_or_a_hold(
        self, auth_client, db, tenant, user, monkeypatch
    ):
        """HRP-1208: the demo's own process, unchanged, costs nothing - a
        sandbox that has spent its credits still gets its steps. The same
        process with an edited description is prechecked as before."""
        from app.core import task_enqueue
        from app.modules.demo.seed_data_work import WORK_CONTAINERS

        class _Result:
            id = "celery-task-id"

        monkeypatch.setattr(task_enqueue, "enqueue_task", lambda *_a, **_k: _Result())

        async def _refuse(*_args, **_kwargs):
            raise AppError("credits_limit_reached", 402)

        spec = next(s for s in WORK_CONTAINERS if s.get("preset_steps"))
        tenant.is_demo = True
        await db.commit()
        preset = await _container(
            db,
            tenant,
            user,
            title=spec["title"],
            description=spec["description"],
            goal=spec["goal"],
        )
        edited = await _container(
            db,
            tenant,
            user,
            title="Onboarding, our way",
            description=f"{spec['description']} Edited.",
            goal=spec["goal"],
        )
        preset_id, edited_id = str(preset.id), str(edited.id)
        with (
            patch.object(billing_hooks, "precheck_action", side_effect=_refuse),
            patch.object(billing_hooks, "reserve_action", side_effect=_refuse),
        ):
            started = await auth_client.post(
                "/api/work/decomposition/sessions", json={"container_id": preset_id}
            )
            refused = await auth_client.post(
                "/api/work/decomposition/sessions", json={"container_id": edited_id}
            )
        assert started.status_code == 201, started.text
        assert started.json()["status"] == "pending"
        assert refused.status_code == 402
        # The decision travels with the run, in the language it was made in.
        sess = await db.get(WorkDecompositionSession, uuid.UUID(started.json()["id"]))
        assert sess is not None
        assert sess.params["preset"] is True
        assert sess.params["content_language"] == "en"

    async def test_the_container_says_its_breakdown_is_the_demo_preset(
        self, auth_client, db, tenant, user
    ):
        """HRP-1313: the page names no price for a breakdown that costs
        nothing. The container says so on every path it comes out alone -
        create, read, edit - while its description and goal are the seeded
        ones, in a demo sandbox only; a saved edit of either takes it back.
        The list does not ask, and says so with a null rather than a no."""
        from app.modules.demo.seed_data_work import WORK_CONTAINERS

        spec = next(s for s in WORK_CONTAINERS if s.get("preset_steps"))
        body = {
            "type": "process",
            "title": spec["title"],
            "description": spec["description"],
            "goal": spec["goal"],
        }
        # Not a demo sandbox: the same text is a paid run.
        paid = await auth_client.post("/api/work/containers", json=body)
        assert paid.status_code == 201, paid.text
        assert paid.json()["preset_breakdown"] is False
        url = f"/api/work/containers/{paid.json()['id']}"
        assert (await auth_client.get(url)).json()["preset_breakdown"] is False

        tenant.is_demo = True
        await db.commit()
        assert (await auth_client.get(url)).json()["preset_breakdown"] is True
        created = await auth_client.post("/api/work/containers", json=body)
        assert created.json()["preset_breakdown"] is True
        listed = (await auth_client.get("/api/work/containers")).json()["items"]
        assert [c["preset_breakdown"] for c in listed] == [None, None]

        # A saved edit brings the price back, in the PATCH's own answer...
        edited = await auth_client.patch(url, json={"goal": "Another goal."})
        assert edited.status_code == 200, edited.text
        assert edited.json()["preset_breakdown"] is False
        assert (await auth_client.get(url)).json()["preset_breakdown"] is False
        # ...and the seeded text put back is the preset again.
        back = await auth_client.patch(url, json={"goal": spec["goal"]})
        assert back.json()["preset_breakdown"] is True
        changed = await auth_client.patch(
            url, json={"description": f"{spec['description']} Edited."}
        )
        assert changed.json()["preset_breakdown"] is False

    async def test_start_get_apply_cancel(
        self, auth_client, db, tenant, user, primitives, monkeypatch
    ):
        from app.core import task_enqueue

        class _Result:
            id = "celery-task-id"

        enqueued: list[dict] = []

        def fake_enqueue(task, *args, **kwargs):
            enqueued.append({"args": args, **kwargs})
            return _Result()

        monkeypatch.setattr(task_enqueue, "enqueue_task", fake_enqueue)

        c = await _container(db, tenant, user)
        container_id = str(c.id)
        started = await auth_client.post(
            "/api/work/decomposition/sessions", json={"container_id": container_id}
        )
        assert started.status_code == 201, started.text
        body = started.json()
        assert body["status"] == "pending"
        assert body["celery_task_id"] == "celery-task-id"
        assert enqueued[0]["module"] == "work"
        assert enqueued[0]["action"] == "work_decomposition.start"

        assert (
            await auth_client.post(
                "/api/work/decomposition/sessions", json={"container_id": container_id}
            )
        ).status_code == 409

        latest = await auth_client.get(
            f"/api/work/containers/{container_id}/decomposition/latest"
        )
        assert latest.status_code == 200
        assert latest.json()["id"] == body["id"]

        not_ready = await auth_client.post(
            f"/api/work/decomposition/sessions/{body['id']}/apply",
            json={"idempotency_key": "key-12345"},
        )
        assert not_ready.status_code == 409

        cancelled = await auth_client.delete(
            f"/api/work/decomposition/sessions/{body['id']}"
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"

        foreign = await auth_client.get(
            f"/api/work/decomposition/sessions/{uuid.uuid4()}"
        )
        assert foreign.status_code == 404

        # Role gates (section 4.1): managers read; admin / hr start, apply, cancel.
        from tests.unit.test_work_containers import _user_with_role

        # The 409 above rolled back and expired the fixtures.
        await db.refresh(tenant)
        # HRP-810: the manager reads because the process is open to the
        # company; a restricted one would be a 404 before any role check.
        from app.modules.work.models import WorkContainer
        from sqlalchemy import update

        await db.execute(
            update(WorkContainer)
            .where(WorkContainer.id == uuid.UUID(container_id))
            .values(visibility="company")
        )
        await db.commit()
        _, manager_token = await _user_with_role(db, tenant, "manager")
        auth_client.headers["Authorization"] = f"Bearer {manager_token}"
        assert (
            await auth_client.get(f"/api/work/decomposition/sessions/{body['id']}")
        ).status_code == 200
        assert (
            await auth_client.post(
                "/api/work/decomposition/sessions", json={"container_id": container_id}
            )
        ).status_code == 403
        assert (
            await auth_client.post(
                f"/api/work/decomposition/sessions/{body['id']}/apply",
                json={"idempotency_key": "key-12345"},
            )
        ).status_code == 403
        assert (
            await auth_client.delete(f"/api/work/decomposition/sessions/{body['id']}")
        ).status_code == 403
        # An unknown step is absent whoever asks.
        assert (
            await auth_client.post(
                f"/api/work/steps/{uuid.uuid4()}/reclassify", json={"comment": "x"}
            )
        ).status_code == 404


def test_normalise_drops_out_of_range_hours():
    """W6: a number outside the CHECK bounds is dropped, not clamped, and
    the rest of the paid answer survives."""
    steps = tasks._normalise(
        [
            {"title": "a", "primitives": [], "hours_per_run": 500, "runs_per_year": 0},
            {"title": "b", "primitives": [], "hours_per_run": 0.5, "runs_per_year": 12},
            {"title": "c", "primitives": []},
        ],
        set(),
    )["steps"]
    assert (steps[0]["hours_per_run"], steps[0]["runs_per_year"]) == (None, None)
    assert (steps[1]["hours_per_run"], steps[1]["runs_per_year"]) == (0.5, 12)
    assert (steps[2]["hours_per_run"], steps[2]["runs_per_year"]) == (None, None)


def test_hours_under_the_minimum_are_kept_as_the_minimum():
    """HRP-1327: a step that takes seconds has hours. The column holds no
    less than 0.01, so that is what a smaller positive estimate becomes;
    zero, a negative and anything over the maximum are still dropped."""
    floor = tasks.HOURS_PER_RUN_MIN
    for tiny in (0.0001, 0.004, 0.0099):
        assert tasks._hours({"hours_per_run": tiny})["hours_per_run"] == floor
    for kept in (floor, 0.05, 200):
        assert tasks._hours({"hours_per_run": kept})["hours_per_run"] == kept
    for gone in (0, -1, 200.01, float("nan"), float("inf")):
        assert tasks._hours({"hours_per_run": gone})["hours_per_run"] is None
    assert tasks._hours({})["hours_per_run"] is None


def test_dropped_estimates_are_counted_in_the_payload_and_logged(caplog):
    """HRP-1327: what the range check threw away leaves a trace - the line
    in the worker's log and a count next to the steps, which the session
    carries to the API. A step the model gave no number for is not a drop."""
    with caplog.at_level("WARNING", logger=tasks.logger.name):
        payload = tasks._normalise(
            [
                {"title": "a", "primitives": [], "hours_per_run": 500},
                {"title": "b", "primitives": [], "hours_per_run": 0},
                {"title": "c", "primitives": [], "hours_per_run": 0.002},
                {"title": "d", "primitives": [], "runs_per_year": 0},
                {
                    "title": "e",
                    "primitives": [],
                    "hours_per_run": 1,
                    "runs_per_year": 12,
                },
                {"title": "f", "primitives": []},
            ],
            set(),
        )
    assert payload["dropped"] == {"hours_per_run": 2, "runs_per_year": 1}
    assert [s["hours_per_run"] for s in payload["steps"]] == [
        None,
        None,
        tasks.HOURS_PER_RUN_MIN,
        None,
        1,
        None,
    ]
    logged = [r.getMessage() for r in caplog.records]
    assert "work decomposition: dropped hours_per_run=500" in logged
    assert "work decomposition: dropped hours_per_run=0" in logged
    assert "work decomposition: dropped runs_per_year=0" in logged
    assert not any("0.002" in line for line in logged)
    # Nothing dropped is said too: zeros, not a missing key.
    assert tasks._normalise([{"title": "g", "primitives": []}], set())["dropped"] == {
        "hours_per_run": 0,
        "runs_per_year": 0,
    }


class TestClassificationContract:
    def test_evidence_is_mandatory(self):
        """HRP-776: the few-shot answers carry no evidence, so an optional
        key let a model that copied them land every confidence NULL."""
        from app.modules.work.schemas import classification_schema
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            classification_schema(1).model_validate({"steps": [{"primitives": ["P1"]}]})
        ok = classification_schema(1).model_validate(
            {
                "steps": [
                    {
                        "primitives": ["P1"],
                        "evidence": [{"code": "P1", "quote": "q", "confidence": 0.9}],
                    }
                ]
            }
        )
        assert ok.steps[0].evidence[0].code == "P1"
        classify = prompts.build_classify_system_prompt(catalog_data.PRIMITIVES)
        assert "an answer without `evidence` is rejected" in classify

    def test_fractional_runs_are_rounded_not_fatal(self):
        from app.modules.work.schemas import DecompositionSchema

        assert tasks._hours({"hours_per_run": 1, "runs_per_year": 11.6}) == {
            "hours_per_run": 1,
            "runs_per_year": 12,
        }
        assert tasks._hours({"hours_per_run": 1, "runs_per_year": 0.4}) == {
            "hours_per_run": 1,
            "runs_per_year": None,
        }
        parsed = DecompositionSchema.model_validate(
            {"steps": [{"title": "Biennial audit", "runs_per_year": 0.5}]}
        )
        assert parsed.steps[0].runs_per_year == 0.5
