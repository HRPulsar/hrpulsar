"""Coverage matching (HRP-758, REFACTOR_PLAN §5): who covers each step of a
breakdown - an agent type, a person, or nobody - and how far the step can
move to an agent at all.

Pure arithmetic over the annotation, no LLM. Three queries and sets:

* the agent layer - a step is covered by a pack when its whole primitive
  set fits inside the pack's (``step ⊆ pack``); a registered agent of the
  tenant is named on a step only where the company put it there (HRP-1325)
  - one whose effective set ``pack ∪ add − remove`` holds the step is
  offered, not placed;
* the human layer - a cascade of two sources per person: ``assessed`` (the
  latest scored result of the competence is above the passing score stored on
  its assessment, or 75 without one: the gap rule of ``employee/issues.py``,
  HRP-1419) over ``expected`` (the grade matrix of the position requires the
  competence). One person must hold the whole set, and only an assessed code
  matches (HRP-913): ``expected`` ranks the executor picker and names what
  an assignee lacks;
* the automation mode - a function of the step's own annotation, in which
  accountability overrides capability: a boundary code blocks physically,
  a judgement code (``ai_verdict='no'``) blocks by judgement, a formal or
  regulatory signature or an external change needs review, and only a
  step made of strong codes alone is automatable.

Boundary codes leave the match through one function,
``count_toward_coverage``: a step with no cognitive code is out of scope -
it gets no executor verdict, no quality and no agent. Its hours are still
people's (HRP-1280): work on site, or a step someone only answers for, is
in the ``stays`` bucket like a judgement, and To finish asks for the
people who do it. HRP-1416: so are the hours of a step in an AI lane no
AI role takes - nobody would free them - until it has a role.
``hours_lane_of`` is the one rule every sum reads (``bucket_of``); only a
step typed in and never classified is in no bucket. The shares are yearly
hours (W6, decision 2026-09-11): a counted step without an estimate is in
no bucket and is counted as ``unestimated``; the percentages stay ``None``
on a breakdown of fewer than four counted steps (the 2026-08-31
reservation kept) and while no estimated hours are AI's or to review.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, TypedDict, cast

from sqlalchemy import ColumnElement, and_, func, or_, select, true, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import AppError
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgent
from app.modules.assessment.models import (
    Assessment,
    AssessmentResult,
    AssessmentStatus,
)
from app.modules.auth.models import User
from app.modules.company.models import Division, Tenant
from app.modules.company.subject_areas import effective_areas
from app.modules.competence.models import Competence
from app.modules.employee.issues import (
    NEWEST_FIRST,
    is_scored_gap,
    latest_scored,
    passing_bar,
)
from app.modules.employee.models import Employee
from app.modules.grade_system.models import GradeCompetenceLink, GradeSpecialization
from app.modules.position.models import Position
from app.modules.primitives.mapping_service import is_stale, lock_key
from app.modules.primitives.models import (
    CompetenceMappingState,
    CompetencePrimitive,
    Primitive,
)
from app.modules.work import fit_service, service
from app.modules.work.models import (
    RUN_STATUSES,
    WorkContainer,
    WorkHireNeed,
    WorkStep,
    WorkStepExecutor,
    WorkStepPrimitive,
    WorkStepRun,
    WorkStepSkill,
)
from app.modules.work.schemas import CoverageStep, Lane, TodoKey, Verdict
from app.modules.work.service import RUNS_WINDOW, get_container

logger = logging.getLogger(__name__)

# HRP-913 (review): how many candidates a row carries in full - score, load
# and grounds; ``candidates_count`` says how many there are. The rest are in
# the executor picker, which lists everyone.
CANDIDATES_SHOWN = 10

# Decision 2026-08-31, kept by W6: no percentage on two or three steps.
MIN_STEPS_FOR_SHARES = 4
# §5.1: rare work nobody answers for is an outsourcing candidate.
AGENCY_RUNS_PER_YEAR = 12
# W6 (§5.10): the open items are everything unclosed, not only "nobody
# does this". A step an agent type covers but the tenant has not actually
# automated - no bot of its own put on it (HRP-1325), or no skill file
# written for a bot that does not report its runs yet (HRP-1323) - is work
# not started, and it belongs on the same list.
# HRP-1198: so is a step people do where nobody is assigned yet
# (``unassigned``) - the match found someone, or someone this reader may
# not see, and the company has not confirmed them. HRP-1280: or any step
# of people's hours (``stays``) with nobody on it. The process screen lists
# them under To finish.
GAP_KINDS = ("no_owner", "not_automated_yet", "unassigned")
STRONG_VERDICTS = ("strong", "better_than_human")
# W6 (§5.3): the quality traffic light of a step - how well an agent does
# this work, next to the mode, which says what to do about it. Weakest
# first: a step is only as good as its weakest cognitive capability.
QUALITY_ORDER = ("no", "draft", "strong", "better_than_human")
# Modes in which an agent produces the work: the steps the weights wizard
# asks about. Whose hours a step's are is ``hours_lane_of``, not the mode.
CANDIDATE_MODES = ("automatable", "draft_then_review", "review_required")
BUCKET_OF_MODE = {
    "automatable": "moves",
    "draft_then_review": "to_review",
    "review_required": "to_review",
    "blocked_judgment": "stays",
    "blocked_physical": "stays",
}
# HRP-1396: the hours buckets by the names of the process screen's lanes. A
# step is drawn in the lane of its mode (``lane_of``); its hours are counted in
# ``hours_lane_of``, which may be another (HRP-1416).
LANE_OF_BUCKET: dict[str, Lane] = {
    "moves": "ai",
    "to_review": "review",
    "stays": "people",
}
BUCKET_OF_LANE = {lane: bucket for bucket, lane in LANE_OF_BUCKET.items()}
# HRP-861: percent of a reviewed step's hours that stays with the person who
# checks the agent's work, when the step names no share of its own. Declared
# once, here: the SPA reads the effective value off the payload.
DEFAULT_REVIEW_HUMAN_SHARE = 50
# One mapping run per tenant per window: the first coverage call schedules
# it, the polls that follow see the lock and report "pending".
MAPPING_LOCK_SECONDS = 600
# HRP-776: a code the model reported below this confidence, and nobody
# confirmed, makes the step's verdict preliminary. Measured on five
# processes: above it 74 of 81 codes were right, below it 72 of 105; to be
# revisited on the ten-process sample (decision 2026-09-10).
TENTATIVE_BELOW = 0.8
# How much of the agent registry one coverage read matches against.
AGENT_PAGE = 1000
# HRP-1295: a bot with a run key and no report for this long has gone quiet.
SILENT_AFTER = timedelta(days=7)
# HRP-1395: the stored fields of a step a coverage row repeats under their
# own names - those of ``service.STEP_FIELDS`` that ``CoverageStep`` declares,
# so a field both schemas name is on the row. Two more keys of a row are
# named as a field of the step and are not it: the label of a gap
# (``gap_label_for``) and the checker's share (``review_share``) are computed.
# Two things to keep when a schema gains a name:
# (a) a key the row computes under the name of a stored field joins those two
#     in the exclusions below - else ``step_fields`` hands the stored value to
#     the public check, which copies whatever its result declares;
# (b) the public check passes ``hours_per_run`` and ``runs_per_year`` itself
#     (``public_check.service._step``) - the day ``CoverageStep`` declares
#     either name, it gets that argument twice.
ROW_STEP_FIELDS = tuple(
    name
    for name in service.STEP_FIELDS
    if name in CoverageStep.model_fields
    and name not in ("gap_label", "review_human_share")
)


# --- The row ----------------------------------------------------------------
#
# HRP-1397: a coverage row, key by key, so that mypy names a mistyped key and
# a missing one. In layers, each what is known by the time the rules that read
# it are asked: a new key goes to the layer of the function that sets it, and
# a rule asks for the layer it reads. ``ai_step`` and ``freed_hours`` take any
# mapping: ``bundle.agent_groups`` reads its rows as plain dicts. The people
# on a row are plain dicts too - an assignee and a candidate differ in keys.


class StepFields(TypedDict):
    """The step's stored fields, ``ROW_STEP_FIELDS`` (``step_fields``)."""

    title: str
    description: str | None
    phase: str | None
    subject_area: str | None
    by_code: bool
    code_name: str | None


class MatchedAgent(TypedDict):
    """The step's AI role and the bot on it (``_match_agent``)."""

    pack_id: uuid.UUID
    pack_code: str
    pack_manual: bool
    agent_id: uuid.UUID | None
    agent_name: str | None
    agent_manual: bool
    agent_category: str | None


class RowAgent(MatchedAgent):
    """The ``agent`` of a row (``_agent_of``)."""

    reporting: bool


class RowRuns(TypedDict):
    """The ``runs`` of a row (``runs_of``)."""

    count_30d: int
    plan_30d: float | None
    by_status_30d: dict[str, int]
    last_at: datetime
    reported_by: list[str]
    silent: bool


class WhoDoes(TypedDict):
    """Who does the step (``_who_does``): its mode, the verdict and the
    parties behind it. ``candidates`` here carry no load yet: ``_row_of``
    adds ``load_assigned`` / ``load_matched`` to the row's copy."""

    required_codes: list[str]
    in_scope: bool
    mode: str | None
    verdict: Verdict
    agent: RowAgent | None
    code_does: bool
    fitting_bot_ids: list[uuid.UUID]
    candidates: list[dict[str, Any]]
    developable: list[dict[str, Any]]
    executors: list[dict[str, Any]]
    accountable: dict[str, Any] | None


class RowBase(StepFields, WhoDoes):
    """The row before the rules that read it."""

    step_id: uuid.UUID
    position: int
    state: str
    codes: list[str]
    mode_manual: bool
    quality: str | None
    human: dict[str, Any] | None
    human_backup: bool
    candidates_count: int
    needs_accountable: bool
    gap_label: str | None
    hours_per_year: float | None
    hours_lane: Lane | None
    skill_status: str
    tentative: bool
    review_human_share: int | None


class RowWorked(RowBase):
    """With what the bots reported and what the step was handed to."""

    runs: RowRuns | None
    needs_instruction: bool
    hire_need: dict[str, Any] | None
    awaits_role: bool


class RowTodo(RowWorked):
    todo: str | None


class CoverageRow(RowTodo):
    """A row as ``compute`` returns it (``_row_of``)."""

    lane: Lane | None
    ai_step: bool
    open_items: list[TodoKey]


class ServedRow(CoverageRow):
    """A row as one reader gets it: ``redact_people`` counts the developable
    people after the cut to the reader's scope, ``compute`` does not.
    HRP-1363: and names the step's skill, for a reader who may open it."""

    developable_count: int
    bot_skill_id: uuid.UUID | None


# --- The rules --------------------------------------------------------------


def count_toward_coverage(primitive: Primitive) -> bool:
    """The one place boundary codes leave the arithmetic (§5.2)."""
    return primitive.kind == "cognitive"


def automation_mode(
    primitives: Sequence[Primitive], *, responsibility: str, output_type: str
) -> str | None:
    """§5.2, checks in order: accountability overrides capability."""
    if not primitives:
        return None
    if any(p.kind == "boundary" for p in primitives):
        return "blocked_physical"
    if any(p.ai_verdict == "no" for p in primitives):
        return "blocked_judgment"
    if responsibility in ("formal", "regulatory") or output_type == "external_change":
        return "review_required"
    if all(p.ai_verdict in STRONG_VERDICTS for p in primitives):
        return "automatable"
    return "draft_then_review"


