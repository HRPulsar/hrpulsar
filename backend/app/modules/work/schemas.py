"""Wire schemas of ``/api/work`` (HRP-754)."""

from __future__ import annotations

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    create_model,
    field_validator,
    model_validator,
)

from app.modules.ai_workforce.schemas import AgentCategory
from app.modules.company.subject_areas import SUBJECT_AREAS, SubjectArea
from app.modules.work.models import (
    HOURS_PER_RUN_MAX,
    HOURS_PER_RUN_MIN,
    RUN_COUNT_MAX,
    RUN_REF_MAX,
    RUNS_PER_YEAR_MAX,
)

ContainerType = Literal["initiative", "process"]
ContainerStatus = Literal["draft", "active", "archived"]
GapLabel = Literal["hire", "agency"]
Responsibility = Literal["none", "reputational", "formal", "regulatory"]
Reversibility = Literal["reversible", "costly", "irreversible"]
OutputType = Literal["draft", "external_change"]
# W6: the step's yearly hours are hours_per_run x runs_per_year; null
# means "not estimated" and keeps the step out of the shares.
HoursPerRun = Annotated[float, Field(ge=HOURS_PER_RUN_MIN, le=HOURS_PER_RUN_MAX)]
RunsPerYear = Annotated[int, Field(ge=1, le=RUNS_PER_YEAR_MAX)]
StepState = Literal["system_suggested", "tenant_edited", "accepted"]
# What coverage derives for a step; on the step itself only as the
# company's override (HRP-863).
AutomationMode = Literal[
    "automatable",
    "draft_then_review",
    "review_required",
    "blocked_judgment",
    "blocked_physical",
]
# HRP-861: percent of a reviewed step's hours that stays with the checker.
ReviewHumanShare = Annotated[int, Field(ge=0, le=100)]
# HRP-868: the step's own rate, in the tenant's currency. The floor is a
# cent, not a hair above zero: the column is Numeric(10, 2), so anything
# smaller would be stored as 0.00 and price the step at nothing.
StepHourlyRate = Annotated[float, Field(ge=0.01, le=99_999_999)]
Visibility = Literal["company", "restricted"]
AccessLevel = Literal["manage", "edit", "read"]
RuleRoleCode = Literal["manager", "recruiter", "hiring_manager", "employee"]
AccessLogAction = Literal[
    "owner_changed", "visibility_changed", "rule_added", "rule_removed"
]

TITLE_MAX = 300
TEXT_MAX = 20_000
# HRP-1197: people named to do one step.
MAX_STEP_EXECUTORS = 50
# HRP-1280: a step's phase, the column's width.
PHASE_MAX = 80
# HRP-1324: the name of the code that does a step - the width of a bot's
# name, which it stands in for.
CODE_NAME_MAX = 200
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_MAX)
]
# HRP-1055: the breakdown is generated from it, so a container is not saved
# without one. The column stays nullable for the rows from before.
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TEXT_MAX)
]


def _blank_to_none(value: Any) -> Any:
    """HRP-1229: the goal is trimmed like the description, and an empty or
    blank one is no goal - stored as null, so every reader sees "no goal"
    rather than a goal of spaces and line breaks."""
    if isinstance(value, str):
        return value.strip() or None
    return value


def _breaks_line(char: str) -> bool:
    return unicodedata.category(char) in ("Cc", "Zl", "Zp")


def _single_line(value: str | None) -> str | None:
    """HRP-1324: a name the screen shows on one line - a line break or a
    control character inside it is refused, not kept."""
    if value is not None and any(_breaks_line(c) for c in value):
        raise ValueError("Must be one line, without line breaks or control characters")
    return value


class ContainerCreate(BaseModel):
    _goal = field_validator("goal", mode="before")(_blank_to_none)

    type: ContainerType
    title: Title
    description: Description
    goal: str | None = Field(default=None, max_length=TEXT_MAX)
    owner_id: uuid.UUID | None = None
    gap_default_label: GapLabel = "hire"


def _not_null(value: Any) -> Any:
    """PATCH bodies: an absent field is untouched, an explicit ``null``
    clears it - except on NOT NULL columns, where it is refused here so it
    surfaces as a 422 naming the field rather than a 500 from the flush."""
    if value is None:
        raise ValueError("Field required")
    return value


class ContainerUpdate(BaseModel):
    _reject_null = field_validator(
        "title", "description", "status", "gap_default_label", mode="before"
    )(_not_null)
    # A blank goal clears it, as an explicit null does.
    _goal = field_validator("goal", mode="before")(_blank_to_none)

    title: Title | None = None
    description: Description | None = None
    goal: str | None = Field(default=None, max_length=TEXT_MAX)
    # ``active`` is reached only through accept, which also flips the steps
    # and pins the catalog version. HRP-1286: ``draft`` takes a container out
    # of the archive, and the answer carries the status its steps give it -
    # ``active`` when every one is accepted - so asking twice changes nothing.
    status: Literal["draft", "archived"] | None = None
    owner_id: uuid.UUID | None = None
    gap_default_label: GapLabel | None = None


