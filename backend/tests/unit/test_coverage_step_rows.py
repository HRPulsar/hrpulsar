"""HRP-1396: the coverage rows both sides read - what the backend and the
frontend each say of one step: its lane, what is still open on it, whether
AI does it.

``snapshots/coverage_step_rows.json`` holds real rows, as the coverage route
serves them, and beside each the answers of the two implementations:

* ``backend`` - written and checked here: the bucket of the step's hours
  (``coverage.bucket_of`` - not always the lane it is drawn in, the row's
  ``lane``, HRP-1416), the To finish items ``coverage.summary_of`` counts the
  step in, and whether it is an AI step (``coverage.ai_step``);
* ``frontend`` - written and checked by
  ``frontend/src/__tests__/coverage-step-rows.test.ts``: ``laneOf``,
  ``stepTodos`` and the rule ``botNames`` filters by.

A row carries the backend's words itself - ``lane``, ``open_items``,
``ai_step`` - and the frontend reads them: its column, written when it still
worked them out, is what holds the reading to what the screen showed before.

The rows are not made up. They are the 65 states of the table of
``test_coverage_step_states.py``, each on a company and on a demo, and the
steps of the made-up process of ``test_coverage_snapshot.py``, on both as
well. The archive is left to that table: it changes nothing these answers
read. ``processes`` holds the same for a process as a whole - the open items
as the list page counts them and as To finish does.

The answers are what the code gives today, right or not. Where the two
sides do not say the same of one row, that is not settled here: it is
written down, in ``divergences``, by hand - a divergence is a finding, and
no run accepts one (``test_the_two_sides_say_the_same_...``).

Accepting a change, each side its own column (a run that rewrites the file
fails; the next one, without the variable, is the green one)::

    UPDATE_SNAPSHOTS=1 pytest tests/unit/test_coverage_step_rows.py
    UPDATE_SNAPSHOTS=1 npx vitest run src/__tests__/coverage-step-rows.test.ts

A row written anew here keeps the frontend's answer it had, or none: the
vitest run then fails on it until its column is written too. The whole file
is written anew the same way, in that order, and ``divergences`` by hand
after it (``RENEW_HINT``).

The same states hold one more thing: ``coverage.ai_step_bot``, the rule of
``ai_step`` spelled a second time for a step as stored, names the step's
agent exactly where the row's ``ai_step`` is true (``_stored_rule_off``).
"""

from __future__ import annotations

import copy
import json
import textwrap
import uuid
from difflib import unified_diff
from itertools import zip_longest
from typing import Any

import pytest
from app.modules.competence.models import Competence
from app.modules.primitives.mapping_service import source_fingerprint
from app.modules.primitives.models import CompetenceMappingState
from app.modules.work import coverage
from app.modules.work.models import WorkStep
from app.modules.work.schemas import CoverageRead
from sqlalchemy import func, select, update

from tests.unit._work_factories import no_mapping_enqueue, seeded
from tests.unit.test_coverage_snapshot import (
    _RAW_ID,
    DIFF_LINES,
    REWRITTEN_HINT,
    SNAPSHOTS,
    _FrozenDatetime,
    _labels,
    _named,
    _synthetic_process,
    _updating,
)
from tests.unit.test_coverage_step_states import STATES, _process_of_one_step

__all__ = ["no_mapping_enqueue", "seeded"]

ROWS = "coverage_step_rows.json"
UPDATE_HINT = (
    "If the change is meant, accept it and commit the file:\n"
    "  UPDATE_SNAPSHOTS=1 pytest tests/unit/test_coverage_step_rows.py"
)
RENEW_HINT = (
    f"To write snapshots/{ROWS} anew - the whole file, or what it lacks - in "
    "this order:\n"
    "  1. cd backend && UPDATE_SNAPSHOTS=1 pytest tests/unit/test_coverage_step_rows.py\n"
    "     the rows and the backend's column; the run fails, as every run that\n"
    "     writes does\n"
    "  2. cd frontend && UPDATE_SNAPSHOTS=1 npx vitest run"
    " src/__tests__/coverage-step-rows.test.ts\n"
    "     the frontend's column; fails the same way\n"
    "  3. 'divergences', by hand:"
    " test_the_two_sides_say_the_same_but_where_the_file_says_they_do_not\n"
    "     prints the lines to put in, as they stand in the file\n"
    "After that both runs are green without the variable."
)
SYNTHETIC = "synthetic"
TENANTS = ("company", "demo")


