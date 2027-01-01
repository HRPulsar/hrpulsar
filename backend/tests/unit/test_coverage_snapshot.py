"""HRP-1385: the reference of the Coverage arithmetic - what
``coverage.compute`` and ``coverage.summary_of`` return, whole, on the
processes the demo seed builds and on one made-up process that carries what
the seed leaves out.

Every key of the answer is in the snapshot, so any change of the arithmetic
shows as a diff of a file in ``snapshots/``. A diff is not a defect by
itself: the snapshot changes with every feature of the zone, and saying so
is its job. Read the diff, then accept it::

    UPDATE_SNAPSHOTS=1 pytest tests/unit/test_coverage_snapshot.py

A run that rewrites a file fails, on purpose: left in a shell profile or a
CI step, the variable would otherwise pass whatever the code does. The run
after it, without the variable, is the green one.

Two sets of files:

* ``coverage_demo_<process>.json`` - the four processes of the demo seed on
  a demo tenant: ``compute`` and ``summary``;
* ``coverage_synthetic.json`` - a process of a company that is not a demo,
  with what the seed has none of: an hourly rate and a step's own, people
  named to do a step and people the match finds, a person who could grow
  into a step, a checker, a written instruction, a hire need, a lane set by
  hand, a role named by hand over an instruction written for the role
  before it, a step's own review share, steps out of scope and one never
  classified, a bot switched off and a bot of another role. Besides
  ``compute`` and ``summary`` it holds ``money_without_company_rate`` -
  ``money_of`` over the same rows as if the company had no hourly rate, so
  only the step that names its own is priced and the rest are ``unpriced``
  - and the answer after ``redact_people`` for both kinds of reader: one
  with no limit, who gets the lists cut to ``CANDIDATES_SHOWN``, and one
  whose HR scope holds only some of the people.

What keeps the files the same byte for byte:

* time - ``datetime.now`` is frozen in the seed and in ``coverage``;
* language - the seed is pinned to ``en``, whatever the environment says;
* ids - every UUID becomes a label read off the tenant's own rows
  (``step:3``, ``employee:Jane Doe``); an id with no label fails the test,
  and so do two ids under one label;
* order - keys are sorted and lists keep the order ``compute`` gives them.

What the reference does not pin:

* ``mapping_pending`` - nothing is enqueued in the suite, so it is what the
  stubs of the mapping and the subject-fit runs answer;
* an instruction left in ``generating`` - only "now" is frozen, a row's
  ``updated_at`` is the database's own clock. No such row is written here;
  the day one is, its timeout (``service.effective_skill_status``) will be
  read against a frozen 2026-01-15 and never pass;
* the talent card of a hire need, and ``compute`` asked without people or
  without the right to start a mapping;
* the order of people and of bots where it is the database's collation
  that decides: candidates come by ``User.last_name``
  (``coverage._human_layer``), bots by ``AIAgent.name``
  (``ai_workforce.service.list_agents``). On the names used here every
  collation agrees; if the files differ between two clusters, look there.
"""

from __future__ import annotations

import copy
import json
import os
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from difflib import unified_diff
from pathlib import Path
from typing import Any

import pytest
from app.config import settings
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgent, AIAgentPack
from app.modules.ai_workforce.schemas import AgentUpdate
from app.modules.assessment.models import Assessment
from app.modules.auth.models import User
from app.modules.company.models import Division
from app.modules.competence.models import Competence
from app.modules.demo import seed
from app.modules.demo.seed_data_work import WORK_CONTAINERS
from app.modules.employee.models import Employee
from app.modules.primitives.mapping_service import source_fingerprint
from app.modules.primitives.models import CompetenceMappingState
from app.modules.work import coverage, service
from app.modules.work.models import WorkContainer, WorkStep, WorkStepSkill
from app.modules.work.schemas import HireNeedCreate, StepCreate, StepUpdate
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit.test_coverage_matching import (
    _agent,
    _competence,
    _container,
    _done,
    _employee,
    _pack_id,
)
from tests.unit.test_demo_seed_work import (
    _assessments,
    _catalog,
    _no_mapping_enqueue,
    _seed,
    _seed_origin_levels,
)