class AccessOwnerRead(BaseModel):
    """The owner of a process the way the shared employee line shows a
    person (HRP-810): name, position and status. ``active`` is False once
    the owner left - the account is off or the card is not active; on leave
    is still with the company."""

    user_id: uuid.UUID
    # HRP-829 REDO: the card the name links to; none for an account with no card.
    employee_id: uuid.UUID | None = None
    name: str
    position_title: str | None = None
    # The employee card's status; an account with no card reads by the
    # account alone - ``active``, or ``inactive`` once it is switched off.
    status: str = "active"
    active: bool


class ContainerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    type: ContainerType
    title: str
    description: str | None
    goal: str | None
    status: ContainerStatus
    owner_id: uuid.UUID | None
    created_by_id: uuid.UUID | None
    source: str
    catalog_version: str
    gap_default_label: GapLabel
    visibility: Visibility
    # HRP-810: what the caller may do with it - filled by the router, which
    # knows the caller; the service returns rows.
    my_access: AccessLevel | None = None
    # HRP-810 REDO: the owner as the list's Owner column shows them; filled
    # by the router next to ``my_access``.
    owner: AccessOwnerRead | None = None
    # HRP-862: ``coverage.summary_of`` as last computed - ``hours``, ``shares``
    # and ``automated_share``; HRP-1280: ``steps`` (how many) and ``open``
    # (``people``, ``checkers``, ``bots``, ``instructions``: the To finish
    # counts), absent from a summary stored before. Null until the coverage
    # was opened once. Left untyped on purpose: it is a stored cache, and a
    # row written by an older release must read as "not known" rather than
    # fail the whole list.
    coverage_summary: dict[str, Any] | None = None
    # HRP-1313: a breakdown of this text is answered by the demo's prepared
    # steps (``service.demo_preset``) and costs nothing, so the screen names
    # no price for it. The router answers it for a single container - False
    # outside a demo sandbox and for any other text. None is "not asked":
    # the list does not look, and a null there is not a "no".
    preset_breakdown: bool | None = None
    created_at: datetime
    updated_at: datetime


class ContainerList(BaseModel):
    items: list[ContainerRead]
    total: int


class AccessRuleRef(BaseModel):
    """One target of an access rule (HRP-810). Exactly one field is set; the
    service refuses anything else with ``work_access_rule_invalid``."""

    role_code: RuleRoleCode | None = None
    position_id: uuid.UUID | None = None
    employee_id: uuid.UUID | None = None


class AccessRuleRead(AccessRuleRef):
    # A position's title or an employee's name; a role is labelled by the SPA.
    label: str | None = None


class AccessLogRead(BaseModel):
    action: AccessLogAction
    actor_name: str | None
    payload: dict[str, Any] | None
    created_at: datetime


class ContainerAccessRead(BaseModel):
    visibility: Visibility
    owner: AccessOwnerRead | None
    rules: list[AccessRuleRead]
    history: list[AccessLogRead]


class StepPersonRead(BaseModel):
    """HRP-1197: an active employee as a candidate executor of one step.
    ``match_percent`` - the share of the step's capabilities the person's
    completed assessments confirm, the coverage match's own rule (HRP-913);
    ``expected`` - the grade matrix of their position expects a capability
    no assessment confirmed. None / False for a person outside the reader's
    HR scope, since both are read off their assessments and grade."""

    employee_id: uuid.UUID
    name: str
    email: str | None
    position_title: str | None
    match_percent: int | None
    expected: bool = False


class ProcessPersonRead(BaseModel):
    employee_id: uuid.UUID
    user_id: uuid.UUID
    name: str
    email: str | None
    position_title: str | None
    # At work, so a step can be assigned to them (HRP-809); anyone listed
    # can be named in an access rule or made the owner.
    assignable: bool


class ContainerAccessUpdate(BaseModel):
    visibility: Visibility
    rules: list[AccessRuleRef] = Field(default_factory=list, max_length=200)


class StepCreate(BaseModel):
    # HRP-1280: trimmed, and a blank phase is none, as for the goal.
    _phase = field_validator("phase", mode="before")(_blank_to_none)

    title: Title
    description: str | None = Field(default=None, max_length=TEXT_MAX)
    phase: str | None = Field(default=None, max_length=PHASE_MAX)
    # HRP-1281: a step typed in with an area is a hand pick.
    subject_area: SubjectArea | None = None
    responsibility: Responsibility = "none"
    reversibility: Reversibility | None = None
    hours_per_run: HoursPerRun | None = None
    runs_per_year: RunsPerYear | None = None
    output_type: OutputType = "draft"
    gap_label: GapLabel | None = None
    notes: str | None = Field(default=None, max_length=TEXT_MAX)
    # HRP-944: omitted means «not classified yet»; an empty list is the
    # company's word that the step needs no capability.
    primitive_codes: list[str] | None = Field(default=None, max_length=20)