def effective_mode(step: WorkStep, primitives: Sequence[Primitive]) -> str | None:
    """HRP-863: the company's word outranks the computed mode, the way a
    named executor outranks the match (HRP-809). Every reader of a step's
    mode goes through here - the coverage row, the skill gate and the skill
    task - so the buckets, the open items and the skill button cannot
    disagree. Only on a step in scope: one with no cognitive capability
    stays with people (``lane_of``), and there is nothing for the
    override to move."""
    if step.manual_mode and any(count_toward_coverage(p) for p in primitives):
        return step.manual_mode
    return automation_mode(
        primitives, responsibility=step.responsibility, output_type=step.output_type
    )


def manual_pack(
    pack_id: uuid.UUID | None, packs: Sequence[dict[str, Any]]
) -> dict | None:
    """HRP-863: the pack the company named on the step, out of the packs
    visible to the tenant; None when it named none, or the one it named is
    deactivated - the step then reads as without it. By id (HRP-911): the
    tenant's own pack may share a built-in one's code."""
    return next((p for p in packs if p["id"] == pack_id), None) if pack_id else None


def step_quality(primitives: Sequence[Primitive]) -> str | None:
    """The weakest ``ai_verdict`` among the step's cognitive capabilities
    (§5.3); None for a step out of scope, which has none. Boundary codes
    are left out on purpose - they are why the step is out of scope, and
    their structural "no" would flatten every mixed step to red."""
    cognitive = [p for p in primitives if count_toward_coverage(p)]
    if not cognitive:
        return None
    return min(cognitive, key=lambda p: QUALITY_ORDER.index(p.ai_verdict)).ai_verdict


def lane_of(who: WhoDoes) -> Lane | None:
    """HRP-1396: the lane a step is drawn in (``lane``) - its mode's for a
    step in scope, people's for one out of scope (on site, or only answered
    for: people do it, HRP-1280); None for a step nobody classified. Where
    to draw such a step is the screen's to say."""
    if who["in_scope"]:
        assert who["mode"] is not None  # a step in scope has a capability
        return LANE_OF_BUCKET[BUCKET_OF_MODE[who["mode"]]]
    return "people" if who["verdict"] == "out_of_scope" else None


def hours_lane_of(who: WhoDoes, *, need_role: bool) -> Lane | None:
    """HRP-1416: the lane the step's hours count in (``hours_lane``) - the
    one it is drawn in, but with ``need_role`` the people's for a step AI
    would do or draft while no AI role takes it: people do it today and
    nothing would free them. By the role, not by the verdict ``gap``: such a
    step reads ``human`` once people are matched or assigned. Asked once, for
    the row; everyone else reads the row."""
    if need_role and who["mode"] in CANDIDATE_MODES and who["agent"] is None:
        return "people"
    return lane_of(who)


def bucket_of(row: RowBase) -> str | None:
    """HRP-1280: the hours bucket of a coverage row - its ``hours_lane`` by
    the name of the sums; None for a step nobody classified yet. Hours, money
    and the shares gate all read it, so they cannot disagree."""
    lane = row["hours_lane"]
    return None if lane is None else BUCKET_OF_LANE[lane]


def ai_step(row: Mapping[str, Any]) -> bool:
    """HRP-1396: AI does the step - an AI role takes it and nobody was named
    to do it (the verdict ``agent``), in a mode an agent produces the work
    in. The one rule of it: every reader of a row asks here, and the row
    carries the answer (``ai_step``) for the screen. HRP-1324: a step code
    does is one too - a reader that means a model's step asks ``code_does``
    as well.

    Two keys of the row are read, and ``_who_does`` asks before its row is
    built, with a dict of exactly those two (``code_does``): a third key
    read here has to be passed there. ``ai_step_bot`` is this rule for a step
    as stored, where no row is at hand; ``test_coverage_step_rows.py`` holds
    the two to one answer."""
    return row["verdict"] == "agent" and row["mode"] in CANDIDATE_MODES


def _bot_on(row: RowBase) -> uuid.UUID | None:
    """The bot that stands on the step; None without one."""
    return row["agent"]["agent_id"] if row["agent"] else None


def awaits_role(row: RowBase) -> bool:
    """HRP-863 (decision 2026-09-21): the company put the step in an AI lane
    by hand, nobody is named to do it, and it has named no AI role and no bot
    yet. Until it does, the step makes no claim against its word - the screen
    shows no AI quality on it. A role found by the codes is not the company's
    pick: the step waits still, and a reader that means a step with no role
    at all asks ``agent is None`` as well. A step code does can carry it too
    (``code_does``), with nothing open for it. The one rule of it: the row
    carries the answer (``awaits_role``) for the screen (HRP-1417)."""
    agent = row["agent"]
    return (
        row["mode_manual"]
        and row["mode"] in CANDIDATE_MODES
        and not row["executors"]
        and (agent is None or not (agent["agent_id"] or agent["pack_manual"]))
    )


def open_items(row: RowTodo, *, agent_required: bool = True) -> list[TodoKey]:
    """HRP-1396: the To finish items still open on a step (``open_items``),
    in the order the next action is picked: people to put on it, a checker
    to name, a bot to connect, an instruction to create. The one rule of it:
    the process screen reads the list off the row, ``summary_of`` counts it
    for the list page.

    HRP-863: a step put in an AI lane by hand that no AI role takes yet
    waits for its role, not for people - a bot's item; on a demo, which has
    no bots item (``agent_required=False``, HRP-1201), it stays with the
    people, whose open item it already is (``todo``). HRP-1324: a step code
    does waits on no bot. HRP-1323: whether the instruction is asked for is
    ``needs_instruction``."""
    no_role_yet = row["awaits_role"] and row["agent"] is None
    items: list[TodoKey] = []
    if row["todo"] in ("no_owner", "unassigned") and not (
        no_role_yet and agent_required
    ):
        items.append("people")
    if row["needs_accountable"]:
        items.append("checkers")
    if agent_required and (
        no_role_yet or (ai_step(row) and _bot_on(row) is None and not row["code_does"])
    ):
        items.append("bots")
    if row["needs_instruction"]:
        items.append("instructions")
    return items


def step_fields(step: WorkStep) -> dict[str, Any]:
    """What a coverage row repeats of the step as stored (``ROW_STEP_FIELDS``)."""
    return {name: getattr(step, name) for name in ROW_STEP_FIELDS}


def step_hours(step: WorkStep) -> float | None:
    """Yearly hours, ``hours_per_run x runs_per_year``; None when either
    is unset - the step is then in no bucket."""
    if step.hours_per_run is None or step.runs_per_year is None:
        return None
    return float(step.hours_per_run) * step.runs_per_year


def review_share(step: WorkStep, hours_lane: Lane | None) -> int | None:
    """HRP-861: the percent of the step's hours its checker keeps - the
    step's own, else the default. None where the hours are not to review
    (``hours_lane_of``): a stored share means nothing there."""
    if hours_lane != "review":
        return None
    if step.review_human_share is None:
        return DEFAULT_REVIEW_HUMAN_SHARE
    return step.review_human_share


def freed_hours(row: Mapping[str, Any]) -> float:
    """HRP-861/866: the yearly hours a step takes off people - all of them
    for a step an agent does alone, less what its checker keeps for a step
    that goes to review. A step nobody estimated frees nothing, and neither
    does one whose hours are people's (HRP-1416) or in no lane at all."""
    if row["hours_lane"] not in ("ai", "review"):
        return 0.0
    hours = row["hours_per_year"] or 0.0
    share = row["review_human_share"]
    return hours if share is None else hours * (1 - share / 100)


def step_rate(step: WorkStep, tenant_rate: Decimal | None) -> float | None:
    """HRP-868: the hourly rate a step is priced at - its own, else the
    tenant's; None when neither is set, and the step is then in no money.
    Always in the tenant's currency. Kept apart and small on purpose: the
    next level of the cascade (HRP-869, the executor's salary) goes between
    the two."""
    rate = step.hourly_rate if step.hourly_rate is not None else tenant_rate
    return None if rate is None else float(rate)


def money_of(
    rows: Sequence[CoverageRow], rates: dict[uuid.UUID, float | None]
) -> dict[str, Any] | None:
    """HRP-868: the money of the estimated rows, the same set as the hours.
    A sum over the steps, each at its own rate - total hours times one rate
    stopped being right the moment a step could name its own. A row without
    a rate is in no figure and is counted in ``unpriced``, so a partial total
    can say it is partial; None when no row is priced at all."""
    priced = [(r, rate) for r in rows if (rate := rates[r["step_id"]]) is not None]
    if not priced:
        return None
    money = dict.fromkeys(("moves", "to_review", "to_review_after", "stays"), 0.0)
    for r, rate in priced:
        # The callers pass the estimated rows in a bucket.
        yearly, bucket = r["hours_per_year"], bucket_of(r)
        assert yearly is not None and bucket is not None
        amount = yearly * rate
        money[bucket] += amount
        share = r["review_human_share"]
        if share is not None:
            money["to_review_after"] += amount * share / 100
    # Clamped: at a share of 100 on fractional hours the subtraction lands
    # on -1e-16, and "frees up -0" is not a figure anybody should read.
    freed = max(0.0, money["moves"] + money["to_review"] - money["to_review_after"])
    total = money["moves"] + money["to_review"] + money["stays"]
    return {
        **{key: round(value, 2) for key, value in money.items()},
        "total": round(total, 2),
        "freed": round(freed, 2),
        "unpriced": len(rows) - len(priced),
    }


def gap_label_for(step: WorkStep, container: WorkContainer) -> str:
    """The step's own label; else the §5.1 first suggestion - rare work
    nobody answers for is an outsourcing candidate; else the container's.
    The suggestion runs before the container default on purpose: the
    default is NOT NULL, so the other order would never let it fire."""
    if step.gap_label:
        return step.gap_label
    if (
        step.responsibility == "none"
        and step.runs_per_year is not None
        and step.runs_per_year <= AGENCY_RUNS_PER_YEAR
    ):
        return "agency"
    return container.gap_default_label


# --- Loading ----------------------------------------------------------------


async def _steps(
    db: AsyncSession, container_id: uuid.UUID
) -> list[tuple[WorkStep, list[Primitive]]]:
    steps = (
        (
            await db.execute(
                select(WorkStep)
                .where(WorkStep.container_id == container_id)
                .order_by(WorkStep.position, WorkStep.created_at)
            )
        )
        .scalars()
        .all()
    )
    links: dict[uuid.UUID, list[Primitive]] = {s.id: [] for s in steps}
    if steps:
        rows = await db.execute(
            select(WorkStepPrimitive.step_id, Primitive)
            .join(Primitive, Primitive.id == WorkStepPrimitive.primitive_id)
            .where(WorkStepPrimitive.step_id.in_(list(links)))
            .order_by(Primitive.sort_index, Primitive.code)
        )
        for step_id, primitive in rows.all():
            links[step_id].append(primitive)
    return [(s, links[s.id]) for s in steps]