def _whole(value: Any) -> Any:
    """``value`` with every float that is a whole number as an int: the file
    has two writers, and JavaScript prints 100.0 as 100."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _whole(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_whole(v) for v in value]
    return value


def _dump(value: Any) -> str:
    """The one form of the file, the same from either writer: sorted keys,
    one field a line."""
    text = json.dumps(_whole(value), indent=2, sort_keys=True, ensure_ascii=False)
    return text + "\n"


def _stored() -> dict[str, Any]:
    path = SNAPSHOTS / ROWS
    return json.loads(path.read_text("utf-8")) if path.exists() else {}


def _served(result: dict[str, Any], labels: dict[uuid.UUID, str]) -> list[dict]:
    """The rows as the coverage route serves them to a reader with no limit
    (``redact_people``, then ``CoverageRead``), every id as its label."""
    served = coverage.redact_people(copy.deepcopy(result), visible=None)
    text = CoverageRead.model_validate(served).model_dump_json()
    named = _RAW_ID.sub(lambda found: labels[uuid.UUID(found[0])], text)
    return json.loads(named)["steps"]


def _backend(result: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """What the backend says of one row today."""
    alone = coverage.summary_of({**result, "steps": [row]})["open"]
    return {
        "bucket": coverage.bucket_of(row),
        # The items the list page would count this step in, were it alone.
        "open": [key for key, count in alone.items() if count],
        "ai_step": coverage.ai_step(row),
    }


def _entries(
    result: dict[str, Any], labels: dict[uuid.UUID, str], name: str, tenant: str
) -> dict[str, dict[str, Any]]:
    """The entries of one computed process: one for each row, one for the
    process. A process of one step goes by its name, the steps of a longer
    one by their position."""
    alone = len(result["steps"]) == 1
    rows = {}
    for row, served in zip(result["steps"], _served(result, labels), strict=True):
        key = name if alone else f"{name}/{row['position']:02}"
        rows[f"{key} | {tenant}"] = {
            "demo": tenant == "demo",
            "row": served,
            "backend": _backend(result, row),
        }
    process = {
        "demo": tenant == "demo",
        "rows": list(rows),
        "backend": {"open": coverage.summary_of(result)["open"]},
    }
    return {"rows": rows, "processes": {f"{name} | {tenant}": process}}


def _check(computed: dict[str, dict[str, Any]]) -> None:
    """Fail unless the file holds ``computed`` - but for the frontend's
    column, which is not this side's - saying what differs, cut short. With
    ``UPDATE_SNAPSHOTS=1`` the entries are written, the frontend's answers
    kept as they were, and that fails too."""
    stored = _stored()
    wanted = copy.deepcopy(stored)
    diff: list[str] = []
    for section, entries in computed.items():
        for key, entry in entries.items():
            had = stored.get(section, {}).get(key, {})
            mine = {k: v for k, v in had.items() if k != "frontend"}
            diff += unified_diff(
                _dump(mine).splitlines(),
                _dump(entry).splitlines(),
                f"snapshots/{ROWS} {section}[{key}]",
                "computed now",
                lineterm="",
                n=2,
            )
            wanted.setdefault(section, {})[key] = {
                **entry,
                "frontend": had.get("frontend"),
            }
    if not diff:
        return
    if _updating():
        (SNAPSHOTS / ROWS).write_text(_dump(wanted), "utf-8")
    more = len(diff) - DIFF_LINES
    pytest.fail(
        "\n".join(
            [
                *diff[:DIFF_LINES],
                *([f"... and {more} more lines of the diff"] if more > 0 else []),
                REWRITTEN_HINT if _updating() else UPDATE_HINT,
            ]
        ),
        pytrace=False,
    )


async def _name_the_competence(db, tenant) -> None:
    """The factory titles a competence at random and a ground carries the
    title: the one a matched state makes gets a name that is the same on
    every run, and its mapping's fingerprint follows."""
    found = (
        (await db.execute(select(Competence).where(Competence.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(found) <= 1, "two competences: which is which is not settled here"
    for competence in found:
        competence.title = "The competence"
        await db.execute(
            update(CompetenceMappingState)
            .where(CompetenceMappingState.competence_id == competence.id)
            .values(
                source_fingerprint=source_fingerprint(
                    competence.title, competence.description
                )
            )
        )
    await db.commit()


async def _stored_rule_off(db, tenant, result: dict[str, Any]) -> list[str]:
    """Where ``coverage.ai_step_bot`` does not say what the row's ``ai_step``
    says. It is the same rule spelled a second time, for a step as stored -
    a run is reported with no coverage row at hand (``runs_service``) - and
    names the step's agent exactly where AI does the step; [] when the two
    agree on every step of the process."""
    steps = {
        step.id: step
        for step in (
            await db.execute(
                select(WorkStep).where(WorkStep.container_id == result["container_id"])
            )
        ).scalars()
    }
    off = []
    for row in result["steps"]:
        bot = await coverage.ai_step_bot(db, tenant.id, steps[row["step_id"]])
        if (bot is not None) != row["ai_step"]:
            off.append(
                f"step {row['position']}: ai_step_bot is "
                f"{'an agent' if bot is not None else 'None'}, "
                f"the row's ai_step is {row['ai_step']}"
            )
    return off


@pytest.mark.parametrize("state", STATES, ids="/".join)
async def test_the_rows_of_a_state(db, tenant, user, seeded, state):
    name = "/".join(state)
    container = (await _process_of_one_step(db, tenant, user, *state))[0]
    await _name_the_competence(db, tenant)
    labels = await _named(db, await _labels(db, tenant.id), container, name)
    rows: dict[str, Any] = {}
    off: list[str] = []
    for where in TENANTS:
        tenant.is_demo = where == "demo"
        await db.commit()
        result = await coverage.compute(db, tenant.id, container.id)
        off += [
            f"{where}: {line}" for line in await _stored_rule_off(db, tenant, result)
        ]
        # A process of one step says nothing its row does not.
        rows |= _entries(result, labels, name, where)["rows"]
    assert off == [], "\n".join(off)
    # One row a tenant: with none computed, nothing below would be compared.
    assert len(rows) == len(TENANTS), f"{name}: {len(rows)} rows computed"
    _check({"rows": rows})


async def test_the_rows_of_the_synthetic_process(
    db,
    tenant,
    user,
    seeded,
    assessment_statuses,
    assessment_types,
    default_answer_scale,
    monkeypatch,
):
    monkeypatch.setattr(coverage, "datetime", _FrozenDatetime)
    container, more, _scope = await _synthetic_process(db, tenant, user)
    labels = await _named(db, await _labels(db, tenant.id) | more, container, SYNTHETIC)
    computed: dict[str, dict[str, Any]] = {"rows": {}, "processes": {}}
    off: list[str] = []
    for where in TENANTS:
        tenant.is_demo = where == "demo"
        await db.commit()
        result = await coverage.compute(db, tenant.id, container.id, user_id=user.id)
        off += [
            f"{where}: {line}" for line in await _stored_rule_off(db, tenant, result)
        ]
        for section, entries in _entries(result, labels, SYNTHETIC, where).items():
            computed[section] |= entries
    assert off == [], "\n".join(off)
    # A row for every step the process has, on each tenant.
    steps = await db.scalar(
        select(func.count())
        .select_from(WorkStep)
        .where(WorkStep.container_id == container.id)
    )
    assert steps and len(computed["rows"]) == steps * len(TENANTS), (
        f"{len(computed['rows'])} rows computed of {steps} steps"
    )
    _check(computed)


def test_the_file_has_the_rows_of_these_processes_and_no_other():
    """A state taken off the table must not leave rows nothing compares."""
    stored = _stored()
    assert stored, f"snapshots/{ROWS} is not there.\n{RENEW_HINT}"
    processes = {f"{SYNTHETIC} | {where}" for where in TENANTS}
    assert set(stored.get("processes", {})) == processes, RENEW_HINT
    of_states = {
        f"{'/'.join(state)} | {where}" for state in STATES for where in TENANTS
    }
    of_processes = {key for p in stored["processes"].values() for key in p["rows"]}
    assert set(stored.get("rows", {})) == of_states | of_processes, (
        f"snapshots/{ROWS} does not hold the rows of the table's states and of "
        "the synthetic process, each once: delete the file, or the rows nothing "
        f"computes any more.\n{RENEW_HINT}"
    )


def test_either_writer_writes_the_file_the_same():
    """Read and written back it is the same text, so a rewrite by pytest or
    by vitest changes only what it means to change."""
    path = SNAPSHOTS / ROWS
    assert path.exists(), f"snapshots/{ROWS} is not there.\n{RENEW_HINT}"
    text = path.read_text("utf-8")
    written = _dump(json.loads(text))
    if written == text:
        return
    # Not an assert on the two texts: its diff would be the whole file.
    lines = zip_longest(text.splitlines(), written.splitlines())
    at, has, wants = next(
        ((n, has, wants) for n, (has, wants) in enumerate(lines, 1) if has != wants),
        (0, None, None),
    )
    where = (
        f"First at line {at}:\n  the file:   {has!r}\n  the writer: {wants!r}"
        if at
        else "The lines are the same: it is the end of the file, one newline."
    )
    pytest.fail(
        f"snapshots/{ROWS} is not in the writer's form: two-space indent, sorted "
        f"keys, one field a line. {where}\n"
        "A part written by hand - 'divergences' - goes in as "
        "test_the_two_sides_say_the_same_but_where_the_file_says_they_do_not "
        f"prints it.\n{RENEW_HINT}",
        pytrace=False,
    )


def _divergences(stored: dict[str, Any]) -> list[dict[str, Any]]:
    """Where the two columns do not say the same: per sign and pair of
    answers, the rows - and the processes whose open items the two pages
    would count differently. An item the process page does not list (the
    bots on a demo) is one the list page counts none of."""
    found: dict[tuple[str, str, str], list[str]] = {}

    def differs(sign: str, backend: Any, frontend: Any, key: str) -> None:
        found.setdefault((sign, _dump(backend), _dump(frontend)), []).append(key)

    for key, entry in stored["rows"].items():
        backend, frontend = entry["backend"], entry["frontend"]
        # The row's own word: the bucket is of the hours, which are people's on
        # a step of an AI lane with no AI role (HRP-1416).
        if (lane := entry["row"]["lane"]) != frontend["lane"]:
            differs("lane", lane, frontend["lane"], key)
        if backend["open"] != frontend["todos"]:
            differs("open_items", backend["open"], frontend["todos"], key)
        if backend["ai_step"] != frontend["ai_step"]:
            differs("ai_step", backend["ai_step"], frontend["ai_step"], key)
    for key, process in stored["processes"].items():
        counted, listed = process["backend"]["open"], process["frontend"]["open"]
        if {item: n for item, n in counted.items() if n or item in listed} != listed:
            differs("open_items", counted, listed, key)
    return [
        {
            "sign": sign,
            "backend": json.loads(backend),
            "frontend": json.loads(frontend),
            "rows": sorted(rows),
        }
        for (sign, backend, frontend), rows in sorted(found.items())
    ]


def test_the_two_sides_say_the_same_but_where_the_file_says_they_do_not():
    """The backend's column against the frontend's, row by row. What differs
    is in ``divergences`` of the file, written by hand: a new one fails here
    until it is written down, and one that is gone until it is taken out -
    which of the two answers is right is a question for the product.

    The one there is today: a step nobody classified has no lane
    (``lane_of`` - no sum counts it), and the frontend draws it in the
    People lane (``laneOf`` - "drawn with people, who do it today")."""
    stored = _stored()
    assert stored, f"snapshots/{ROWS} is not there.\n{RENEW_HINT}"
    unanswered = sorted(
        f"{section}[{key}]"
        for section in ("rows", "processes")
        for key, entry in stored.get(section, {}).items()
        if entry.get("frontend") is None
    )
    assert not unanswered, (
        f"the frontend's column is not written for {len(unanswered)} entries "
        f"({', '.join(unanswered[:3])}, ...): step 2 of the three.\n{RENEW_HINT}"
    )
    found = _divergences(stored)
    written = stored.get("divergences", [])
    if found == written:
        return
    # What was found, as it stands in the file: its first key, at the
    # writer's indent - and printed bare, to be copied as it is.
    lines = textwrap.indent(f'"divergences": {_dump(found).rstrip()},', "  ")
    pytest.fail(
        f"the two sides do not differ where snapshots/{ROWS} says they do, "
        f"under 'divergences':\n{_dump(written)}"
        "What differs now is a finding, and a question for the product. To "
        "write it down - or to take out what is gone - put these lines in by "
        "hand as the first key of the file, as they stand here (the file is "
        f"held to its writer's form, byte for byte):\n{lines}",
        pytrace=False,
    )