class StepUpdate(BaseModel):
    _reject_null = field_validator(
        "title",
        "responsibility",
        "output_type",
        "executor_employee_ids",
        "by_code",
        mode="before",
    )(_not_null)
    _phase = field_validator("phase", mode="before")(_blank_to_none)
    _code_name = field_validator("code_name", mode="before")(_blank_to_none)
    _code_name_line = field_validator("code_name")(_single_line)

    # ponytail: the single executor of 2.6.1 and earlier, for a client on the
    # old contract during the deploy (a cached SPA, an API consumer) - read
    # as the whole set, ``null`` as nobody, unless the body names the list.
    # Without it the old field is dropped and the PATCH answers 200 having
    # done nothing. TODO(2.7): remove with the column (HRP-1197).
    @model_validator(mode="before")
    @classmethod
    def _legacy_executor(cls, data: Any) -> Any:
        if isinstance(data, dict) and "executor_employee_id" in data:
            data = dict(data)
            one = data.pop("executor_employee_id")
            data.setdefault("executor_employee_ids", [] if one is None else [one])
        return data

    title: Title | None = None
    description: str | None = Field(default=None, max_length=TEXT_MAX)
    # HRP-1280: ``null`` or a blank one clears it.
    phase: str | None = Field(default=None, max_length=PHASE_MAX)
    # HRP-1281: one of the list; ``null`` - any department. Either is a
    # hand pick a re-run of the step keeps.
    subject_area: SubjectArea | None = None
    responsibility: Responsibility | None = None
    reversibility: Reversibility | None = None
    hours_per_run: HoursPerRun | None = None
    runs_per_year: RunsPerYear | None = None
    output_type: OutputType | None = None
    gap_label: GapLabel | None = None
    notes: str | None = Field(default=None, max_length=TEXT_MAX)
    # HRP-1197: everyone who does the step, the whole set - ``[]`` clears it.
    # A person added must be an active employee of the tenant (HRP-809); one
    # kept stays whatever their status.
    executor_employee_ids: list[uuid.UUID] | None = Field(
        default=None, max_length=MAX_STEP_EXECUTORS
    )
    # HRP-809: an active employee of the tenant; ``null`` clears it.
    accountable_employee_id: uuid.UUID | None = None
    # ``null`` clears each: the default share (HRP-861), the computed mode
    # and pack (HRP-863), the tenant's rate (HRP-868).
    review_human_share: ReviewHumanShare | None = None
    manual_mode: AutomationMode | None = None
    # HRP-911: the pack by id - two packs may share a code.
    manual_pack_id: uuid.UUID | None = None
    # HRP-1291: an active bot of the tenant whose AI role is the step's;
    # ``null`` - no bot on the step (HRP-1325). A bot of another role comes
    # with ``manual_pack_id`` in the same request. Naming a role by hand
    # takes off a bot of another role, unless the same request names a bot
    # of the new role.
    manual_agent_id: uuid.UUID | None = None
    # HRP-1324: code does the step; ``false`` makes it an AI step again -
    # with ``manual_agent_id: null`` where its code bot stands. ``code_name``
    # is only the code's name ("Python"); ``null`` or a blank one clears it.
    by_code: bool | None = None
    code_name: str | None = Field(default=None, max_length=CODE_NAME_MAX)
    hourly_rate: StepHourlyRate | None = None


class StepCapability(BaseModel):
    """One capability link with its provenance (HRP-776): the model's
    confidence and the fragment of the description it quoted, and whether
    the company confirmed it. ``confidence`` is null for a code the company
    set by hand or one written before the model reported confidence."""

    code: str
    confidence: float | None
    quote: str | None
    confirmed: bool


class StepRead(BaseModel):
    id: uuid.UUID
    container_id: uuid.UUID
    position: int
    title: str
    description: str | None
    phase: str | None
    subject_area: str | None
    responsibility: Responsibility
    reversibility: Reversibility | None
    hours_per_run: float | None
    runs_per_year: int | None
    output_type: OutputType
    state: StepState
    gap_label: GapLabel | None
    notes: str | None
    # HRP-1197: earliest named first; the people of one save in a stable
    # order of their own (the screens sort by name).
    executor_employee_ids: list[uuid.UUID]
    accountable_employee_id: uuid.UUID | None
    review_human_share: int | None
    manual_mode: AutomationMode | None
    manual_pack_id: uuid.UUID | None
    manual_agent_id: uuid.UUID | None
    by_code: bool
    code_name: str | None
    hourly_rate: float | None
    primitive_codes: list[str]
    capabilities: list[StepCapability]
    created_at: datetime
    updated_at: datetime