__all__ = ["_assessments", "_catalog", "_no_mapping_enqueue", "_seed_origin_levels"]

SNAPSHOTS = Path(__file__).parent / "snapshots"
SYNTHETIC = "coverage_synthetic.json"
UPDATE_HINT = (
    "If the change is meant, accept it and commit the files:\n"
    "  UPDATE_SNAPSHOTS=1 pytest tests/unit/test_coverage_snapshot.py"
    " tests/unit/test_coverage_step_states.py"
)
REWRITTEN_HINT = (
    "snapshot rewritten: review the diff and re-run without UPDATE_SNAPSHOTS"
)
# How much of a diff a failure prints; the rest is in the files.
DIFF_LINES = 60
_RAW_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# The seed dates the run reports back from "now" and ``compute`` reads them
# against "now": both are this instant.
FROZEN_NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_NOW.astimezone(tz or UTC)


def _updating() -> bool:
    return os.environ.get("UPDATE_SNAPSHOTS") == "1"


def _dump(value: Any) -> str:
    # One field per line and sorted keys, so ``git diff`` reads by eye.
    # Floats go as they are: rounding is behaviour.
    return json.dumps(value, indent=2, sort_keys=True) + "\n"


def snapshot_diff(name: str, actual: Any, key: str | None = None) -> str | None:
    """None when ``actual`` is what ``snapshots/<name>`` holds - under
    ``key`` when one is given, the file then being a table of entries -
    else what to say of it: the diff, cut short. With ``UPDATE_SNAPSHOTS=1``
    a file that differs is rewritten and that is said instead: a run that
    changed a snapshot has not passed (``check_snapshots``)."""
    path = SNAPSHOTS / name
    stored = path.read_text() if path.exists() else ""
    text = _dump(actual)
    assert not _RAW_ID.search(text), f"{name}: a raw id is left in the snapshot"
    if key is None:
        expected, updated = stored, text
    else:
        table = json.loads(stored or "{}")
        expected, updated = _dump(table.get(key)), _dump({**table, key: actual})
    if text == expected:
        return None
    where = f"snapshots/{name}{f' [{key}]' if key else ''}"
    if _updating():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(updated)
        return f"{where}: rewritten"
    diff = list(
        unified_diff(
            expected.splitlines(),
            text.splitlines(),
            "snapshot",
            "computed now",
            lineterm="",
            n=2,
        )
    )
    more = len(diff) - DIFF_LINES
    return "\n".join(
        [
            f"{where} is not what is computed now:",
            *diff[:DIFF_LINES],
            *([f"... and {more} more lines of the diff"] if more > 0 else []),
        ]
    )


def check_snapshots(*diffs: str | None) -> None:
    """Fail on whatever ``snapshot_diff`` found, saying what to do next."""
    found = [d for d in diffs if d]
    if found:
        hint = REWRITTEN_HINT if _updating() else UPDATE_HINT
        pytest.fail("\n\n".join([*found, hint]), pytrace=False)