async def _step_runs(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    step_ids: Collection[uuid.UUID],
    now: datetime,
) -> dict[uuid.UUID, dict[str, Any]]:
    """HRP-1295: per step that was ever reported, the runs of the last 30
    days by status, the bots that sent them (id -> name, a deleted bot
    left out) and the last ``finished_at`` ever. Neither query walks a
    step's history: the sums read the window only, the last report is one
    probe per step down ``(step_id, finished_at)``."""
    if not step_ids:
        return {}
    last_report = (
        select(WorkStepRun.finished_at)
        .where(WorkStepRun.step_id == WorkStep.id)
        .order_by(WorkStepRun.finished_at.desc())
        .limit(1)
        .scalar_subquery()
    )
    last_at = {
        step_id: last
        for step_id, last in (
            await db.execute(
                select(WorkStep.id, last_report).where(
                    WorkStep.tenant_id == tenant_id, WorkStep.id.in_(step_ids)
                )
            )
        ).tuples()
        if last is not None
    }
    found: dict[uuid.UUID, dict[str, Any]] = {
        step_id: {
            "by_status": dict.fromkeys(RUN_STATUSES, 0),
            "last_at": last,
            "bots": {},
        }
        for step_id, last in last_at.items()
    }
    if not found:
        return found
    rows = await db.execute(
        select(
            WorkStepRun.step_id,
            WorkStepRun.status,
            WorkStepRun.agent_id,
            AIAgent.name,
            func.sum(WorkStepRun.count),
        )
        .outerjoin(AIAgent, AIAgent.id == WorkStepRun.agent_id)
        .where(
            WorkStepRun.tenant_id == tenant_id,
            WorkStepRun.step_id.in_(list(found)),
            WorkStepRun.finished_at >= now - RUNS_WINDOW,
        )
        .group_by(
            WorkStepRun.step_id, WorkStepRun.status, WorkStepRun.agent_id, AIAgent.name
        )
    )
    for step_id, status, agent_id, name, count in rows.tuples().all():
        assert step_id is not None  # the IN above
        runs = found[step_id]
        runs["by_status"][status] += count
        if agent_id is not None:
            runs["bots"][agent_id] = name
    return found


def reports_nobody(row: RowBase) -> bool:
    """HRP-1324: code does the step and no bot stands on it - nothing on it
    reports its runs, so it shows none and is no step that could."""
    return row["code_does"] and _bot_on(row) is None


def runs_of(
    step: WorkStep,
    row: RowBase,
    reported: Mapping[str, Any] | None,
    now: datetime,
) -> RowRuns | None:
    """HRP-1295: the ``runs`` of a coverage row; None for a step never
    reported. The plan is the step's own, ``runs_per_year`` for 30 days.
    ``silent`` only on a step AI works on (``ai_step_bot``'s rule): a step
    moved to people is not its bot's to run. HRP-1324: None on a step code
    does with no bot - the runs of a bot gone from it are no one's there."""
    if reported is None or reports_nobody(row):
        return None
    by_status = reported["by_status"]
    bots = reported["bots"]
    agent = row["agent"]
    return {
        "count_30d": sum(by_status.values()),
        "plan_30d": (
            step.runs_per_year * RUNS_WINDOW.days / 365 if step.runs_per_year else None
        ),
        "by_status_30d": by_status,
        "last_at": reported["last_at"],
        "reported_by": [] if set(bots) <= {_bot_on(row)} else sorted(bots.values()),
        "silent": ai_step(row)
        and agent is not None
        and agent["reporting"]
        and now - reported["last_at"] > SILENT_AFTER,
    }


def needs_instruction(row: RowBase, reported: Mapping[str, Any] | None) -> bool:
    """HRP-1323: the step still asks for its bot instruction - an AI step
    (``ai_step_bot``'s rule) without a ready file, unless the bot that
    stands on it reported a run of it in the last 30 days: that bot works
    already, and the file is not what it waits for. With a bot and no
    report the file is asked for - without it the bot will not start
    reporting; a report from a bot that does not stand on the step changes
    nothing. The one rule of ``todo``, the list's count
    (``summary_of``) and the screen's To finish, which reads this field.
    HRP-1324: a step code does asks for no instruction - it is a bot's."""
    if not ai_step(row) or row["skill_status"] == "ready" or row["code_does"]:
        return False
    bot = _bot_on(row)
    return bot is None or reported is None or bot not in reported["bots"]


def fact_of(
    rows: Sequence[CoverageRow], steps: Sequence[WorkStep]
) -> dict[str, Any] | None:
    """HRP-1295: ``hours.fact_30d`` - of the steps a bot or code works on
    (an AI role takes the step and its mode lets it produce the work;
    HRP-1324: a step code does too, unlike ``bundle.agent_groups``, but not
    one with no bot to report, ``reports_nobody``), the hours their reports
    of 30 days took off people against the plan of the same steps. A step's
    share is the lane's: all of it where AI does it, less the checker's part
    where AI drafts. ``escalated`` left the hours with people and ``failed``
    did nothing, so neither frees any. A step without ``hours_per_run``
    reports but frees nothing. None while none of these steps reported in
    30 days."""
    ai = [
        (r, s)
        for r, s in zip(rows, steps, strict=True)
        if ai_step(r)
        # HRP-1324: a step nobody on it can report for is not counted.
        and not reports_nobody(r)
    ]
    reporting = [
        (r, s, runs) for r, s in ai if (runs := r["runs"]) and runs["count_30d"]
    ]
    if not reporting:
        return None
    freed = plan_freed = 0.0
    for r, s, runs in reporting:
        if s.hours_per_run is None:
            continue
        share = r["review_human_share"]
        hours = float(s.hours_per_run) * (1 if share is None else 1 - share / 100)
        by_status = runs["by_status_30d"]
        freed += (by_status["done"] + by_status["handed_over"]) * hours
        plan_freed += (runs["plan_30d"] or 0.0) * hours
    return {
        "freed": freed,
        "plan_freed": plan_freed,
        "steps_reporting": len(reporting),
        "ai_steps": len(ai),
    }