class StepOrder(BaseModel):
    step_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


class StepPrimitivesUpdate(BaseModel):
    codes: list[str] = Field(max_length=20)


# --- AI decomposition (HRP-755) ----------------------------------------------

SessionStatus = Literal["pending", "running", "ready", "error", "applied", "cancelled"]


class DecomposedStep(BaseModel):
    """One step as the model returns it. Lenient where the catalog is:
    ``primitives`` are filtered against the catalog by the worker, so an
    invented code costs one code, not the whole paid answer."""

    @field_validator("phase", mode="before")
    @classmethod
    def _phase(cls, value: Any) -> Any:
        # Cut, not refused: an over-long stage name costs its tail, not the
        # paid answer the way a hand-typed one is refused.
        value = _blank_to_none(value)
        return value[:PHASE_MAX].rstrip() if isinstance(value, str) else value

    @field_validator("by_code", mode="before")
    @classmethod
    def _by_code(cls, value: Any) -> bool:
        # HRP-1383: anything but a plain yes is no code.
        return str(value).strip().lower() == "true"

    @field_validator("code_name", mode="before")
    @classmethod
    def _code_name(cls, value: Any) -> str | None:
        # HRP-1383: put on one line and cut where a hand-typed name is
        # refused - it is only a label. Invisible characters (Cf) would show
        # as an empty name, and Postgres stores no lone surrogate (Cs).
        if not isinstance(value, str):
            return None
        line = "".join(
            " " if _breaks_line(c) else c
            for c in value
            if unicodedata.category(c) not in ("Cf", "Cs")
        )
        return " ".join(line.split())[:CODE_NAME_MAX].rstrip() or None

    @model_validator(mode="after")
    def _name_only_of_code(self) -> DecomposedStep:
        if not self.by_code:
            self.code_name = None
        return self

    title: Title
    description: str | None = None
    # HRP-1280: the stage of the process, from the same call.
    phase: str | None = None
    primitives: list[str] = Field(default_factory=list)
    responsibility: Responsibility = "none"
    reversibility: Reversibility | None = None
    # W6: the model's estimate of the step's yearly hours, as two numbers.
    # Unbounded here on purpose: a number out of range is dropped by the
    # worker's ``_normalise`` (the step shows "hours not set"; HRP-1327:
    # positive hours under the minimum become the minimum, and the drops
    # are counted in the payload), not a validation failure that retries
    # the whole paid answer.
    hours_per_run: float | None = None
    runs_per_year: float | None = None
    output_type: OutputType = "draft"
    # HRP-1383: the description says code does the step, and the code's name
    # where it gives one. Stored on the step as they are; whether code does
    # the step is ``coverage.compute``'s to say (it needs an AI role).
    by_code: bool = False
    code_name: str | None = None


class DecompositionSchema(BaseModel):
    steps: list[DecomposedStep] = Field(max_length=60)


class Evidence(BaseModel):
    """Why a code is on a step (HRP-776): a verbatim fragment of the
    description and the model's confidence 0..1. Lenient on the quote's
    length - the worker truncates."""

    code: str
    quote: str = ""
    confidence: float = Field(ge=0, le=1)


class StepClassification(BaseModel):
    """The second pass (HRP-775): what the model says about one fixed step.
    Title, description and the scales stay as the first pass wrote them."""

    @field_validator("subject_area", mode="before")
    @classmethod
    def _subject_area(cls, value: Any) -> Any:
        # HRP-1281: lenient like the codes - a key off the list or empty
        # costs the step its area, not the paid answer; one written in
        # another case or as words ("Customer support") is still the key.
        if not isinstance(value, str):
            return None
        key = "_".join(value.lower().replace("-", " ").split())
        return key if key in SUBJECT_AREAS else None

    primitives: list[str] = Field(default_factory=list)
    responsibility: Responsibility = "none"
    output_type: OutputType = "draft"
    # HRP-1281: the business function whose department does the step;
    # null - any department could.
    subject_area: SubjectArea | None = None
    # Required, not defaulted: the few-shot answers carry no evidence, and
    # an optional key let a model that copied them pass validation with
    # every confidence NULL - no chip ever tentative, no quote anywhere.
    # Absent, the answer fails validation and is retried like a parse error.
    evidence: list[Evidence]