async def _labels(db: AsyncSession, tenant_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """A stable name for every id of the tenant a coverage answer may carry;
    ``_named`` adds the container and its steps."""
    person = User.first_name + " " + User.last_name
    sources = {
        "employee": select(Employee.id, person)
        .join(User, User.id == Employee.user_id)
        .where(Employee.tenant_id == tenant_id),
        "assessment": select(
            Assessment.id, person + " / " + func.coalesce(Assessment.title, "untitled")
        )
        .join(Employee, Employee.id == Assessment.employee_id)
        .join(User, User.id == Employee.user_id)
        .where(Assessment.tenant_id == tenant_id),
        "competence": select(Competence.id, Competence.title).where(
            Competence.tenant_id == tenant_id
        ),
        "agent": select(AIAgent.id, AIAgent.name).where(AIAgent.tenant_id == tenant_id),
        "pack": select(AIAgentPack.id, AIAgentPack.code).where(
            or_(AIAgentPack.tenant_id.is_(None), AIAgentPack.tenant_id == tenant_id)
        ),
    }
    labels: dict[uuid.UUID, str] = {}
    for kind, query in sources.items():
        for row_id, name in (await db.execute(query)).tuples():
            labels[row_id] = f"{kind}:{name}"
    return labels


async def _named(
    db: AsyncSession,
    labels: dict[uuid.UUID, str],
    container: WorkContainer,
    key: str,
) -> dict[uuid.UUID, str]:
    """``labels`` with the container and its steps by position - read off
    the database, not off the answer being labelled, or a row's ``step_id``
    would only ever say what its own ``position`` says. Two ids under one
    label would hide one standing in for the other, so that fails."""
    steps = await db.execute(
        select(WorkStep.id, WorkStep.position).where(
            WorkStep.container_id == container.id
        )
    )
    named = {
        **labels,
        container.id: f"container:{key}",
        **{step_id: f"step:{position}" for step_id, position in steps.tuples()},
    }
    assert len(set(named.values())) == len(named), "two ids share a label"
    return named


def _labelled(value: Any, labels: dict[uuid.UUID, str], where: str = "") -> Any:
    """``value`` with every id replaced by its label and every time by its
    ISO text - dict keys too: ``packs`` is keyed by id."""
    if isinstance(value, uuid.UUID):
        assert value in labels, f"{where}: an id of a table `_labels` does not read"
        return labels[value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {
            _labelled(k, labels, where): _labelled(v, labels, f"{where}.{k}")
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_labelled(v, labels, where) for v in value]
    return value


async def test_compute_on_the_demo_processes_matches_the_snapshot(
    db: AsyncSession, tenant, user, monkeypatch
):
    monkeypatch.setattr(seed, "datetime", _FrozenDatetime)
    monkeypatch.setattr(coverage, "datetime", _FrozenDatetime)
    # The seed renders in the deployment's default locale (``seed_locale``).
    monkeypatch.setattr(settings, "default_locale", "en")
    # One seed for all four processes: it is most of this test's time.
    await _seed(db, tenant, user)
    labels = await _labels(db, tenant.id)

    diffs = []
    for spec in WORK_CONTAINERS:
        container = (
            await db.execute(
                select(WorkContainer).where(
                    WorkContainer.tenant_id == tenant.id,
                    WorkContainer.title == spec["title"],
                )
            )
        ).scalar_one()
        # A manager's read, as the process page makes it.
        result = await coverage.compute(db, tenant.id, container.id, user_id=user.id)
        summary = coverage.summary_of(result)
        diffs.append(
            snapshot_diff(
                f"coverage_demo_{spec['key']}.json",
                _labelled(
                    {"compute": result, "summary": summary},
                    await _named(db, labels, container, spec["key"]),
                ),
            )
        )
    check_snapshots(*diffs)


# --- The synthetic process ----------------------------------------------------


async def _competence_called(db: AsyncSession, tenant, title: str, codes) -> Competence:
    """The factory's competence under a title that is the same on every run:
    its own is random, and a ground carries the title. The mapping's
    fingerprint follows, so the competence still reads as mapped."""
    competence = await _competence(db, tenant.id, codes)
    competence.title = title
    await db.execute(
        update(CompetenceMappingState)
        .where(CompetenceMappingState.competence_id == competence.id)
        .values(source_fingerprint=source_fingerprint(title, competence.description))
    )
    await db.commit()
    return competence


async def _synthetic_process(db: AsyncSession, tenant, user):
    """A process of a company that is not a demo, each step in a state the
    demo seed has none of. Returns the container, the labels of what only
    this process has (the hire need and its vacancy) and the HR scope of the
    reader ``redact_people`` cuts people for."""
    tenant.hourly_rate, tenant.hourly_rate_currency = Decimal("40.00"), "EUR"
    finance = Division(tenant_id=tenant.id, name="Finance", subject_area="finance")
    db.add(finance)
    await db.commit()

    assigned = await _employee(db, tenant, last_name="Assigned")
    matched = await _employee(db, tenant, last_name="Matched")
    checker = await _employee(db, tenant, last_name="Checker")
    growing = await _employee(db, tenant, last_name="Growing")
    growing.division_id = finance.id
    # One more than ``CANDIDATES_SHOWN``: every reader gets the list cut.
    crowd = [
        await _employee(db, tenant, last_name=f"Crowd{n:02}")
        for n in range(1, coverage.CANDIDATES_SHOWN + 2)
    ]
    await db.commit()

    judging = await _competence_called(db, tenant, "Risk judgement", ["P6", "P11"])
    settling = await _competence_called(db, tenant, "Conflict settling", ["P8"])
    talking = await _competence_called(db, tenant, "Customer talks", ["P7"])
    await _done(db, tenant, matched, judging, 90)
    # Below the passing score: confirms nothing, marks who could grow.
    await _done(db, tenant, growing, settling, 60)
    for n, person in enumerate(crowd):
        await _done(db, tenant, person, talking, 80 + n)

    reader = await _agent(db, tenant, user, "extraction", name="Reader")
    old_signer = await _agent(db, tenant, user, "extraction", name="Old signer")
    planner = await _agent(db, tenant, user, "coordinator", name="Planner")

    container = await _container(
        db, tenant, user, title="Order to cash", owner_id=user.id
    )

    async def step(title, codes, hours, runs, *, patch=None, **attrs):
        made = await service.create_step(
            db,
            tenant.id,
            container.id,
            StepCreate(
                title=title,
                primitive_codes=codes,
                hours_per_run=hours,
                runs_per_year=runs,
                **attrs,
            ),
        )
        if patch:
            await service.update_step(db, tenant.id, made["id"], StepUpdate(**patch))
        return made["id"]

    def instruction(step_id, pack_id=None):
        db.add(
            WorkStepSkill(
                tenant_id=tenant.id,
                step_id=step_id,
                pack_id=pack_id,
                catalog_version=service.CATALOG_VERSION,
                status="ready",
                content="# skill",
            )
        )

    # An AI step that is closed: a bot of its role and a written instruction.
    instruction(
        await step(
            "Extract the order data",
            ["P1"],
            2,
            100,
            patch={"manual_agent_id": reader["id"]},
        )
    )
    # AI drafts, a person checks: the instruction is written, the checker is
    # named and keeps a share of the hours that is the step's own; no bot.
    instruction(
        await step(
            "Draft the reply",
            ["P1", "P5"],
            1.5,
            40,
            patch={"accountable_employee_id": checker.id, "review_human_share": 30},
        )
    )
    # ``review_required`` by the signature, at the step's own rate; its bot
    # was switched off after it was put there.
    await step(
        "Sign the contract",
        ["P1"],
        1,
        50,
        responsibility="formal",
        patch={"manual_agent_id": old_signer["id"], "hourly_rate": 80},
    )
    await agents_service.delete_agent(db, tenant.id, old_signer["id"], user_id=user.id)
    # ``blocked_physical`` with a capability: two people named to do it.
    await step(
        "Check the goods on site",
        ["P1", "B1"],
        3,
        20,
        patch={"executor_employee_ids": [assigned.id, matched.id]},
    )
    # Out of scope, nobody on it, no estimate.
    await step("Hand over the keys", ["B1"], None, None)
    # Typed in and never classified.
    await step("Something typed in", None, 1, 10)
    # People do it and the match finds one person, who is not assigned.
    await step("Decide the priority", ["P6"], 2, 30)
    # Nobody holds it: a gap with someone who could grow, and a hire need.
    gap = await step("Settle the dispute", ["P8"], 4, 6, subject_area="finance")
    # More candidates than a reader is shown.
    await step("Talk the customer round", ["P7"], 1, 60)
    # Put in the AI lane by hand while no AI role takes it.
    await step(
        "Route the order", ["P13"], 0.5, 200, patch={"manual_mode": "automatable"}
    )
    # Its bot was moved to another role after it was put there.
    await step(
        "Plan the delivery",
        ["P1", "P11"],
        1,
        120,
        patch={"manual_agent_id": planner["id"]},
    )
    await agents_service.update_agent(
        db,
        tenant.id,
        planner["id"],
        AgentUpdate(pack_id=await _pack_id(db, "scripted_dialogue")),
        user_id=user.id,
    )
    # Code does it, and a person could: a backup behind the code.
    await step(
        "Send the reminders",
        ["P11"],
        0.25,
        400,
        patch={"by_code": True, "code_name": "Cron"},
    )
    # The company named another role by hand, and the instruction had been
    # written for the one the codes give: it is not this role's (HRP-863).
    instruction(
        await step(
            "Rewrite the terms",
            ["P1"],
            1,
            24,
            patch={"manual_pack_id": await _pack_id(db, "drafting")},
        ),
        await _pack_id(db, "extraction"),
    )
    await db.commit()

    need = await service.create_hire_need(
        db,
        tenant.id,
        container.id,
        HireNeedCreate(step_ids=[gap], internal_search_allowed=False),
        user_id=user.id,
    )
    more = {
        need.id: "hire_need:Settle the dispute",
        need.vacancy_id: "vacancy:Settle the dispute",
    }
    # Of the two people on the site check only one is the reader's to see;
    # of the crowd, one - who then reads as the only candidate.
    return container, more, {assigned.id, crowd[2].id}


async def test_compute_on_a_synthetic_process_matches_the_snapshot(
    db: AsyncSession, tenant, user, monkeypatch
):
    monkeypatch.setattr(coverage, "datetime", _FrozenDatetime)
    container, more, scope = await _synthetic_process(db, tenant, user)

    result = await coverage.compute(db, tenant.id, container.id, user_id=user.id)
    steps = (
        (
            await db.execute(
                select(WorkStep).where(WorkStep.container_id == container.id)
            )
        )
        .scalars()
        .all()
    )
    # The rows ``compute`` prices: in a bucket, with an estimate. Checked
    # against its own figure, so this is its selection and not a second one.
    estimated = [
        r
        for r in result["steps"]
        if coverage.bucket_of(r) is not None and r["hours_per_year"] is not None
    ]
    at_company_rate = {s.id: coverage.step_rate(s, tenant.hourly_rate) for s in steps}
    assert coverage.money_of(estimated, at_company_rate) == result["money"]
    answer = {
        "compute": result,
        "summary": coverage.summary_of(result),
        # The same rows had the company no hourly rate: only the step that
        # names its own is in the money, the rest are counted in ``unpriced``.
        "money_without_company_rate": coverage.money_of(
            estimated, {s.id: coverage.step_rate(s, None) for s in steps}
        ),
        # ``redact_people`` edits its argument, so each reader gets a copy.
        "redacted_unrestricted": coverage.redact_people(
            copy.deepcopy(result), visible=None
        ),
        "redacted_scoped": coverage.redact_people(copy.deepcopy(result), visible=scope),
    }
    named = await _named(
        db, await _labels(db, tenant.id) | more, container, "synthetic"
    )
    check_snapshots(snapshot_diff(SYNTHETIC, _labelled(answer, named)))


def test_every_file_in_snapshots_is_compared_by_a_test():
    """A file nothing compares any more must not stay - of a process dropped
    from the seed, say. The directory holds the synthetic process, the table
    of ``test_coverage_step_states.py``, the rows of
    ``test_coverage_step_rows.py`` and one file for each process of the demo
    seed, and no other."""
    assert {p.name for p in SNAPSHOTS.iterdir()} == {
        SYNTHETIC,
        "coverage_step_states.json",
        "coverage_step_rows.json",
        *(f"coverage_demo_{spec['key']}.json" for spec in WORK_CONTAINERS),
    }
