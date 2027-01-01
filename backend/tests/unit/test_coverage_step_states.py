"""HRP-1385: the table of step states - what ``coverage.compute`` and
``coverage.summary_of`` say of one step for the combinations of what the
code reads off it. The rows are in ``snapshots/coverage_step_states.json``,
one line each; they are what the code answers today, right or not - a row
that looks wrong is a question for the product, not something this table
decides.

A feature of the zone that adds a state adds a value here; the rows it
changes show as a diff of the file. Read the diff, then accept it::

    UPDATE_SNAPSHOTS=1 pytest tests/unit/test_coverage_step_states.py

(a run that rewrites the file fails; the next one, without the variable, is
the green one).

The first five axes are a full product for the three lanes a step is
dragged between; every other value is added to the few states where it
tells something apart (``POINTS``), not multiplied through. Each axis, with
where ``coverage.py`` reads it:

* lane - how the step got its mode, ``effective_mode`` ->
  ``BUCKET_OF_MODE`` / ``lane_of``. By its codes: ``ai``
  (``automatable``), ``review`` (``draft_then_review``), ``people``
  (``blocked_judgment``), ``physical`` (``blocked_physical`` with a
  capability beside the boundary code). By what the step answers for:
  ``review-required`` (``automation_mode``; the same ``responsibility`` asks
  for a checker whoever does the step, ``needs_accountable``). By hand,
  ``manual_mode``: ``people`` with a role, and ``ai-by-hand`` /
  ``review-by-hand`` where no role takes the step - the ``awaiting_role``
  of ``summary_of``. Out of the match: ``out-of-scope`` (a boundary code
  alone), ``no-capability`` (the company's word that none is needed, no
  mode at all) and ``unclassified`` (typed in, never classified - in no
  bucket).
* role - an AI role, a pack, takes the step: ``step_role`` in
  ``_match_agent`` -> the row's ``agent``. Without one the hours of a step in
  an AI lane are people's (``hours_lane_of``, HRP-1416).
* bot - what stands on the step: the step's ``manual_agent_id`` in
  ``_match_agent`` -> ``agent["agent_id"]``. One request cannot put a bot
  on a step without a role (``service._ensure_step_bot``), but what happens
  to the bot afterwards does not take it off: ``bot-off`` - switched off,
  no longer in ``_agent_layer``; ``bot-other-role`` - moved to another
  role, so ``_match_agent`` passes it over.
* code - code does the step: ``step.by_code``, or the category ``code`` of
  its bot -> ``code_does`` in ``compute``. Without a role the mark has no
  effect: a PATCH refuses it, but a breakdown may store it (HRP-1383) and the
  role of a marked step can go.
* executor - who does the step: ``assigned``, named by the company
  (``service.step_executor_ids`` -> ``executors``, the verdict ``human``);
  ``matched``, found by an assessment and not named (``_match_human`` ->
  ``candidates``, ``gap_kind``'s ``unassigned``); ``free``, neither - nobody
  holds the step's codes. ``matched-busy`` is ``matched`` with the same
  person named on a step of another process, archived along with this one.
* ``instruction`` - the bot instruction is written: ``skill_status`` ->
  ``needs_instruction`` -> ``gap_kind``.
* ``checker`` - the accountable person is named: ``needs_accountable``.
* tenant - a demo sandbox: ``tenant.is_demo`` -> ``agent_required`` in
  ``compute`` -> ``gap_kind`` and ``summary_of``.
* container - archived: ``container.status``. What is pinned is that the
  archive changes nothing in a row - ``compute`` only passes the status on -
  with one exception the ``matched-busy`` state shows: a candidate's load
  leaves out the steps of archived processes (``_assigned_steps``).

Nothing else varies: no run is reported, no hire need is open, nobody is on
leave.

Two answers of this table look like mistakes and are not - approved as rules
on 28.12, do not "fix" them:

* a step with a bot and without the "code does it" mark has its hours in
  ``automated`` while its To finish item still says ``not_automated_yet``:
  the bot stands on the step, its instruction is not written;
* an archived process keeps its numbers and its open items: the archive
  changes the access to a process, not what is known of it.

A row reads: the verdict; the bucket of the step's hours (``bucket_of``) -
its lane's, but ``stays`` for a step of an AI lane with no role;
``code_does``; what is left to do - the row's ``todo`` and the To finish
items ``summary_of`` counts; the step's 100 yearly hours by bucket (moves /
to review / stays), what its checker keeps after review and what is
automated today; where the match found people, each one's load (steps
assigned / steps matched). The step is alone in its process, so the
hours read as its shares; the percentages themselves need four steps
(``MIN_STEPS_FOR_SHARES``, pinned in ``test_coverage_matching.py``).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.schemas import AgentUpdate
from app.modules.work import coverage, service
from app.modules.work.models import WorkStep, WorkStepSkill
from app.modules.work.schemas import ContainerUpdate, StepCreate, StepUpdate

from tests.unit.test_coverage_matching import (
    _agent,
    _competence,
    _container,
    _done,
    _employee,
    _pack_id,
    _step,
    no_mapping_enqueue,
    seeded,
)
from tests.unit.test_coverage_snapshot import (
    SNAPSHOTS,
    UPDATE_HINT,
    check_snapshots,
    snapshot_diff,
)

__all__ = ["no_mapping_enqueue", "seeded"]

TABLE = "coverage_step_states.json"

# (lane, role) -> the step that is such a one: what it is created with and,
# under ``manual_mode``, the mode the company then sets by hand.
STEP_OF: dict[tuple[str, str], dict[str, Any]] = {
    # The first pack that holds P1 takes it; a strong code alone is AI's.
    ("ai", "role"): {"primitive_codes": ["P1"]},
    # Two strong codes no one pack holds together.
    ("ai", "no-role"): {"primitive_codes": ["P11", "P12"]},
    # P5 is a draft code and the drafting pack holds both.
    ("review", "role"): {"primitive_codes": ["P1", "P5"]},
    # A draft code no pack holds.
    ("review", "no-role"): {"primitive_codes": ["P13"]},
    # Dragged to the People lane: the role still matches its codes.
    ("people", "role"): {"primitive_codes": ["P1"], "manual_mode": "blocked_judgment"},
    # A judgement code no pack holds.
    ("people", "no-role"): {"primitive_codes": ["P6"]},
    # The same judgement code dragged to an AI lane: no role to do it.
    ("ai-by-hand", "no-role"): {
        "primitive_codes": ["P6"],
        "manual_mode": "automatable",
    },
    ("review-by-hand", "no-role"): {
        "primitive_codes": ["P6"],
        "manual_mode": "draft_then_review",
    },
    # A formal signature makes any step one to review.
    ("review-required", "role"): {
        "primitive_codes": ["P1"],
        "responsibility": "formal",
    },
    ("review-required", "no-role"): {
        "primitive_codes": ["P13"],
        "responsibility": "formal",
    },
    # A boundary code beside a capability: in scope, and blocked.
    ("physical", "no-role"): {"primitive_codes": ["P1", "B1"]},
    ("out-of-scope", "no-role"): {"primitive_codes": ["B1"]},
    ("no-capability", "no-role"): {"primitive_codes": []},
    ("unclassified", "no-role"): {},
}
# The pack whose bot can stand on the step with a role, by lane.
BOT_PACK = {"ai": "extraction", "review": "drafting", "people": "extraction"}
# The role a bot is moved to for ``bot-other-role``: none of the steps'.
OTHER_PACK = "coordinator"

STATES: list[tuple[str, ...]] = [
    (lane, role, bot, code, executor)
    for lane in ("ai", "review", "people")
    for role, bot, code in (
        ("role", "no-bot", "no-code"),
        # A model's bot.
        ("role", "bot", "no-code"),
        # Marked as done by code, no bot.
        ("role", "no-bot", "code"),
        # A code bot.
        ("role", "bot", "code"),
        ("no-role", "no-bot", "no-code"),
        # Marked as done by code while no role takes the step.
        ("no-role", "no-bot", "code"),
    )
    for executor in ("free", "assigned")
]

_PLAIN = ("no-bot", "no-code")
# The values that are not multiplied through: each stands where it tells
# two answers apart.
POINTS: list[tuple[str, ...]] = [
    # The instruction is written: a company's step still waits for its bot,
    # a demo's is closed (``gap_kind(agent_required)``).
    ("ai", "role", *_PLAIN, "free", "instruction"),
    ("ai", "role", "bot", "no-code", "free", "instruction"),
    ("review", "role", *_PLAIN, "free", "instruction"),
    ("review", "role", "bot", "no-code", "free", "instruction"),
    # An AI lane set by hand with no role: a bot's item for a company, the
    # people's on a demo; with someone assigned it waits for neither.
    ("ai-by-hand", "no-role", *_PLAIN, "free"),
    ("ai-by-hand", "no-role", *_PLAIN, "assigned"),
    ("review-by-hand", "no-role", *_PLAIN, "free"),
    # Found by an assessment, not named: unassigned, not a gap - and behind
    # an AI role, a backup that changes nothing.
    ("ai", "no-role", *_PLAIN, "matched"),
    ("review", "no-role", *_PLAIN, "matched"),
    ("people", "no-role", *_PLAIN, "matched"),
    ("ai", "role", *_PLAIN, "matched"),
    # The archive takes the person's other step out of their load.
    ("ai", "no-role", *_PLAIN, "matched-busy"),
    # The modes the three lanes do not reach, and the steps out of the match.
    ("review-required", "role", *_PLAIN, "free"),
    ("review-required", "role", *_PLAIN, "assigned"),
    ("review-required", "no-role", *_PLAIN, "free"),
    ("physical", "no-role", *_PLAIN, "free"),
    ("physical", "no-role", *_PLAIN, "assigned"),
    ("out-of-scope", "no-role", *_PLAIN, "free"),
    ("out-of-scope", "no-role", *_PLAIN, "assigned"),
    ("no-capability", "no-role", *_PLAIN, "free"),
    ("unclassified", "no-role", *_PLAIN, "free"),
    ("unclassified", "no-role", *_PLAIN, "assigned"),
    # The bot is still stored on the step and no longer stands on it.
    ("ai", "role", "bot-off", "no-code", "free"),
    ("ai", "role", "bot-other-role", "no-code", "free"),
    ("review", "role", "bot-off", "no-code", "free"),
    ("review", "role", "bot-other-role", "no-code", "free"),
    # A code bot switched off: nothing marks the step as code's any more.
    ("ai", "role", "bot-off", "code", "free"),
    # The checker is named.
    ("review", "role", *_PLAIN, "free", "checker"),
    ("review", "role", "bot", "no-code", "free", "checker"),
]
STATES += POINTS


async def _process_of_one_step(
    db, tenant, user, lane, role, bot, code, executor, *more
) -> list:
    """A process whose only step is in the state, put there the way the
    company would: through the service, where it lets one. Returns it first,
    then any other process the state needs - archived along with it."""
    spec = dict(STEP_OF[lane, role])
    manual_mode = spec.pop("manual_mode", None)
    container = await _container(db, tenant, user)
    step = await service.create_step(
        db,
        tenant.id,
        container.id,
        StepCreate(title="The step", hours_per_run=1, runs_per_year=100, **spec),
    )
    changes: dict[str, Any] = {}
    if manual_mode:
        changes["manual_mode"] = manual_mode
    if bot != "no-bot":
        on_step = await _agent(
            db,
            tenant,
            user,
            BOT_PACK[lane],
            category="code" if code == "code" else "other",
        )
        changes["manual_agent_id"] = on_step["id"]
    elif code == "code" and role == "role":
        changes["by_code"] = True
    elif code == "code":
        # HRP-1416: a PATCH refuses the mark without a role; a breakdown
        # writes it straight to the row.
        (await db.get(WorkStep, step["id"])).by_code = True
        await db.commit()
    if executor == "assigned":
        changes["executor_employee_ids"] = [(await _employee(db, tenant)).id]
    if "checker" in more:
        checker = await _employee(db, tenant, last_name="Checker")
        changes["accountable_employee_id"] = checker.id
    if changes:
        await service.update_step(db, tenant.id, step["id"], StepUpdate(**changes))
    # What happens to a bot after it was put on the step: neither takes it
    # off - the service leaves ``manual_agent_id`` as it was.
    if bot == "bot-off":
        await agents_service.delete_agent(db, tenant.id, on_step["id"], user_id=user.id)
    if bot == "bot-other-role":
        await agents_service.update_agent(
            db,
            tenant.id,
            on_step["id"],
            AgentUpdate(pack_id=await _pack_id(db, OTHER_PACK)),
            user_id=user.id,
        )
    if "instruction" in more:
        db.add(
            WorkStepSkill(
                tenant_id=tenant.id,
                step_id=step["id"],
                catalog_version=service.CATALOG_VERSION,
                # ``ready`` reads the same whatever the clock says; only a
                # row left in ``generating`` times out.
                status="ready",
                content="# skill",
            )
        )
        await db.commit()
    containers = [container]
    if executor.startswith("matched"):
        # One person whose completed assessment confirms every code of the step.
        person = await _employee(db, tenant, last_name="Matched")
        confirmed = await _competence(db, tenant.id, spec["primitive_codes"])
        await _done(db, tenant, person, confirmed, 90)
        if executor == "matched-busy":
            other = await _container(db, tenant, user, title="Another process")
            theirs = await _step(db, tenant, other, ["P1"])
            await service.update_step(
                db,
                tenant.id,
                theirs["id"],
                StepUpdate(executor_employee_ids=[person.id]),
            )
            containers.append(other)
    return containers


def _row(result: dict[str, Any]) -> str:
    """One line of the table: the outputs of the process's only step."""
    (step,) = result["steps"]
    hours = result["hours"]
    # Each open item as many times as it is counted: once, on one step.
    left = [k for k, n in coverage.summary_of(result)["open"].items() for _ in range(n)]
    load = [f"{c['load_assigned']}/{c['load_matched']}" for c in step["candidates"]]
    cells = (
        (f"verdict={step['verdict']}", 15),
        (f"bucket={coverage.bucket_of(step)}", 17),
        (f"code_does={'yes' if step['code_does'] else 'no'}", 14),
        (f"todo={step['todo'] or '-'}", 23),
        (f"left={'+'.join(left) or '-'}", 32),
        (
            f"hours={hours['moves']:g}/{hours['to_review']:g}/{hours['stays']:g}",
            16,
        ),
        (f"after={hours['to_review_after']:g}", 10),
        (f"automated={hours['automated']:g}", 14),
        # Only where the match found someone.
        (f"load={','.join(load)}" if load else "", 0),
    )
    # A cell wider than its column pushes the rest of its row, no more.
    return "".join(f"{cell} ".ljust(width) for cell, width in cells).rstrip()


@pytest.mark.parametrize("state", STATES, ids="/".join)
async def test_step_state(db, tenant, user, seeded, state):
    containers = await _process_of_one_step(db, tenant, user, *state)
    rows = {}
    for archived in (False, True):
        if archived:
            for container in containers:
                await service.update_container(
                    db, tenant.id, container.id, ContainerUpdate(status="archived")
                )
        for demo in (False, True):
            tenant.is_demo = demo
            await db.commit()
            result = await coverage.compute(db, tenant.id, containers[0].id)
            where = f"{'demo' if demo else 'company'}/{'archived' if archived else 'active'}"
            rows[where] = _row(result)
    check_snapshots(snapshot_diff(TABLE, rows, key="/".join(state)))


def test_the_table_has_the_rows_of_these_states_and_no_other():
    """A state taken off the axes must not leave rows nothing compares."""
    stored = set(json.loads((SNAPSHOTS / TABLE).read_text()))
    assert stored == {"/".join(state) for state in STATES}, (
        f"delete snapshots/{TABLE} and write it anew:\n{UPDATE_HINT}"
    )