def classification_schema(count: int) -> type[BaseModel]:
    """One entry per fixed step, no more, no less: a count mismatch fails
    validation, which the retry loop treats as a parse error and retries
    rather than pairing codes with the wrong steps."""
    return create_model(
        "ClassificationSchema",
        steps=(list[StepClassification], Field(min_length=count, max_length=count)),
    )


class ReclassifyRequest(BaseModel):
    comment: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class SessionCreate(BaseModel):
    container_id: uuid.UUID


class SessionApply(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=100)


class SessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    # ``params`` is the run's own bookkeeping; the price pinned for the
    # charge and the tokens the run spent (HRP-950) are ours, not something
    # a reader of a breakdown is shown.
    @field_validator("params", mode="after")
    @classmethod
    def _without_cost(cls, params: dict) -> dict:
        return {k: v for k, v in params.items() if k not in ("cost", "tokens")}

    id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    container_id: uuid.UUID
    params: dict
    payload: dict | None
    status: SessionStatus
    # ``splitting`` / ``classifying`` while running (HRP-775), else null.
    phase: str | None = None
    error_code: str | None
    error_message: str | None
    prompt_version: str
    llm_model: str | None
    celery_task_id: str | None
    applied_result: dict | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class ApplyResult(BaseModel):
    created_steps: list[uuid.UUID]
    idempotency_key: str
    # HRP-1234: the process the steps went to, for a client that is on
    # another page when the answer comes. Absent from a replay of a session
    # applied before it was added.
    container_id: uuid.UUID | None = None


# --- Coverage (HRP-758) ------------------------------------------------------

Verdict = Literal["agent", "human", "gap", "out_of_scope", "unclassified"]
# ``assigned`` (HRP-809): named on the step by the company, whatever the
# match says. HRP-913: a match is always ``assessed`` - a code only expected
# by the grade of the position matches nobody. HRP-1281: ``developable`` -
# of the step's subject area, assessed at or below the passing score or on
# part of its capabilities; listed on a gap, never its doer.
HumanLabel = Literal["assessed", "assigned", "developable"]
# W6 (§5.3): how well an agent does the step - the weakest capability's
# verdict. Same four values as ``Primitive.ai_verdict``.
Quality = Literal["no", "draft", "strong", "better_than_human"]


class GapHireNeed(BaseModel):
    id: uuid.UUID
    vacancy_id: uuid.UUID | None
    label: GapLabel
    # HRP-801: the need's own talent card - "look inside first" opens one
    # instead of a vacancy (QA 12.11) - else the vacancy's talent-market
    # twin while it still exists, read live, so a twin posted later from a
    # fallback draft is followed too.
    talent_card_id: uuid.UUID | None = None


class CoverageAgent(BaseModel):
    pack_id: uuid.UUID | None
    pack_code: str | None
    # HRP-863: the company named this pack on the step; ``pack_code`` is the
    # effective one either way.
    pack_manual: bool = False
    # HRP-1325: the bot the company put on the step, and nobody else.
    agent_id: uuid.UUID | None
    agent_name: str | None
    # HRP-1291: the bot was put on this step by hand (``manual_agent_id``) -
    # since HRP-1325 every bot of a step is.
    agent_manual: bool = False
    # HRP-1324: the bot's category in the registry; None without a bot.
    agent_category: AgentCategory | None = None
    # HRP-1295: the bot has an active run report key - for every reader,
    # who sees no registry (``AgentRead.run_key`` is the managers').
    reporting: bool = False


# HRP-1295: how a reported run ended (``work.models.RUN_STATUSES``).
RunStatus = Literal["done", "handed_over", "escalated", "failed"]


class CoverageRuns(BaseModel):
    """HRP-1295: what the bots reported of a step - the last 30 days by
    ``finished_at``, against the plan for as long."""

    # Every status summed.
    count_30d: int
    # ``runs_per_year * 30 / 365``; None while the step has no runs a year.
    plan_30d: float | None
    # All four statuses, zeros included.
    by_status_30d: dict[RunStatus, int]
    # The last ``finished_at`` ever.
    last_at: datetime
    # The bots that reported in 30 days, by name, when they are not just
    # the step's bot; [] otherwise.
    reported_by: list[str]
    # The step's bot has a key and nothing came for 7 days.
    silent: bool


class CoverageFact(BaseModel):
    """HRP-1295: the hours the AI steps took off people in the last 30 days
    by their reports - ``(done + handed_over) x hours_per_run x share`` -
    against the plan of the same steps."""

    freed: float
    plan_freed: float
    # AI steps that reported in 30 days, of all of them.
    steps_reporting: int
    ai_steps: int


class CoverageBot(BaseModel):
    """HRP-1291: an active bot of the tenant with an AI role - the menu of
    the step's bot, and what a step's ``fitting_bot_ids`` point at. Names
    are no personal data: every reader gets them."""

    agent_id: uuid.UUID
    name: str
    pack_id: uuid.UUID
    # HRP-1325: the role's code, for its name next to a bot offered to a step
    # that has no role yet.
    pack_code: str | None = None