async def _agent_layer(
    db: AsyncSession, tenant_id: uuid.UUID
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    packs = [
        {
            "id": p["id"],
            "code": p["code"],
            "title": p["title_en"],
            "own": p["tenant_id"] is not None,
            "codes": set(p["primitive_codes"]),
        }
        for p in await agents_service.list_packs(db, tenant_id)
    ]
    # ponytail: one page at 1000; a registry that large is not an MVP tenant.
    agents, total = await agents_service.list_agents(
        db, tenant_id, is_active=True, limit=AGENT_PAGE
    )
    if total > AGENT_PAGE:
        # Silently matching against a truncated registry would show a step
        # as a gap while the agent that covers it sits on page two.
        logger.warning(
            "coverage: tenant %s has %s active agents, matching against the first %s",
            tenant_id,
            total,
            AGENT_PAGE,
        )
    return packs, [
        {
            "id": a["id"],
            "name": a["name"],
            "pack_id": a["pack_id"],
            "pack_code": a["pack_code"],
            "category": a["category"],
            "codes": set(a["effective_primitive_codes"]),
            "reporting": a["run_key"] is not None,
        }
        for a in agents
    ]


async def _competence_codes(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    competence_ids: Collection[uuid.UUID],
    wanted_codes: Collection[str],
) -> tuple[dict[uuid.UUID, list[str]], dict[uuid.UUID, str]]:
    """Which of ``wanted_codes`` each competence maps to, in the catalog's
    order (HRP-1416: the ``codes`` of a ground follow it), and its title;
    only the competences that map to one."""
    codes_of: dict[uuid.UUID, list[str]] = {}
    title_of: dict[uuid.UUID, str] = {}
    if competence_ids and wanted_codes:
        rows = await db.execute(
            select(CompetencePrimitive.competence_id, Primitive.code, Competence.title)
            .join(Primitive, Primitive.id == CompetencePrimitive.primitive_id)
            .join(Competence, Competence.id == CompetencePrimitive.competence_id)
            .where(
                CompetencePrimitive.visible_to(tenant_id),
                CompetencePrimitive.competence_id.in_(list(competence_ids)),
                Primitive.code.in_(list(wanted_codes)),
                Competence.is_active.is_(True),
                Competence.applicable_to != "agent",
            )
            .order_by(Primitive.sort_index, Primitive.code)
        )
        for competence_id, code, title in rows.all():
            codes_of.setdefault(competence_id, []).append(code)
            title_of[competence_id] = title
    return codes_of, title_of


async def _latest_results(
    db: AsyncSession, tenant_id: uuid.UUID, employee_ids: Sequence[uuid.UUID]
) -> tuple[dict[uuid.UUID, dict[uuid.UUID, Any]], set[uuid.UUID]]:
    """HRP-1419: ``{employee: {competence: row}}`` - the result that speaks for
    the person, by the rule of ``employee/issues.py``, with the bar stored on
    its assessment. And every competence the people were assessed on: one with
    no percent yet is no verdict, but it is still worth mapping."""
    rows = (
        await db.execute(
            select(
                Assessment.employee_id,
                AssessmentResult.competence_id,
                AssessmentResult.percent,
                Assessment.passing_score,
                Assessment.id.label("assessment_id"),
            )
            .join(AssessmentResult, AssessmentResult.assessment_id == Assessment.id)
            .join(AssessmentStatus, AssessmentStatus.id == Assessment.status_id)
            .where(
                Assessment.tenant_id == tenant_id,
                AssessmentStatus.code == "done",
                Assessment.employee_id.in_(employee_ids),
            )
            .order_by(*NEWEST_FIRST)
        )
    ).all()
    latest: dict[uuid.UUID, dict[uuid.UUID, Any]] = {}
    for (employee_id, competence_id), row in latest_scored(rows).items():
        latest.setdefault(employee_id, {})[competence_id] = row
    return latest, {row.competence_id for row in rows}


async def _human_layer(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    wanted_codes: set[str],
    *,
    also: Sequence[uuid.UUID] = (),
    areas: Mapping[uuid.UUID, str | None] | None = None,
) -> tuple[list[dict[str, Any]], set[uuid.UUID]]:
    """Every active employee with ``{code: 'assessed' | 'expected'}``;
    people with nothing to their name are dropped. HRP-1281: each carries
    ``subject_area``, their division's effective one; a completed
    assessment at or below its passing score stays as a ``below`` ground with
    its percent - it grants no code, but marks someone who could be
    developed. The second element is the competences the tenant actually
    references - what it was assessed on and what its grade matrices expect -
    which is also the only part of the origin library worth mapping for it.

    ``also`` (HRP-959) names employees to resolve whatever their status - the
    steps' assignees, whose ``missing_codes`` must not change when they go on
    leave. Each person carries ``active``; the match only offers active ones.

    Only the codes this container's steps ask for are resolved: a match
    needs every required code, so a person holding none of them can never
    be one, and an assignee's ``missing_codes`` is read off the same list.
    That keeps the mapping-link scan and the matching loop proportional to
    the container rather than to the tenant's whole registry."""
    # The position title travels with the match (T14, decision 2026-09-10):
    # the layer matches by capability, not by role, and the screen says so.
    people = (
        await db.execute(
            select(
                Employee.id,
                Employee.position_id,
                Employee.division_id,
                Employee.status,
                User.first_name,
                User.last_name,
                Position.title,
            )
            .join(User, User.id == Employee.user_id)
            .outerjoin(Position, Position.id == Employee.position_id)
            .where(
                Employee.tenant_id == tenant_id,
                or_(Employee.status == "active", Employee.id.in_(list(also)))
                if also
                else Employee.status == "active",
            )
            .order_by(User.last_name, User.first_name, Employee.id)
        )
    ).all()
    if not people:
        return [], set()

    # Layer B: position → grade specialization → required competences.
    spec_of_position: dict[uuid.UUID, uuid.UUID] = {}
    position_ids = {p.position_id for p in people if p.position_id}
    if position_ids:
        rows = await db.execute(
            select(Position.id, GradeSpecialization.id)
            .join(
                GradeSpecialization,
                and_(
                    GradeSpecialization.tenant_id == tenant_id,
                    GradeSpecialization.grade_id == Position.grade_id,
                    GradeSpecialization.specialization_id == Position.specialization_id,
                ),
            )
            .where(Position.id.in_(list(position_ids)))
        )
        spec_of_position = dict(rows.tuples().all())
    expected_of_spec: dict[uuid.UUID, set[uuid.UUID]] = {}
    if spec_of_position:
        rows = await db.execute(
            select(
                GradeCompetenceLink.grade_specialization_id,
                GradeCompetenceLink.competence_id,
            ).where(
                GradeCompetenceLink.grade_specialization_id.in_(
                    list(spec_of_position.values())
                )
            )
        )
        for gs_id, competence_id in rows.all():
            expected_of_spec.setdefault(gs_id, set()).add(competence_id)

    # Layer A: the latest scored result per (person, competence).
    latest, assessed_ids = await _latest_results(db, tenant_id, [p.id for p in people])

    competence_ids = assessed_ids | {
        cid for ids in expected_of_spec.values() for cid in ids
    }
    codes_of_competence, title_of_competence = await _competence_codes(
        db, tenant_id, competence_ids, wanted_codes
    )

    # ``areas``: the caller's read of ``_division_areas``, not done twice.
    area_of_division = (
        areas if areas is not None else await _division_areas(db, tenant_id)
    )
    out = []
    for person in people:
        gs_id = spec_of_position.get(person.position_id)
        # Per competence first, codes after: one code can come from several
        # competences, so a failure withdraws only what its own competence
        # granted. A completed assessment outranks the grade both ways -
        # passing proves the competence, failing withdraws the expectation.
        # An unscored one (percent NULL) is no evidence: the scored one before
        # it stands.
        by_competence: dict[uuid.UUID, str] = dict.fromkeys(
            expected_of_spec.get(gs_id, ()) if gs_id else (), "expected"
        )
        scored = latest.get(person.id, {})
        for competence_id, result in scored.items():
            by_competence[competence_id] = (
                "below" if is_scored_gap(result) else "assessed"
            )
        codes: dict[str, str] = {}
        # HRP-871: what the cascade stood on, kept instead of collapsed - the
        # competences that granted a code, each with the score it was read
        # off. HRP-1281: one that did not pass grants nothing and
        # explains no match; it stays, with its score, for who could grow.
        grounds: list[dict[str, Any]] = []
        for competence_id, state in by_competence.items():
            granted = codes_of_competence.get(competence_id, ())
            if state != "below":
                for code in granted:
                    if state == "assessed" or code not in codes:
                        codes[code] = state
            if granted:
                # None - only expected: a scored one is never left at that.
                result = scored.get(competence_id)
                grounds.append(
                    {
                        "competence_id": competence_id,
                        "title": title_of_competence[competence_id],
                        "state": state,
                        "percent": result.percent if result else None,
                        "passing_score": (
                            passing_bar(result.passing_score) if result else None
                        ),
                        "assessment_id": result.assessment_id if result else None,
                        "codes": list(granted),
                    }
                )
        if codes or grounds:
            out.append(
                {
                    "id": person.id,
                    "name": f"{person.first_name} {person.last_name}".strip(),
                    "position": person.title,
                    "active": person.status == "active",
                    "subject_area": area_of_division.get(person.division_id),
                    "codes": codes,
                    "grounds": grounds,
                }
            )
    return out, competence_ids


async def _division_areas(
    db: AsyncSession, tenant_id: uuid.UUID
) -> dict[uuid.UUID, str | None]:
    """HRP-1281: each division's effective subject area - its own, else
    its nearest parent's."""
    rows = await db.execute(
        select(Division.id, Division.parent_id, Division.subject_area).where(
            Division.tenant_id == tenant_id
        )
    )
    return effective_areas(rows.tuples().all())


def _assignee_ids(
    steps: Sequence[WorkStep], executors: Mapping[uuid.UUID, Sequence[uuid.UUID]]
) -> list[uuid.UUID]:
    ids = {e for people in executors.values() for e in people} | {
        s.accountable_employee_id for s in steps
    }
    return [i for i in ids if i is not None]


async def _assignees(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    steps: Sequence[WorkStep],
    executors: Mapping[uuid.UUID, Sequence[uuid.UUID]],
) -> dict[uuid.UUID | None, dict[str, Any]]:
    """The employees the steps name as executor or accountable (HRP-809).
    Read on their own rather than out of ``_human_layer``, which drops a
    person with no capability - and an assignee without the skills is
    exactly the case the assignment exists for. Whatever their status
    (HRP-959): the company's word stands until the company changes it, and
    the row says the person is on leave or gone. A deleted one is nulled by
    the FK."""
    ids = _assignee_ids(steps, executors)
    if not ids:
        return {}
    rows = await db.execute(
        select(
            Employee.id,
            User.first_name,
            User.last_name,
            # A free-text title has no Position row; the picker shows it too.
            func.coalesce(Position.title, Employee.position_title),
            Employee.status,
        )
        .join(User, User.id == Employee.user_id)
        .outerjoin(Position, Position.id == Employee.position_id)
        .where(Employee.id.in_(ids), Employee.tenant_id == tenant_id)
    )
    return {
        employee_id: {
            "employee_id": employee_id,
            "name": f"{first_name} {last_name}".strip(),
            "position": title,
            "status": status,
        }
        for employee_id, first_name, last_name, title, status in rows.tuples().all()
    }


# --- Mapping trigger (§3.3) -------------------------------------------------


async def _unmapped_competences(
    db: AsyncSession, tenant_id: uuid.UUID, referenced: set[uuid.UUID]
) -> list[uuid.UUID]:
    """Active competences with no mapping row, or one made of a text that
    has since changed. ``ai_suggested`` from an older prompt is not enough:
    coverage must not re-run the model on every prompt bump.

    The tenant's own tree, plus the origin competences (``tenant_id IS NULL``)
    it actually references - grade matrices may name those and nothing clones
    them, so without them a tenant on the shared library reads ``gap``
    everywhere. Only the referenced ones: the rest of the origin library is
    not this tenant's to pay a model run for."""
    own = Competence.tenant_id == tenant_id
    scope = (
        or_(own, and_(Competence.tenant_id.is_(None), Competence.id.in_(referenced)))
        if referenced
        else own
    )
    rows = await db.execute(
        select(Competence, CompetenceMappingState)
        .outerjoin(
            CompetenceMappingState,
            CompetenceMappingState.competence_id == Competence.id,
        )
        # HRP-632: nor is a personal draft mapped before it is published.
        .where(
            scope,
            Competence.is_active.is_(True),
            Competence.draft_owner_id.is_(None),
        )
        .order_by(Competence.title, Competence.id)
    )
    return [
        competence.id
        for competence, state in rows.all()
        if state is None or is_stale(state, competence)
    ]


async def _mapping_pending(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    referenced: set[uuid.UUID],
    user_id: uuid.UUID | None,
    *,
    schedule: bool,
) -> tuple[list[uuid.UUID], bool]:
    """The competences to map, and whether a run over them is in flight.
    Only a caller allowed to start a mapping run (``schedule``) pays for
    finding out there is one to start: a plain reader (HRP-810) could never
    act on the answer, and the scan walks the tenant's whole competence tree."""
    if not schedule:
        return [], False
    unmapped = await _unmapped_competences(db, tenant_id, referenced)
    return unmapped, bool(unmapped) and await _schedule_mapping(
        tenant_id, unmapped, user_id
    )


async def _schedule_mapping(
    tenant_id: uuid.UUID,
    competence_ids: list[uuid.UUID],
    user_id: uuid.UUID | None,
) -> bool:
    """Enqueue one mapping run per tenant per window. True when a run is
    now in flight (this call's or an earlier one's); False when it could
    not be arranged - coverage is still answered from what is mapped.
    ``user_id`` routes the task's WS events to the person who asked."""
    key = lock_key(tenant_id)
    try:
        from app.core.redis import redis_client

        async with redis_client() as client:
            claimed = await client.set(key, "1", nx=True, ex=MAPPING_LOCK_SECONDS)
            if not claimed:
                # A run is in flight; the task deletes the key when it ends.
                return True
            try:
                from app.core.task_enqueue import enqueue_task
                from app.modules.primitives.tasks import map_competences_task

                enqueue_task(
                    map_competences_task,
                    str(tenant_id),
                    [str(c) for c in competence_ids],
                    # Coverage names the shared competences its grade
                    # matrices reference; nothing else may map origin rows.
                    include_origin=True,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    module="primitives",
                    action="map_competences",
                )
            except Exception:
                # Free the slot: the next call should retry, not wait it out.
                await client.delete(key)
                raise
        return True
    except Exception:  # noqa: BLE001 - never fail coverage over the trigger
        logger.exception("coverage: could not schedule mapping for %s", tenant_id)
        return False


# --- Matching ---------------------------------------------------------------


def step_role(
    codes: set[str], packs, manual_pack_id: uuid.UUID | None = None
) -> tuple[dict[str, Any] | None, bool]:
    """The step's AI role - a pack, or None when no role takes the step -
    and whether the company named it. The one rule of the role, for the
    coverage row, for the bot a PATCH puts on the step
    (``service._role_after``) and for the pack its instruction is written
    for (``service.start_step_skill``): the pack the company named
    (HRP-863 - the codes are not asked), else the first pack, in the
    catalog's order, that holds every code of the step.

    HRP-1325: never the bot's word. A bot on the step does not move its
    role, so taking the bot off leaves the role as it was, and what a bot
    of the role can or cannot do itself changes nothing."""
    named = manual_pack(manual_pack_id, packs)
    if named is not None:
        return named, True
    return next((p for p in packs if codes <= p["codes"]), None), False


def _match_agent(
    codes: set[str],
    packs,
    agents,
    manual_pack_id: uuid.UUID | None = None,
    manual_agent_id: uuid.UUID | None = None,
) -> MatchedAgent | None:
    """The step's AI role (``step_role``) and bot; None when no role takes
    the step.

    HRP-1325: the bot is the one the company put on the step
    (``manual_agent_id``, HRP-1291) and nobody else - a bot that merely
    fits is offered (``_fitting``), never placed: the first by name used to
    be, and a code most roles share handed the step to a stranger's bot.
    It stands while it is active (``agents`` holds the active ones) and of
    the step's role - by its role, not by its own capabilities: a bot of
    the role that lost a code of the step still stands. A bot of another
    role is put on a step together with its role (``manual_pack_id``)."""
    pack, named = step_role(codes, packs, manual_pack_id)
    if pack is None:
        return None
    bot = next(
        (
            a
            for a in agents
            if a["id"] == manual_agent_id and a["pack_id"] == pack["id"]
        ),
        None,
    )
    return {
        "pack_id": pack["id"],
        "pack_code": pack["code"],
        "pack_manual": named,
        "agent_id": bot["id"] if bot else None,
        "agent_name": bot["name"] if bot else None,
        "agent_manual": bot is not None,
        # HRP-1324: what the bot is - code is not called AI on the screen.
        "agent_category": bot["category"] if bot else None,
    }


def _fitting(
    codes: set[str], packs, agents, manual_pack_id: uuid.UUID | None = None
) -> list[uuid.UUID]:
    """HRP-1325: the company's bots that could be put on the step, as ids of
    ``bots`` in the registry's order by name. HRP-1408: a step with an AI
    role, named or found by its codes, is offered the bots of that role and
    no other - the ones the step's bot menu lists, whatever a bot can do
    itself. A step no role takes has no role to go by: it is offered every
    bot whose capabilities hold its codes - put on the step, the bot brings
    its role. A bot with no AI role, or of one switched off, is left out - it
    cannot stand on a step, and the PATCH refuses it
    (``service._ensure_step_bot``, ``manual_pack``)."""
    pack, _ = step_role(codes, packs, manual_pack_id)
    live = {p["id"] for p in packs}
    return [
        a["id"]
        for a in agents
        if a["pack_id"] in live
        and (a["pack_id"] == pack["id"] if pack is not None else codes <= a["codes"])
    ]


def _agent_of(
    step: WorkStep, primitives: Sequence[Primitive], packs, agents
) -> RowAgent | None:
    """The ``agent`` of a step with a cognitive code (``_match_agent``).
    The named pack and the step's bot only count in a mode where an agent
    produces the work: on a blocked step they would take the row out of
    the open items while its hours stay with people - covered by nobody.
    HRP-1295: ``reporting`` - the bot of the row has an active run report
    key."""
    candidate = effective_mode(step, primitives) in CANDIDATE_MODES
    row = _match_agent(
        {p.code for p in primitives},
        packs,
        agents,
        step.manual_pack_id if candidate else None,
        step.manual_agent_id if candidate else None,
    )
    if row is None:
        return None
    return {
        **row,
        "reporting": any(a["id"] == row["agent_id"] and a["reporting"] for a in agents),
    }


async def step_agent(
    db: AsyncSession, tenant_id: uuid.UUID, step: WorkStep
) -> RowAgent | None:
    """The ``agent`` of one step, as ``compute`` reads it; None for a step
    with no cognitive code or no AI role."""
    primitives = await _step_primitives(db, step.id)
    if not any(count_toward_coverage(p) for p in primitives):
        return None
    packs, agents = await _agent_layer(db, tenant_id)
    return _agent_of(step, primitives, packs, agents)


async def _step_primitives(db: AsyncSession, step_id: uuid.UUID) -> list[Primitive]:
    return list(
        (
            await db.execute(
                select(Primitive)
                .join(WorkStepPrimitive, WorkStepPrimitive.primitive_id == Primitive.id)
                .where(WorkStepPrimitive.step_id == step_id)
            )
        )
        .scalars()
        .all()
    )


async def ai_step_bot(
    db: AsyncSession, tenant_id: uuid.UUID, step: WorkStep
) -> RowAgent | None:
    """HRP-1295: the ``agent`` of a step AI works on - verdict ``agent`` (an
    AI role takes it and nobody was named to do it) in a mode an agent
    produces work in; None for any other step, one moved to people
    included. HRP-1324: a step code does is one - its code bot reports its
    runs like any bot - though ``bundle.agent_groups`` leaves it out.

    HRP-1396: the rule of ``ai_step``, read off the step as stored and not
    off a row - spelled a second time, and held to the first by
    ``test_coverage_step_rows.py``: not None exactly where the row's
    ``ai_step`` is true."""
    primitives = await _step_primitives(db, step.id)
    # As ``step_agent``: no capability coverage counts, no AI step - not
    # left to ``effective_mode`` ignoring the stored overrides of such a step.
    if not any(count_toward_coverage(p) for p in primitives):
        return None
    if effective_mode(step, primitives) not in CANDIDATE_MODES:
        return None
    if (await service.step_executor_ids(db, [step.id]))[step.id]:
        return None
    packs, agents = await _agent_layer(db, tenant_id)
    return _agent_of(step, primitives, packs, agents)


def _fit_candidates(
    steps: Sequence[tuple[WorkStep, Sequence[Primitive]]],
    people,
    open_steps: Collection[uuid.UUID] = (),
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """HRP-1278: per step, the assessed competences that grant someone one
    of its cognitive codes - the pairs the match counts. ``compute`` adds,
    for a reader who may start the run, the ones a hire need or a SKILL.md
    of the step would draw from (``fit_service.pool``). A competence the
    grade only expects confirms no code: a verdict on it changes no match,
    and the picker's "expected" mark and the details read it as before.
    HRP-1281: a score that did not pass is asked about too - the match
    details show it with a development plan - only where it can show: on
    ``open_steps`` (nobody assigned; an assigned step's pairs would be paid
    again on every rewrite), for people at work. Not for people of another
    area either: they are neither matched nor developable. Their assessed
    ones still count - an executor assigned by hand and the picker's
    percent read them."""
    out: dict[uuid.UUID, set[uuid.UUID]] = {}
    for step, primitives in steps:
        cognitive = {p.code for p in primitives if count_toward_coverage(p)}
        found = {
            g["competence_id"]
            for person in people
            for g in person["grounds"]
            if (
                g["state"] == "assessed"
                or (
                    g["state"] == "below"
                    and step.id in open_steps
                    and person["active"]
                    and not _off_area(person, step.subject_area)
                )
            )
            and cognitive.intersection(g["codes"])
        }
        if found:
            out[step.id] = found
    return out


def _counts(ground: Mapping[str, Any], unfit: set[uuid.UUID]) -> bool:
    """HRP-1278: whether a ground stands for this step. Only an assessment
    off the step's subject falls: an expectation confirms nothing either
    way, and every reader sees it the same, whichever pairs were read.
    HRP-1281: a score that did not pass falls off the subject too."""
    return (
        ground["state"] not in ("assessed", "below")
        or ground["competence_id"] not in unfit
    )


def _held(person: Mapping[str, Any], unfit: set[uuid.UUID]) -> dict[str, str]:
    """HRP-1278: the person's codes for one step - what ``_human_layer``
    resolved, less what only a competence off the step's subject confirmed.
    The grounds carry every code the person holds, by the same cascade."""
    if not unfit:
        return person["codes"]
    codes: dict[str, str] = {}
    for g in person["grounds"]:
        if g["state"] == "below" or not _counts(g, unfit):
            continue
        for code in g["codes"]:
            if g["state"] == "assessed" or code not in codes:
                codes[code] = g["state"]
    return codes


def _off_area(person: Mapping[str, Any], area: str | None) -> bool:
    """HRP-1281: the step and the person's division both name a subject
    area, and not the same one. Either side without one excludes nobody -
    the day areas ship, before anyone sets them, the match stays as it was."""
    return bool(area) and person["subject_area"] not in (None, area)


# A candidate's grounds: confirmed, then scored but not passed, then
# only expected by the grade.
_GROUND_ORDER = {"assessed": 0, "below": 1, "expected": 2}


def _grounds_for(
    person: Mapping[str, Any], codes: set[str], unfit: set[uuid.UUID]
) -> list[dict[str, Any]]:
    """HRP-871: the competences behind this step's codes; a set is
    unordered, so the order is made here."""
    return sorted(
        (
            {**g, "codes": [c for c in g["codes"] if c in codes]}
            for g in person["grounds"]
            if codes.intersection(g["codes"]) and _counts(g, unfit)
        ),
        key=lambda g: (
            _GROUND_ORDER[g["state"]],
            g["title"],
            str(g["competence_id"]),
        ),
    )


def _match_human(
    codes: set[str],
    people,
    unfit: set[uuid.UUID] | None = None,
    area: str | None = None,
) -> list[dict[str, Any]]:
    """HRP-913: everyone who can take the step - every one of its codes
    confirmed by a completed assessment - in the order of ``people``, by
    name, which is the executor picker's order among full matches. A code
    only expected by the grade of the position matches nobody (decision
    27.11): such a step is a gap, as if no one held it. Each candidate
    carries ``score``, the mean of the assessed percents behind the step's
    codes; ``_row_of`` adds the load, ``redact_people`` cuts the list to
    ``CANDIDATES_SHOWN``. HRP-1278: an assessed competence in ``unfit`` is
    off the step's subject - it confirms nothing here and is no ground.
    HRP-1281: nobody of another subject area than the step's; people of its
    own come first, by name among themselves."""
    unfit = unfit or set()
    out = []
    own_first = sorted(people, key=lambda p: bool(area) and p["subject_area"] != area)
    for person in own_first:
        if _off_area(person, area):
            continue
        held = _held(person, unfit)
        if any(held.get(c) != "assessed" for c in codes):
            continue
        grounds = _grounds_for(person, codes, unfit)
        scores = [g["percent"] for g in grounds if g["state"] == "assessed"]
        out.append(
            {
                "employee_id": person["id"],
                "name": person["name"],
                "position": person["position"],
                "label": "assessed",
                "missing_codes": [],
                "grounds": grounds,
                "score": round(sum(scores) / len(scores)),
            }
        )
    return out


def _developable(
    codes: Sequence[str],
    people,
    unfit: set[uuid.UUID],
    area: str | None,
) -> list[dict[str, Any]]:
    """HRP-1281: people of the step's subject area who are not a match but
    were assessed on a competence behind one of its codes - at or
    below the passing score, or on only some of the codes. They close
    nothing: the step stays a gap and the hire need opens as before. Only
    with an area: a weak score from any department is the wrong person all
    over again.
    Highest ``score`` first - the mean percent of those assessments."""
    if not area:
        return []
    wanted = set(codes)
    out = []
    for person in people:
        if person["subject_area"] != area:
            continue
        held = _held(person, unfit)
        if all(held.get(c) == "assessed" for c in wanted):
            continue
        grounds = _grounds_for(person, wanted, unfit)
        scores = [g["percent"] for g in grounds if g["state"] in ("assessed", "below")]
        if not scores:
            continue
        out.append(
            {
                "employee_id": person["id"],
                "name": person["name"],
                "position": person["position"],
                "label": "developable",
                "missing_codes": [c for c in codes if held.get(c) != "assessed"],
                "grounds": grounds,
                "score": round(sum(scores) / len(scores)),
            }
        )
    out.sort(key=lambda d: -d["score"])
    return out


def _sole(candidates: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The person a row names: the only candidate. Several are a choice
    the company makes, not one the match makes for it by the alphabet."""
    return candidates[0] if len(candidates) == 1 else None


async def step_people(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    step_id: uuid.UUID,
    *,
    visible: set[uuid.UUID] | None,
) -> list[dict[str, Any]]:
    """HRP-1197: everyone who can take the step - the active employees of
    ``service.list_people`` - each with ``match_percent``, the share of the
    step's cognitive capabilities their completed assessments confirm: the
    rule of the match itself (HRP-913), so the row and this list say the
    same. ``expected`` marks a person whose position's grade matrix expects
    a capability no assessment confirmed - shown, never counted. Most
    matching first, the expected ones first among equals, then by name.
    Both come from assessments and grades, so they stay None / False for a
    person outside the reader's HR scope
    (``visible``, as in ``redact_people``); the percent is None on a step
    with no capability to measure as well. HRP-1281: people whose division
    works in the step's subject area come first of all - the picker lists
    everyone, the company may pick anyone."""
    step = await db.get(WorkStep, step_id)
    if step is None or step.tenant_id != tenant_id:
        raise AppError("work_step_not_found", 404)
    rows = await db.execute(
        select(Primitive)
        .join(WorkStepPrimitive, WorkStepPrimitive.primitive_id == Primitive.id)
        .where(WorkStepPrimitive.step_id == step_id)
    )
    primitives = list(rows.scalars())
    cognitive = {p.code for p in primitives if count_toward_coverage(p)}
    areas = await _division_areas(db, tenant_id) if step.subject_area else None
    held: dict[uuid.UUID, dict[str, str]] = {}
    if cognitive:
        layer, _ = await _human_layer(db, tenant_id, cognitive, areas=areas)
        # HRP-1278: the percent counts what the match counts.
        verdicts = await fit_service.read_verdicts(
            db,
            tenant_id,
            await get_container(db, tenant_id, step.container_id),
            [step],
            _fit_candidates([(step, primitives)], layer),
        )
        unfit = verdicts.unfit.get(step.id, set())
        held = {p["id"]: _held(p, unfit) for p in layer}

    def seen(employee_id: uuid.UUID) -> bool:
        return visible is None or employee_id in visible

    in_area: set[uuid.UUID] = set()
    if areas is not None:
        placed = await db.execute(
            select(Employee.id, Employee.division_id).where(
                Employee.tenant_id == tenant_id, Employee.division_id.is_not(None)
            )
        )
        in_area = {
            e
            for e, d in placed.tuples().all()
            if d is not None and areas.get(d) == step.subject_area
        }

    out = []
    for p in await service.list_people(db, tenant_id):
        if not p["assignable"]:
            continue
        states = [held.get(p["employee_id"], {}).get(c) for c in cognitive]
        out.append(
            {
                **{k: p[k] for k in ("employee_id", "name", "email", "position_title")},
                "match_percent": (
                    round(100 * states.count("assessed") / len(cognitive))
                    if cognitive and seen(p["employee_id"])
                    else None
                ),
                "expected": "expected" in states and seen(p["employee_id"]),
            }
        )
    # Stable: ``list_people`` is already in name order. HRP-913 (review):
    # among equal percents the people a position expects it of come first,
    # so with few assessments they are not lost among the zeros.
    out.sort(
        key=lambda p: (
            p["employee_id"] not in in_area,
            p["match_percent"] is None,
            -(p["match_percent"] or 0),
            not p["expected"],
        )
    )
    return out


async def _assigned_steps(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_ids: set[uuid.UUID],
    readable: ColumnElement[bool] | None,
) -> dict[uuid.UUID, int]:
    """HRP-913: employee -> steps the company named them to do, in every
    process or project of the tenant that is not archived and that the
    reader may open (``readable``, ``work.access.visible``; None counts
    them all - for a caller that shows nobody the load)."""
    if not employee_ids:
        return {}
    # Aliases: ``readable`` holds EXISTS subqueries over the steps and their
    # executors, and they must correlate to the container alone, as they do
    # in the process list - not to this query's own step rows.
    executor = aliased(WorkStepExecutor)
    step = aliased(WorkStep)
    rows = await db.execute(
        select(executor.employee_id, func.count(executor.step_id))
        .join(step, step.id == executor.step_id)
        .join(WorkContainer, WorkContainer.id == step.container_id)
        .where(
            executor.tenant_id == tenant_id,
            executor.employee_id.in_(list(employee_ids)),
            WorkContainer.status != "archived",
            readable if readable is not None else true(),
        )
        .group_by(executor.employee_id)
    )
    return dict(rows.tuples().all())


@dataclass(frozen=True)
class MatchData:
    """What ``_who_does`` reads beside the step - loaded by ``compute``."""

    packs: Sequence[dict[str, Any]]
    agents: Sequence[dict[str, Any]]
    # step -> the people named to do it, and who the named people are.
    executor_ids: Mapping[uuid.UUID, Sequence[uuid.UUID]]
    assignees: Mapping[uuid.UUID | None, dict[str, Any]]
    # ``_human_layer`` by id, and those of it the match may offer.
    person_of: Mapping[uuid.UUID, dict[str, Any]]
    matchable: Sequence[dict[str, Any]]
    # step -> the competences off its subject (HRP-1278).
    unfit: Mapping[uuid.UUID, set[uuid.UUID]]


@dataclass(frozen=True)
class RowData:
    """What ``_row_of`` reads beside the step and who does it - loaded by
    ``compute``, the clock included."""

    container: WorkContainer
    skill_status: Mapping[uuid.UUID, str]
    skill_pack: Mapping[uuid.UUID, uuid.UUID | None]
    # Steps resting on a code the model was unsure of (``TENTATIVE_BELOW``).
    unsure: Collection[uuid.UUID]
    # HRP-913: a candidate's load - steps assigned to them in every process,
    # steps of this one matched to them alone (``_matched_alone``).
    assigned: Mapping[uuid.UUID, int]
    matched: Mapping[uuid.UUID, int]
    # HRP-1295: ``_step_runs``, and the moment it was read at.
    reported: Mapping[uuid.UUID, Mapping[str, Any]]
    now: datetime
    hire_needs: Mapping[str, dict[str, Any]]
    agent_required: bool
    # HRP-1416: ``hours_lane_of``'s ``need_role``.
    hours_need_role: bool = True


def _executors_of(
    step: WorkStep, cognitive: Sequence[str], known: MatchData
) -> list[dict[str, Any]]:
    """HRP-1197: several people may do the step, each with what they lack:
    HRP-913 - what no assessment confirms, as in the match; HRP-1278 - what
    only a competence off the step's subject confirms, too."""
    unfit = known.unfit.get(step.id, set())
    held_by = {
        e: _held(known.person_of[e], unfit) if e in known.person_of else {}
        for e in known.executor_ids[step.id]
    }
    return sorted(
        (
            {
                **known.assignees[e],
                "label": "assigned",
                "missing_codes": [
                    c for c in cognitive if held_by[e].get(c) != "assessed"
                ],
            }
            for e in known.executor_ids[step.id]
            if e in known.assignees
        ),
        key=lambda p: (p["name"], str(p["employee_id"])),
    )


def _who_does(
    step: WorkStep, primitives: Sequence[Primitive], known: MatchData
) -> WhoDoes:
    """HRP-1397: who does the step - an agent, people or nobody, and who
    could. No database: ``compute`` asks it before the row is built, as the
    load of the candidates is read for the people it names."""
    codes = {p.code for p in primitives}
    cognitive = [p.code for p in primitives if count_toward_coverage(p)]
    mode = effective_mode(step, primitives)
    unfit = known.unfit.get(step.id, set())
    # HRP-809: the company's word outranks the match, an agent's
    # included; the agent stays on the row as what could take it.
    executors = _executors_of(step, cognitive, known)
    agent = None
    candidates: list[dict[str, Any]] = []
    verdict: Verdict
    if cognitive:
        agent = _agent_of(step, primitives, known.packs, known.agents)
        if executors:
            verdict = "human"
        else:
            # Cognitive codes only, like ``required_codes`` and an
            # assignee's ``missing_codes``: a boundary code is why the
            # step stays with people, not something an assessment holds.
            # HRP-913: one candidate is named, several are listed.
            candidates = _match_human(
                set(cognitive), known.matchable, unfit, step.subject_area
            )
            verdict = "agent" if agent else "human" if candidates else "gap"
    elif not codes and step.classified_at is None:
        # HRP-944: typed in with no codes and never classified - not a
        # step that needs no capability.
        verdict = "unclassified"
    else:
        verdict = "out_of_scope"
    # HRP-1324: code does an AI step marked so, by the company or by a
    # breakdown (HRP-1383), or one its code bot stands on - not a model,
    # so no bot instruction and no bot to put on it; the role still says
    # what kind of work. The code's name is a label only.
    code_does = (
        agent is not None
        and ai_step({"verdict": verdict, "mode": mode})  # all it reads
        and (step.by_code or agent["agent_category"] == "code")
    )
    return {
        "required_codes": cognitive,
        "in_scope": bool(cognitive),
        "mode": mode,
        "verdict": verdict,
        "agent": agent,
        "code_does": code_does,
        # HRP-1325: offered where a bot would do the work and none
        # stands - not on a step people are named to do.
        "fitting_bot_ids": (
            _fitting(codes, known.packs, known.agents, step.manual_pack_id)
            if cognitive
            and mode in CANDIDATE_MODES
            and not executors
            and not (agent and agent["agent_id"])
            and not code_does
            else []
        ),
        "candidates": candidates,
        # HRP-1281: only on a gap - they do not close it.
        "developable": (
            _developable(cognitive, known.matchable, unfit, step.subject_area)
            if verdict == "gap"
            else []
        ),
        "executors": executors,
        "accountable": known.assignees.get(step.accountable_employee_id),
    }


def _matched_alone(whos: Sequence[WhoDoes]) -> Counter[uuid.UUID]:
    """HRP-913: person -> the steps of the process matched to them alone (a
    backup behind an agent is not on them)."""
    return Counter(
        only["employee_id"]
        for who in whos
        if who["verdict"] == "human"
        and not who["executors"]
        and (only := _sole(who["candidates"])) is not None
    )


def _skill_shown(step: WorkStep, agent: RowAgent | None, known: RowData) -> str:
    """The status of the step's bot instruction, as the row says it."""
    skill = known.skill_status.get(step.id, "none")
    if (
        skill == "ready"
        and agent is not None
        and agent["pack_manual"]
        and known.skill_pack.get(step.id) != agent["pack_id"]
    ):
        # HRP-863: the file was written for the pack the step had before
        # the company named this one - not a skill of this agent type.
        # Kept, not deleted: naming the old pack back makes it ready again.
        return "none"
    return skill


def _row_of(
    step: WorkStep, primitives: Sequence[Primitive], who: WhoDoes, known: RowData
) -> CoverageRow:
    """HRP-1397: the coverage row of one step, the one place it is put
    together - no database, everything read is in the arguments."""
    mode, verdict, executors = who["mode"], who["verdict"], who["executors"]
    hours_lane = hours_lane_of(who, need_role=known.hours_need_role)
    reported = known.reported.get(step.id)
    candidates = [
        {
            **c,
            "load_assigned": known.assigned.get(c["employee_id"], 0),
            "load_matched": known.matched.get(c["employee_id"], 0),
        }
        for c in who["candidates"]
    ]
    base: RowBase = {
        # The step's stored fields a row repeats (``ROW_STEP_FIELDS``).
        **cast(StepFields, step_fields(step)),
        **who,
        "step_id": step.id,
        "position": step.position,
        "state": step.state,
        "codes": [p.code for p in primitives],
        "mode_manual": bool(who["in_scope"] and step.manual_mode),
        "quality": step_quality(primitives),
        # HRP-1197: the first of the people named, by name. Without them it
        # is the only candidate of the match, if there is one (HRP-913).
        "human": executors[0] if executors else _sole(candidates),
        "human_backup": verdict == "agent" and bool(candidates),
        "candidates": candidates,
        "candidates_count": len(candidates),
        # HRP-1293: in an AI lane there is nothing to check until an
        # AI role takes the step - who does it is the open question,
        # one call to name a person, not two.
        "needs_accountable": (
            who["accountable"] is None
            and who["in_scope"]
            and (
                (
                    mode in ("draft_then_review", "review_required")
                    and verdict == "agent"
                )
                or step.responsibility != "none"
            )
        ),
        "gap_label": (
            gap_label_for(step, known.container) if verdict == "gap" else None
        ),
        "hours_per_year": step_hours(step),
        "hours_lane": hours_lane,
        "skill_status": _skill_shown(step, who["agent"], known),
        "tentative": step.state != "accepted" or step.id in known.unsure,
        # HRP-861: off the row's own lane, so a mode the company set by hand
        # (HRP-863) is already in it.
        "review_human_share": review_share(step, hours_lane),
    }
    worked: RowWorked = {
        **base,
        "runs": runs_of(step, base, reported, known.now),
        "needs_instruction": needs_instruction(base, reported),
        "hire_need": known.hire_needs.get(str(step.id)),
        "awaits_role": awaits_role(base),
    }
    # HRP-1198/1206: the open item of every row, so To finish counts come
    # with the coverage the page loads anyway - one rule with the screen.
    with_todo: RowTodo = {
        **worked,
        "todo": gap_kind(worked, agent_required=known.agent_required),
    }
    return {
        **with_todo,
        "lane": lane_of(with_todo),
        "ai_step": ai_step(with_todo),
        "open_items": open_items(with_todo, agent_required=known.agent_required),
    }


class Totals(TypedDict):
    """What ``_totals_of`` adds up, under the keys of the coverage."""

    candidate_step_ids: list[uuid.UUID]
    shares: dict[str, float] | None
    hours: dict[str, Any]
    quality: dict[str, int]
    money: dict[str, Any] | None


def _totals_of(
    rows: Sequence[CoverageRow],
    steps: Sequence[WorkStep],
    tenant_rate: Decimal | None,
) -> Totals:
    """HRP-1397: the figures of a process off its finished rows and the steps
    they are of, in the same order. No database: everything read is in the
    arguments."""
    in_scope = [r for r in rows if r["in_scope"]]
    candidates = [r for r in in_scope if r["mode"] in CANDIDATE_MODES]
    # HRP-1280: in scope plus the steps people do with no capability to
    # match - everything but a step nobody classified.
    counted = [r for r in rows if bucket_of(r) is not None]
    estimated = [
        (r, yearly) for r in counted if (yearly := r["hours_per_year"]) is not None
    ]
    hours = dict.fromkeys(("moves", "to_review", "stays"), 0.0)
    for r, yearly in estimated:
        bucket = bucket_of(r)
        assert bucket is not None  # ``estimated`` is of the counted rows
        hours[bucket] += yearly
    total = sum(hours.values())
    # HRP-861: "before" is ``to_review``, untouched; this is "after" - what
    # the checkers keep - and the difference is freed like the agent bucket.
    to_review_after = sum(
        (
            yearly * share / 100
            for r, yearly in estimated
            if (share := r["review_human_share"]) is not None
        ),
        0.0,
    )
    # HRP-862: potential is what an agent type could take; automated is what
    # an agent the tenant registered ("I already use this") does today - on a
    # step whose mode lets an agent have it at all. A step the mode keeps with
    # a person counts in ``stays``, and counting its hours here as well made
    # the card read "120 of 156 already automated" next to 44 that stay.
    # HRP-1324: code does a step today with or without a bot of its own.
    automated = sum(
        (
            yearly
            for r, yearly in estimated
            if ai_step(r) and (_bot_on(r) is not None or r["code_does"])
        ),
        0.0,
    )
    shares = None
    if (
        len(counted) >= MIN_STEPS_FOR_SHARES
        and total > 0
        # HRP-1416: hours AI could take, not steps in its modes.
        and any(bucket_of(r) in ("moves", "to_review") for r, _ in estimated)
    ):
        shares = {bucket: value * 100 / total for bucket, value in hours.items()}
    quality = Counter(r["quality"] for r in in_scope)
    return {
        "candidate_step_ids": [r["step_id"] for r in candidates],
        "shares": shares,
        "hours": {
            "total": total,
            **hours,
            "to_review_after": to_review_after,
            "freed": max(
                0.0, hours["moves"] + hours["to_review"] - to_review_after
            ),  # clamped like the money, see ``money_of``
            "automated": automated,
            "unestimated": len(counted) - len(estimated),
            "fact_30d": fact_of(rows, steps),
        },
        "quality": {key: quality[key] for key in QUALITY_ORDER},
        # HRP-868: a step may name its own rate, so the money is summed here.
        "money": money_of(
            [r for r, _ in estimated],
            {step.id: step_rate(step, tenant_rate) for step in steps},
        ),
    }


async def compute(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    container_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
    schedule_mapping: bool = True,
    people: bool = True,
    readable: ColumnElement[bool] | None = None,
    hours_need_role: bool = True,
) -> dict[str, Any]:
    """Coverage of every step of the container, on any step state.
    ``schedule_mapping`` is the caller's right to start a model run over the
    tenant's unmapped competences: a manager's read does, a plain reader's
    (HRP-810) does not - it is answered from what is mapped.

    ``people=False`` skips the tenant-wide human layer, for a caller that
    reads only ``summary_of``: the hours and the shares follow the modes and
    the agents, and without people an unmatched step reads as a gap.

    ``readable`` (HRP-913) is the reader's condition on the containers
    (``work.access.visible``): a candidate's assigned steps are counted in
    the processes the reader may open only. None counts every one - for a
    caller that shows no load to anybody.

    ``hours_need_role=False`` (HRP-1416) counts a step's hours by its mode
    alone, an AI role or not (``hours_lane_of``) - the public check only."""
    started = time.perf_counter()
    container = await get_container(db, tenant_id, container_id)
    steps = await _steps(db, container.id)
    executor_ids = await service.step_executor_ids(db, [s.id for s, _ in steps])
    packs, agents = await _agent_layer(db, tenant_id)
    people_layer, referenced = (
        await _human_layer(
            db,
            tenant_id,
            {p.code for _step, ps in steps for p in ps},
            also=_assignee_ids([s for s, _ in steps], executor_ids),
        )
        if people
        else ([], set())
    )
    skill_status: dict[uuid.UUID, str] = {}
    skill_pack: dict[uuid.UUID, uuid.UUID | None] = {}
    unsure: set[uuid.UUID] = set()
    if steps:
        rows = await db.execute(
            select(
                WorkStepSkill.step_id,
                WorkStepSkill.status,
                WorkStepSkill.updated_at,
                WorkStepSkill.pack_id,
            ).where(WorkStepSkill.step_id.in_([s.id for s, _ in steps]))
        )
        # A row abandoned in ``generating`` (cancelled request, worker
        # restart) stops blocking here the way it does in the service:
        # past the timeout it reads as failed, so the button retries.
        now = datetime.now(UTC)
        for step_id, status, updated_at, pack_id in rows.tuples().all():
            skill_status[step_id] = service.effective_skill_status(
                status, updated_at, now
            )
            skill_pack[step_id] = pack_id
        unsure = set(
            (
                await db.execute(
                    select(WorkStepPrimitive.step_id).where(
                        WorkStepPrimitive.step_id.in_([s.id for s, _ in steps]),
                        WorkStepPrimitive.confidence < TENTATIVE_BELOW,
                        WorkStepPrimitive.confirmed_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )

    assignees = await _assignees(db, tenant_id, [s for s, _ in steps], executor_ids)
    # HRP-1278: which competences are off each step's subject, and which
    # pairs the model has yet to be asked about - the match's, and, for a
    # reader who may start the run, the ones a hire need or a SKILL.md of
    # the step would name. Not on a step people are assigned to: no hire
    # need is opened for it, and its pairs would be paid for again on every
    # rewrite of the process text; a SKILL.md made for one anyway reads its
    # competences unjudged, with the prompt's subject rule as the guard. The pool never changes the match: an
    # assessed competence is a match pair already, and one no one holds
    # assessed confirms nothing either way (``_counts``).
    fit_pairs = _fit_candidates(
        steps, people_layer, {s.id for s, _ in steps if not executor_ids[s.id]}
    )
    if schedule_mapping and people:
        extra = await fit_service.pool(
            db,
            tenant_id,
            {
                s.id: {p.code for p in ps if count_toward_coverage(p)}
                for s, ps in steps
                if not executor_ids[s.id]
            },
        )
        for step_id, ids in extra.items():
            fit_pairs.setdefault(step_id, set()).update(ids)
    verdicts = await fit_service.read_verdicts(
        db, tenant_id, container, [s for s, _ in steps], fit_pairs
    )

    match_data = MatchData(
        packs=packs,
        agents=agents,
        executor_ids=executor_ids,
        assignees=assignees,
        person_of={p["id"]: p for p in people_layer},
        # HRP-959: an assignee on leave keeps their codes; the match offers
        # only people who are here to take a step.
        matchable=[p for p in people_layer if p["active"]],
        unfit=verdicts.unfit,
    )
    whos = [_who_does(step, primitives, match_data) for step, primitives in steps]

    # HRP-1295: what the bots reported, against the plan.
    now = datetime.now(UTC)
    reported = await _step_runs(db, tenant_id, [s.id for s, _ in steps], now)
    # HRP-913: a candidate's load, in two parts - the steps the company
    # assigned to them in every process not archived, and the steps of this
    # one matched to them alone.
    # ponytail: matched in this container only - across processes it needs
    # every container's coverage computed; add it if a cached match lands.
    assigned = await _assigned_steps(
        db,
        tenant_id,
        {c["employee_id"] for who in whos for c in who["candidates"]},
        readable,
    )
    needs = await _hire_need_of_step(db, tenant_id, container_id)
    # The one rate the ROI is priced at (§5.2); no GEO benchmark behind it.
    tenant = await db.get(Tenant, tenant_id)
    agent_required = not (tenant is not None and tenant.is_demo)

    row_data = RowData(
        container=container,
        skill_status=skill_status,
        skill_pack=skill_pack,
        unsure=unsure,
        assigned=assigned,
        matched=_matched_alone(whos),
        reported=reported,
        now=now,
        hire_needs=needs,
        agent_required=agent_required,
        hours_need_role=hours_need_role,
    )
    result_rows = [
        _row_of(step, primitives, who, row_data)
        for (step, primitives), who in zip(steps, whos, strict=True)
    ]
    totals = _totals_of(
        result_rows,
        [s for s, _ in steps],
        tenant.hourly_rate if tenant is not None else None,
    )

    unmapped, mapping_pending = await _mapping_pending(
        db, tenant_id, referenced, user_id, schedule=schedule_mapping
    )
    # HRP-1278: the subject of each pair, asked once the codes are settled -
    # a mapping in flight changes which competences the steps reach. The
    # banner covers both runs: either one refines the same rows. Not on a
    # demo: it makes no live model call (HRP-276), its mapping is seeded,
    # and an unjudged pair counts as before.
    fit_pending = (
        schedule_mapping
        and not unmapped
        and bool(verdicts.unjudged)
        and not (tenant is not None and tenant.is_demo)
        and await fit_service.schedule(
            tenant_id, container.id, verdicts.unjudged, user_id
        )
    )

    logger.info(
        "coverage computed: container=%s steps=%d people=%d agents=%d in %.0f ms",
        container.id,
        len(result_rows),
        len(people_layer),
        len(agents),
        (time.perf_counter() - started) * 1000,
    )
    return {
        "container_id": container.id,
        "title": container.title,
        # For the skills bundle's README; the packs are loaded here anyway.
        # By id (HRP-911): the tenant's own pack may share a built-in code.
        "packs": {p["id"]: {"title": p["title"], "own": p["own"]} for p in packs},
        # HRP-1291: the menu of a step's bot, by name as the registry lists
        # them - for every reader of the process, as the registry itself is
        # for the managers of the section only.
        "bots": [
            {
                "agent_id": a["id"],
                "name": a["name"],
                "pack_id": a["pack_id"],
                "pack_code": a["pack_code"],
            }
            for a in agents
            if a["pack_id"] is not None
        ],
        "status": container.status,
        "mapping_pending": mapping_pending or fit_pending,
        "candidate_step_ids": totals["candidate_step_ids"],
        "shares": totals["shares"],
        "hours": totals["hours"],
        "review_human_share_default": DEFAULT_REVIEW_HUMAN_SHARE,
        "quality": totals["quality"],
        "hourly_rate": (
            float(tenant.hourly_rate)
            if tenant is not None and tenant.hourly_rate is not None
            else None
        ),
        "hourly_rate_currency": tenant.hourly_rate_currency if tenant else None,
        "money": totals["money"],
        # What every row's ``todo`` and ``open_items`` were worked out with
        # (HRP-1280); not on the wire, ``CoverageRead`` has no such field.
        "agent_required": agent_required,
        "steps": result_rows,
    }


def summary_of(result: dict[str, Any]) -> dict[str, Any]:
    """HRP-862: what the list page shows of a computed coverage. Hours,
    shares and counts only - no money and nobody's name: one summary is
    stored for every reader of the list, whatever each of them may see on
    the process. Rounded, so the same breakdown always compares equal to
    what is stored. ``automated_share`` has the denominator of every other
    share here, the estimated hours, and follows the same gate: a breakdown
    the process page shows no percentages for shows none in the list either.

    HRP-1280: ``steps`` and ``open``, the process screen's To finish as
    counts - steps that need people, a checker, an instruction, and the AI
    roles that wait for a bot (none on a demo, HRP-1201). HRP-1396: counted
    off what each row says is open on it (``open_items``), the list the
    process screen reads - the rule is there, once."""
    hours, shares = result["hours"], result["shares"]
    rows: list[CoverageRow] = result["steps"]
    # One bot an AI role, however many of its steps wait; a step that waits
    # for its role (it has none yet) is one more.
    bots = {
        r["agent"]["pack_id"] if r["agent"] else r["step_id"]
        for r in rows
        if "bots" in r["open_items"]
    }
    return {
        # HRP-1295: not the fact - the summary is everyone's, and stored.
        "hours": {
            key: round(value, 2) for key, value in hours.items() if key != "fact_30d"
        },
        "shares": shares and {key: round(value, 2) for key, value in shares.items()},
        "automated_share": (
            None
            if shares is None
            else round(hours["automated"] * 100 / hours["total"], 2)
        ),
        "steps": len(rows),
        "open": {
            "people": sum("people" in r["open_items"] for r in rows),
            "checkers": sum("checkers" in r["open_items"] for r in rows),
            "bots": len(bots),
            "instructions": sum("instructions" in r["open_items"] for r in rows),
        },
    }


async def remember_summary(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    container_id: uuid.UUID,
    result: dict[str, Any],
) -> bool:
    """Store ``summary_of(result)`` on the container, for the list; True when
    it was written. The one writer: the coverage read calls it, ``gaps``
    - the same computation, for the open items and the hire guard - does not.

    Written only when the figures changed, and without moving ``updated_at``:
    the list is ordered by it, and a figure recomputed on somebody's read is
    not an edit of the container.

    One statement rather than a read-modify-write: the row is not read back,
    the "changed?" test is the WHERE clause, and a container edit committed
    while the coverage was being computed keeps its own ``updated_at``. Two
    reads racing can still leave the older figures behind - accepted: the
    next read of either writes them over, and nothing but a list column
    hangs on them. A cache that cannot be written is not worth the read it
    serves, so a failure is rolled back and logged, not raised."""
    summary = summary_of(result)
    # ``compute`` loaded the container into this session, so ``get`` is an
    # identity-map hit: an unchanged summary - most reads, the mapping polls
    # included - costs no statement and no commit.
    loaded = await db.get(WorkContainer, container_id)
    if loaded is not None and loaded.coverage_summary == summary:
        return False
    try:
        written = await db.execute(
            update(WorkContainer)
            .where(
                WorkContainer.id == container_id,
                WorkContainer.tenant_id == tenant_id,
                WorkContainer.coverage_summary.is_distinct_from(summary),
            )
            # In the SET clause with the value it has, so ``onupdate`` stays out.
            .values(coverage_summary=summary, updated_at=WorkContainer.updated_at)
            # "fetch", not False: a container already loaded in this
            # session must not keep the figures it had before the write.
            .execution_options(synchronize_session="fetch")
        )
        await db.commit()
    except SQLAlchemyError:
        logger.exception("coverage summary not stored: container=%s", container_id)
        await db.rollback()
        return False
    return bool(written.rowcount)  # type: ignore[attr-defined]


# Used by ``compute`` above (resolved at call time) and by ``gaps``.
async def _hire_need_of_step(
    db: AsyncSession, tenant_id: uuid.UUID, container_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """step id (as a string) → the newest hire need of the container that
    still points at a vacancy or at its own talent card (HRP-801, QA 12.11).
    A deleted vacancy or card leaves the column NULL; a need left with
    neither drops out of the screen, and the step can be handed over again.
    The card is the need's own, else the vacancy's live twin."""
    rows = await db.execute(
        select(WorkHireNeed)
        .where(
            WorkHireNeed.tenant_id == tenant_id,
            WorkHireNeed.container_id == container_id,
            or_(
                WorkHireNeed.vacancy_id.is_not(None),
                WorkHireNeed.talent_card_id.is_not(None),
            ),
        )
        .order_by(WorkHireNeed.created_at.desc(), WorkHireNeed.id.desc())
    )
    needs = rows.scalars().all()
    cards = await live_talent_cards(db, tenant_id, {n.vacancy_id for n in needs})
    out: dict[str, dict[str, Any]] = {}
    for need in needs:
        for step_id in need.step_ids:
            out.setdefault(str(step_id), need_link(need, cards))
    return out


def need_link(
    need: WorkHireNeed, cards: Mapping[uuid.UUID, uuid.UUID]
) -> dict[str, Any]:
    """The need as a step reads it (``GapHireNeed``), ``cards`` being
    ``live_talent_cards`` of its vacancy."""
    return {
        "id": need.id,
        "vacancy_id": need.vacancy_id,
        "label": need.label,
        "talent_card_id": need.talent_card_id
        or (cards.get(need.vacancy_id) if need.vacancy_id else None),
    }


async def live_talent_cards(
    db: AsyncSession, tenant_id: uuid.UUID, vacancy_ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, uuid.UUID]:
    """vacancy id → its talent-market twin (HRP-801), only while the card
    exists: a card deleted in the talent market leaves ``talent_card_id``
    behind - ``vacancy_service._linked_card_id``'s rule, as one join."""
    from app.modules.recruitment.models import Vacancy
    from app.modules.talent_market.models import TalentCard

    ids = [v for v in vacancy_ids if v is not None]
    if not ids:
        return {}
    rows = await db.execute(
        select(Vacancy.id, TalentCard.id)
        .join(
            TalentCard,
            and_(
                TalentCard.id == Vacancy.talent_card_id,
                TalentCard.tenant_id == tenant_id,
            ),
        )
        .where(Vacancy.tenant_id == tenant_id, Vacancy.id.in_(ids))
    )
    return dict(rows.tuples().all())


def redact_people(
    result: dict[str, Any],
    *,
    visible: set[uuid.UUID] | None,
    skill_ids: Mapping[uuid.UUID, uuid.UUID] | None = None,
) -> dict[str, Any]:
    """The coverage as one reader may see it.

    ``skill_ids``: the skills of the steps this reader may open in the
    library (``bot_skills.service.visible_step_skills``); the row of any
    other step has None.

    ``visible`` is their HR scope (``access_scope.get_visible_employee_ids``,
    None for no limit), which answers for what comes from assessments
    (HRP-810, HRP-623): a matched colleague outside it is dropped, the
    verdict stays; an assignee stays named - the company made that choice,
    no assessment did - but without the capabilities they lack.

    A person's status is not redacted: leave shows to every reader of the
    section, ``view`` as ``manage`` (HRP-1020 REDO, QA 30.10) - the gate keeps
    ``none`` out of Coverage altogether.

    HRP-913: the candidates are cut to the reader's scope, then counted and
    cut to ``CANDIDATES_SHOWN`` - for every reader, ``visible`` None too:
    the response carries the count and the first few in full. HRP-1281:
    the developable people too - their scores are assessments as well."""
    rows: list[CoverageRow] = result["steps"]
    for raw in rows:
        # The one place a computed row becomes a served one: it gains
        # developable_count and bot_skill_id here, in place.
        row = cast(ServedRow, raw)
        row["bot_skill_id"] = skill_ids.get(row["step_id"]) if skill_ids else None
        developable = row.get("developable", [])
        if visible is not None:
            developable = [d for d in developable if d["employee_id"] in visible]
        row["developable_count"] = len(developable)
        row["developable"] = developable[:CANDIDATES_SHOWN]
        if visible is not None:
            row["executors"] = [
                e if e["employee_id"] in visible else {**e, "missing_codes": []}
                for e in row["executors"]
            ]
            if row["executors"]:
                row["human"] = row["executors"][0]
            else:
                row["candidates"] = [
                    c for c in row["candidates"] if c["employee_id"] in visible
                ]
                row["human"] = _sole(row["candidates"])
                row["human_backup"] = row["human_backup"] and bool(row["candidates"])
        row["candidates_count"] = len(row["candidates"])
        row["candidates"] = row["candidates"][:CANDIDATES_SHOWN]
    return result


def gap_kind(row: RowWorked, *, agent_required: bool = True) -> str | None:
    """Which open item a coverage row is, or None when it is none (§5.10).
    ``agent_required=False`` (the demo sandbox, HRP-1201) closes an agent's
    step on its skill file alone: a visitor has no agent of their own to
    register, and the step must not wait on one. HRP-1323: nor does a step
    wait on a file its bot works without (``needs_instruction``). HRP-1198:
    a step people do stays until the company names who does it - a match
    is not an assignment. HRP-1280: so does every step whose hours are
    people's (the ``stays`` bucket) - out of scope, kept with people by its
    mode while an AI role still matches it, or in an AI lane with no AI role
    (HRP-1416), which reads ``no_owner`` while nobody is matched."""
    if row["verdict"] == "gap":
        return "no_owner"
    if not row["executors"] and (
        row["verdict"] in ("human", "out_of_scope") or bucket_of(row) == "stays"
    ):
        return "unassigned"
    # The mode has to agree, not only the pack match: a tenant may add any
    # catalog code to its own agent, including a judgement or a boundary
    # one, and such a step would otherwise be listed with a skill button
    # that the service refuses.
    if ai_step(row) and (
        # HRP-1324: a step code does waits on no bot.
        (agent_required and _bot_on(row) is None and not row["code_does"])
        or row["needs_instruction"]
    ):
        return "not_automated_yet"
    return None


async def gaps(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    container_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
    schedule_mapping: bool = True,
    visible: set[uuid.UUID] | None = None,
    readable: ColumnElement[bool] | None = None,
) -> list[dict[str, Any]]:
    """Everything unclosed, in breakdown order: the steps nobody covers
    (``no_owner``, each with the hire need it was already handed to,
    HRP-759), the ones an agent could take but nobody has automated yet
    (``not_automated_yet``) and the ones people do with nobody assigned
    (``unassigned``, HRP-1198, with the person the match found). One list
    with a ``kind`` - the row's ``todo`` - so the filter lives in one place
    and the hire guard can read it. ``visible`` is the reader's HR scope,
    as for the coverage itself; None names everyone. ``readable`` is the
    reader's container condition, as for ``compute``."""
    result = redact_people(
        await compute(
            db,
            tenant_id,
            container_id,
            user_id=user_id,
            schedule_mapping=schedule_mapping,
            readable=readable,
        ),
        visible=visible,
    )
    served: list[ServedRow] = result["steps"]
    rows = []
    for r in served:
        kind = r["todo"]
        if kind is None:
            continue
        rows.append(
            {
                "step_id": r["step_id"],
                "position": r["position"],
                "title": r["title"],
                "kind": kind,
                "mode": r["mode"],
                "gap_label": r["gap_label"],
                "required_codes": r["required_codes"],
                "codes": r["codes"],
                "agent": r["agent"],
                "skill_status": r["skill_status"],
                "hire_need": r["hire_need"],
                "human": r["human"],
                "candidates": r["candidates"],
                "candidates_count": r["candidates_count"],
            }
        )
    return rows