class CoverageGround(BaseModel):
    """HRP-871: one competence of the matched person behind the step's
    capabilities - confirmed by the latest scored assessment (``percent``
    above ``passing_score``) or only expected by the grade matrix of their
    position (no score yet). HRP-1281: or ``below`` - at the passing score or
    under it (HRP-1419), it confirms nothing; ``assessment_id`` names the
    assessment the percent comes from, where a development plan for it
    starts."""

    competence_id: uuid.UUID
    title: str
    state: Literal["assessed", "below", "expected"]
    percent: int | None
    # HRP-1419: the bar the percent was held against - the one stored on that
    # assessment, or the default; None where nothing is scored.
    passing_score: int | None
    assessment_id: uuid.UUID | None = None
    # The step's capabilities this competence covers.
    codes: list[str]


class CoverageHuman(BaseModel):
    employee_id: uuid.UUID
    name: str
    # The matching is by capability, not by role; the title lets the
    # reader see when a product manager covers a controller's sign-off.
    position: str | None
    # HRP-959: an assigned person stays on the step when they go on leave or
    # leave the company; the row labels the status. A match is always active.
    status: str = "active"
    label: HumanLabel
    # The step's cognitive codes the person does not hold; only an assigned
    # executor can have any.
    missing_codes: list[str]
    # HRP-871: what the match stands on, each with the passing score its
    # percent was held against. Empty for an assigned executor: the company
    # named them, nothing matched.
    grounds: list[CoverageGround] = []
    # HRP-913, a candidate of the match only: the mean assessed percent
    # behind the step's capabilities; the steps assigned to the person in
    # every process not archived, and the steps of this one matched to them
    # alone.
    score: int | None = None
    load_assigned: int | None = None
    load_matched: int | None = None


class CoveragePerson(BaseModel):
    employee_id: uuid.UUID
    name: str
    position: str | None
    status: str = "active"


SkillStatus = Literal["none", "generating", "ready", "failed"]


# W6 (§5.10): which open item the row is - nobody covers it, or an agent
# could and nobody has automated it yet; HRP-1198: or people do it and
# nobody is assigned - any step of people's hours included (HRP-1280).
GapKind = Literal["no_owner", "not_automated_yet", "unassigned"]
# HRP-1396: the three lanes of the process screen - AI does the step, AI
# drafts and a person checks, people do it. A step is drawn in the lane of its
# mode (``coverage.lane_of``), its hours count in ``coverage.hours_lane_of``.
Lane = Literal["ai", "review", "people"]
# HRP-1280: the four To finish items - put people on their steps, name who
# checks or answers, connect the company's bots, create the bot instructions.
# The keys of ``coverage_summary["open"]``, and of a row's ``open_items``.
TodoKey = Literal["people", "checkers", "bots", "instructions"]


class CoverageStep(BaseModel):
    step_id: uuid.UUID
    position: int
    title: str
    # HRP-1196: the step's own description, as on the Steps tab.
    description: str | None = None
    # HRP-1280: the stage the screen groups the step under; None on a
    # breakdown made before phases.
    phase: str | None = None
    # HRP-1281: the business function the step's people come from; None -
    # any department.
    subject_area: str | None = None
    state: StepState
    codes: list[str]
    required_codes: list[str]
    in_scope: bool
    mode: AutomationMode | None
    # HRP-863: ``mode`` is the company's override, not the computed one.
    mode_manual: bool = False
    # None for a step out of scope, which has no cognitive capability.
    quality: Quality | None
    verdict: Verdict
    agent: CoverageAgent | None
    # HRP-1325: the company's bots that could be put on the step - ids of
    # ``CoverageRead.bots``, in its order: the bots of its AI role (HRP-1408),
    # on a step with no role the ones that hold its codes. Offered while none
    # stands on it and no person is named to do it; [] otherwise.
    fitting_bot_ids: list[uuid.UUID] = []
    # The assigned executor first among ``executors``, or the person the
    # match found when it found one; ``human_backup`` - the match behind an
    # agent.
    human: CoverageHuman | None
    human_backup: bool
    # HRP-913: the first CANDIDATES_SHOWN the match found, in the executor
    # picker's order, and how many it found; empty on a step people are
    # assigned to.
    candidates: list[CoverageHuman] = []
    candidates_count: int = 0
    # HRP-1281: on a gap only - people of the step's subject area assessed
    # at or below the passing score or on part of it, highest score first:
    # the first CANDIDATES_SHOWN, and how many. They do not close the step.
    developable: list[CoverageHuman] = []
    developable_count: int = 0
    # HRP-1197: everyone the company named to do the step, by name.
    executors: list[CoverageHuman] = []
    # HRP-809: who checks and signs the step, and whether the step asks for
    # one - an agent's draft or review, or a responsibility someone bears.
    accountable: CoveragePerson | None
    needs_accountable: bool
    gap_label: GapLabel | None
    # hours_per_run x runs_per_year; null when either is not set.
    hours_per_year: float | None
    # The newest hire need of this step that still points at a vacancy or a
    # talent card, so the row links to it instead of offering the handoff a
    # second time.
    hire_need: GapHireNeed | None
    skill_status: SkillStatus
    # HRP-1363: the step's skill in the library, where this reader may open
    # it; there from the first instruction on, whatever ``skill_status`` says.
    bot_skill_id: uuid.UUID | None = None
    # HRP-776: the verdict is preliminary while the step is not accepted or
    # rests on a code the model was unsure of and nobody confirmed.
    tentative: bool
    # HRP-861: percent of the step's hours its checker keeps - the step's own
    # or the default; null outside the review bucket.
    review_human_share: int | None
    # HRP-1206: the open item the row is, None when it is none - To finish
    # counts it off the coverage the page loads anyway.
    todo: GapKind | None = None
    # HRP-1295: None - no bot ever reported a run of the step.
    runs: CoverageRuns | None = None
    # HRP-1323: the step still asks for its bot instruction - an AI step
    # without a ready one, unless its own bot reported a run in 30 days.
    needs_instruction: bool = False
    # HRP-1324: the step's flag and the code's name as stored, and whether
    # code does the step - an AI step with the flag or with a bot of the
    # category ``code``: no bot instruction, no bot to put on it.
    by_code: bool = False
    code_name: str | None = None
    code_does: bool = False
    # HRP-1396: what the screen reads of the step instead of working it out
    # again. ``lane`` - the lane it is drawn in; None for a step nobody
    # classified. ``hours_lane`` (HRP-1416) - the lane its hours count in: the
    # same one, but people's while no AI role takes a step of an AI lane; None
    # for a step nobody classified, which is in no bucket. ``open_items`` - the
    # To finish items still open on it, in the order the next action is picked;
    # not the older ``todo``, which is one of three groups. ``ai_step`` - AI
    # does the step: an AI role takes it, nobody is named to do it and its
    # mode lets an agent produce the work - a step code does included
    # (``code_does``).
    # ``hours.fact_30d.ai_steps`` is not the number of these rows: it counts
    # the AI steps somebody can report for (``coverage.fact_of``).
    # ``awaits_role`` (HRP-1417) - put in an AI lane by hand, with nobody named
    # to do it and no AI role or bot of the company's choice yet; ``agent`` may
    # still hold a role found by the step's codes.
    lane: Lane | None
    hours_lane: Lane | None
    open_items: list[TodoKey]
    ai_step: bool
    awaits_role: bool


class CoverageShares(BaseModel):
    moves: float
    to_review: float
    stays: float


class CoverageHours(BaseModel):
    """Yearly hours of the steps that carry an estimate, by bucket (W6;
    ``coverage.bucket_of`` - people's are a step out of scope, HRP-1280, and
    one AI would do while no AI role takes it, HRP-1416).
    ``unestimated`` counts the steps of a bucket without one - they are in
    no figure and no share. A step nobody classified is in neither."""

    total: float
    moves: float
    to_review: float
    stays: float
    unestimated: int
    # HRP-861: ``to_review`` is the bucket before an agent drafts the work;
    # this is what its checkers keep after. ``freed`` is ``moves`` plus the
    # difference between the two.
    to_review_after: float
    freed: float
    # HRP-862: the hours of the steps an agent the tenant registered does
    # today - part of ``total``, not a bucket of its own.
    automated: float
    # HRP-1295: None while no AI step reported a run in 30 days. Not in the
    # list's summary (``coverage.summary_of``).
    fact_30d: CoverageFact | None = None


class CoverageMoney(BaseModel):
    """HRP-868: the yearly money of the estimated steps, the same set as
    ``CoverageHours`` and in the tenant's currency - a sum over the steps,
    each at its own rate or the tenant's. ``unpriced`` counts the estimated
    steps with neither: they are in no figure here."""

    total: float
    moves: float
    to_review: float
    to_review_after: float
    stays: float
    freed: float
    unpriced: int


class CoverageQuality(BaseModel):
    """How many in-scope steps sit at each quality (§5.3)."""

    no: int
    draft: int
    strong: int
    better_than_human: int


class CoverageRead(BaseModel):
    container_id: uuid.UUID
    status: ContainerStatus
    mapping_pending: bool
    candidate_step_ids: list[uuid.UUID]
    # Percentages of ``hours`` by bucket; None on a breakdown of fewer than
    # four steps in a bucket, or while no estimated hours are AI's or to
    # review (HRP-1416: a step no AI role takes has none there).
    shares: CoverageShares | None
    hours: CoverageHours
    quality: CoverageQuality
    # The tenant's own hourly rate, for the ROI in money; None until it is
    # set, and then the screen shows hours only (§5.2).
    hourly_rate: float | None
    hourly_rate_currency: str | None
    # HRP-868: null while no estimated step has a rate - hours only, then.
    money: CoverageMoney | None
    # HRP-861: the share a reviewed step falls back to, for the editor's hint.
    review_human_share_default: int
    steps: list[CoverageStep]
    # HRP-1291: by name; the panel offers those of the step's role.
    bots: list[CoverageBot] = []


class GapRead(BaseModel):
    step_id: uuid.UUID
    position: int
    title: str
    kind: GapKind
    mode: AutomationMode | None
    # Only a ``no_owner`` row is routed to hiring; the other kind has none.
    gap_label: GapLabel | None
    required_codes: list[str]
    # Every code of the step, boundary ones included: what an agent named
    # on the row must cover to be matched to it (HRP-1199).
    codes: list[str]
    # The agent type that covers a ``not_automated_yet`` row, so the screen
    # can register the agent the company already uses for it.
    agent: CoverageAgent | None
    skill_status: SkillStatus
    # The newest hire need that still points at a vacancy or a card, if any.
    hire_need: GapHireNeed | None
    # HRP-1198: on an ``unassigned`` row, the person the match found - None
    # where nobody matched for this reader (HR scope, as on the coverage),
    # or where several did (HRP-913): they are ``candidates``.
    human: CoverageHuman | None = None
    candidates: list[CoverageHuman] = []
    candidates_count: int = 0


# --- Hire needs (HRP-759) ----------------------------------------------------


class HireNeedCreate(BaseModel):
    step_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    label: GapLabel = "hire"
    title: Title | None = None
    division_id: uuid.UUID | None = None
    # W6 (§5.9): search inside the company first, or go straight outside.
    # Passed through to the draft vacancy, which owns the switch.
    internal_search_allowed: bool = True


class HireNeedRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    container_id: uuid.UUID
    vacancy_id: uuid.UUID | None
    step_ids: list[uuid.UUID]
    label: GapLabel
    created_by_id: uuid.UUID | None
    created_at: datetime
    # HRP-801: the talent card "look inside first" opened, with
    # ``vacancy_id`` None; None when the need fell back to a draft vacancy.
    talent_card_id: uuid.UUID | None = None


class HireNeedOrigin(BaseModel):
    """HRP-801 (QA 23.10): the process or project a vacancy, or its talent
    card, was opened from. ``can_open`` - the reader may open its coverage;
    otherwise the title is shown as text."""

    container_id: uuid.UUID
    type: ContainerType
    title: str
    can_open: bool


# --- Step skills (HRP-760) ---------------------------------------------------


class GeneratedSkillSchema(BaseModel):
    """What the model returns: the frontmatter fields and the filled
    skeleton. Lenient on length - the renderer slugs and truncates."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=4000)
    body: str = Field(min_length=20)


class SkillRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    step_id: uuid.UUID
    pack_id: uuid.UUID | None
    status: Literal["generating", "ready", "failed"]
    skill_name: str | None
    content: str | None
    # HRP-1363: the text is a version of the step's skill in the library, so
    # the next one leaves it in the history - for every reader of the process,
    # as the text is. Only the read of the skill says it.
    in_library: bool = False
    error_code: str | None
    error_message: str | None
    prompt_version: str | None
    llm_model: str | None
    generated_by_id: uuid.UUID | None
    generated_at: datetime | None
    catalog_version: str
    created_at: datetime
    updated_at: datetime


# --- Run reports (HRP-1295) --------------------------------------------------


class RunReport(BaseModel):
    """One element of ``POST /api/v1/runs``. Counts only: any field for a
    person or for the content the bot processed is refused (422) - the
    report has none, and will not grow one."""

    model_config = ConfigDict(extra="forbid")

    step_id: uuid.UUID
    status: RunStatus
    # How many runs of the step this report covers - the unit of the
    # step's ``runs_per_year``.
    count: int = Field(1, ge=1, le=RUN_COUNT_MAX)
    # Now when absent; a naive time is UTC.
    finished_at: datetime | None = None
    # The runner's own id of the run; the same one again is not counted.
    ref: str | None = Field(None, max_length=RUN_REF_MAX)


class RunReportBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runs: list[RunReport] = Field(min_length=1, max_length=100)


class RunReportResult(BaseModel):
    accepted: int
    # Runs whose ``ref`` this bot already reported for the step.
    duplicates: int
