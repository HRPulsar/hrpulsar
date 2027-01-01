"""Who may write an assessment or a development plan (HRP-638).

Reading was fenced long ago: the list and detail routes resolve
``get_visible_employee_ids`` and the service trims the payload row by row.
The mutating routes never asked. ``require_role("admin", "manager")``
answers "may you be on the assessment surface at all"; the assessee
arrives either in the request body or behind a path id that nobody
resolved back to an employee, so a division head could open, edit,
calibrate and re-plan anyone in the workspace — a neighbouring
department, or their own boss.

Same fence as ``app.core.access_scope``: admin / hr / platform_admin keep
the whole tenant, everyone else may only touch a row whose assessee sits
inside ``get_visible_employee_ids`` — their own employee record plus the
subtree they manage.

Written as request dependencies rather than an extra service argument
(the shape HRP-629 settled on for hiring). The mutating services here are
reached from this router and nowhere else, and a guard standing next to
``require_role`` in the signature is checkable: ``test_assessment_scope``
walks the route table and fails on a mutating assessment/PDP route that
carries none. That is the enforcement the "no default argument" rule was
after — a forgotten call site cannot go unnoticed.

Nested resources — plan items, item materials, participants, external
reviewers — are fenced through their parent. The parent's assessee is the
only owner they have, and each service already refuses a child whose
parent id does not match the path.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from fastapi import Depends, status
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access_scope import (
    ADMIN_ROLE_CODES,
    assert_authored,
    get_visible_employee_ids,
    reads_section,
)
from app.core.errors import AppError
from app.core.sections import matrix_levels
from app.database import get_db
from app.modules.assessment.models import (
    CPA,
    PDP,
    Assessment,
    AssessmentGroup,
    AssessmentStatus,
)
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.employee.models import Employee

# Statuses where the detailed results are visible. ``cancelled`` is gated
# separately in ``service.get_detailed_results`` because it only qualifies
# when the assessment was cancelled out of ``on_review`` - pre-review
# cancellations have no aggregated results.
DETAILED_RESULTS_STATUSES = ("on_review", "done", "cancelled")


# --- What a caller may do with one assessment (HRP-1226) ---


@dataclass(frozen=True, slots=True)
class AssessmentViewer:
    """The caller, as the rule below needs them."""

    user_id: uuid.UUID
    #: Reads the section's list (``runs_assessments``).
    reads: bool
    #: Holds ``manage`` on the section.
    manages: bool
    #: ``get_visible_employee_ids``: ``None`` = no restriction.
    visible: set[uuid.UUID] | None


class AssessmentFacts(NamedTuple):
    """The assessment, as the rule below needs it. The field order is the
    column order of ``assessment_facts_stmt``."""

    id: uuid.UUID
    employee_id: uuid.UUID
    assessee_user_id: uuid.UUID | None
    initiator_id: uuid.UUID
    status_code: str | None


@dataclass(frozen=True, slots=True)
class AssessmentAccess:
    #: The caller's own assessment, started by somebody else: read-only,
    #: results once done, never the detailed ones.
    restricted: bool
    results: bool
    detailed_results: bool
    manage: bool


def is_own_assessment(assessee_user_id: uuid.UUID | None, user_id: uuid.UUID) -> bool:
    """By the assessee's account, not by a ``self`` participant row."""
    return assessee_user_id is not None and assessee_user_id == user_id


def assessment_access(
    viewer: AssessmentViewer, facts: AssessmentFacts
) -> AssessmentAccess:
    """The one rule for results and writes on a single assessment; the
    client reads its answer off ``AssessmentRead`` and derives nothing.

    HRP-243 wrote it for employee-only callers and let through everyone who
    reads the section, so an admin, hr or manager saw the preliminary
    results of their own assessment and edited it (HRP-1226).
    """
    author = facts.initiator_id == viewer.user_id
    restricted = is_own_assessment(facts.assessee_user_id, viewer.user_id) and not (
        author and viewer.reads
    )
    in_scope = viewer.visible is None or facts.employee_id in viewer.visible
    return AssessmentAccess(
        restricted=restricted,
        results=facts.status_code == "done" if restricted else viewer.reads,
        detailed_results=(
            viewer.reads
            and in_scope
            and not restricted
            and facts.status_code in DETAILED_RESULTS_STATUSES
        ),
        manage=viewer.manages and in_scope and not restricted,
    )


def assessment_facts(a: Assessment) -> AssessmentFacts:
    """From a loaded row; ``employee`` and ``status`` must be loaded."""
    return AssessmentFacts(
        id=a.id,
        employee_id=a.employee_id,
        assessee_user_id=a.employee.user_id if a.employee else None,
        initiator_id=a.initiator_id,
        status_code=a.status.code if a.status else None,
    )


def assessment_facts_stmt(tenant_id: uuid.UUID) -> Select:
    """The same facts as columns, for callers that hold no loaded row."""
    return (
        select(
            Assessment.id,
            Assessment.employee_id,
            Employee.user_id,
            Assessment.initiator_id,
            AssessmentStatus.code,
        )
        .join(Employee, Employee.id == Assessment.employee_id)
        .join(AssessmentStatus, AssessmentStatus.id == Assessment.status_id)
        .where(Assessment.tenant_id == tenant_id)
    )


def restricted_to(viewer: AssessmentViewer | None, a: Assessment) -> bool:
    """``AssessmentAccess.restricted`` for a loaded row; an internal call
    (no viewer) is never restricted."""
    return (
        viewer is not None and assessment_access(viewer, assessment_facts(a)).restricted
    )


def withheld_from(viewer: AssessmentViewer | None, facts: AssessmentFacts) -> bool:
    """The scores of the caller's own assessment, started by somebody else
    and not done yet: what a report over many assessments leaves out."""
    if viewer is None:
        return False
    access = assessment_access(viewer, facts)
    return access.restricted and not access.results


def _refuse() -> None:
    raise AppError(
        "outside_division_scope",
        status.HTTP_403_FORBIDDEN,
        detail_extra={},
        detail_code_key="error_code",
    )


async def assert_assessee_in_scope(
    db: AsyncSession,
    current_user: User,
    employee_id: uuid.UUID,
) -> None:
    """403 unless ``current_user`` may write for this assessee.

    For the two routes that carry the assessee in the body — ``POST
    /assessments`` and ``POST /pdp`` — where a dependency would have to
    parse the body a second time to see it.
    """
    visible = await get_visible_employee_ids(db, current_user)
    if visible is None or employee_id in visible:
        return
    _refuse()


async def assert_assessees_in_scope(
    db: AsyncSession,
    current_user: User,
    employee_ids: Iterable[uuid.UUID],
) -> None:
    """403 unless every named assessee is inside the caller's subtree.

    ``POST /assessment-groups`` names its assessees in the body, exactly
    like ``POST /assessments``, and creates one assessment per name. All
    or nothing: silently dropping the names the caller may not touch
    would report a mass assessment it did not create.
    """
    visible = await get_visible_employee_ids(db, current_user)
    if visible is None or set(employee_ids) <= visible:
        return
    _refuse()


async def _assert_owner_visible(
    db: AsyncSession,
    visible: set[uuid.UUID] | None,
    stmt: Select,
) -> None:
    """403 unless ``stmt`` resolves to an assessee the caller may write.

    A row that does not exist is refused rather than reported missing —
    telling a division head that assessment X exists but is not theirs is
    itself a leak, and it is the rule HRP-629 already applies to hiring.
    """
    if visible is None:
        return
    employee_id = await db.scalar(stmt)
    if employee_id is None or employee_id not in visible:
        _refuse()


async def _load_facts(
    db: AsyncSession, tenant_id: uuid.UUID, assessment_id: uuid.UUID
) -> AssessmentFacts | None:
    row = (
        await db.execute(
            assessment_facts_stmt(tenant_id).where(Assessment.id == assessment_id)
        )
    ).first()
    return AssessmentFacts(*row) if row else None


async def _facts_in_scope(
    db: AsyncSession,
    current_user: User,
    viewer: AssessmentViewer,
    assessment_id: uuid.UUID,
) -> AssessmentFacts | None:
    """The assessment's facts, or 403 as ``_assert_owner_visible`` answers.
    ``None`` = no such row, which only an unrestricted caller is told."""
    facts = await _load_facts(db, current_user.tenant_id, assessment_id)
    if viewer.visible is not None and (
        facts is None or facts.employee_id not in viewer.visible
    ):
        _refuse()
    return facts


async def assert_assessment_in_scope(
    db: AsyncSession,
    current_user: User,
    assessment_id: uuid.UUID,
) -> None:
    """403 unless ``current_user`` may act on this assessment's results;
    404 when an unrestricted caller names no assessment of their tenant.

    For callers outside this router - ``POST /ai/suggest-pdp`` drafts a
    development plan for the assessment's assessee and spends tenant
    credits doing it. The draft names the weak and strong competences, so
    whoever may not see the results may not have it either (HRP-1226), and
    ``/ai`` sits outside the section's gate, so ``none`` is asked here.
    """
    viewer = await assessment_viewer(
        db, current_user, await get_visible_employee_ids(db, current_user)
    )
    facts = await _facts_in_scope(db, current_user, viewer, assessment_id)
    if facts is None:
        raise AppError("assessment_not_found", status.HTTP_404_NOT_FOUND)
    closed = (await matrix_levels(db, current_user))["assessments"] == "none"
    if closed or not assessment_access(viewer, facts).results:
        raise AppError("auth_insufficient_permissions", status.HTTP_403_FORBIDDEN)


async def assessment_visible_ids(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> set[uuid.UUID] | None:
    """``None`` = no restriction. Shared so a route carrying two guards
    walks the division tree once, via FastAPI's per-request cache."""
    return await get_visible_employee_ids(db, current_user)


async def assessment_viewer(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    visible: set[uuid.UUID] | None = Depends(assessment_visible_ids),
) -> AssessmentViewer:
    """The caller for ``assessment_access``, resolved once per request."""
    level = (await matrix_levels(db, current_user))["assessments"]
    return AssessmentViewer(
        user_id=current_user.id,
        reads=await runs_assessments(db, current_user),
        manages=level == "manage",
        visible=visible,
    )


async def assessment_scope(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
) -> None:
    """The assessee is the caller's to write, and the assessment is not the
    caller's own started by somebody else (HRP-1226) - admin level included.
    A missing row passes here for the admin level: the service answers 404.
    """
    facts = await _facts_in_scope(db, current_user, viewer, assessment_id)
    if facts is not None and assessment_access(viewer, facts).restricted:
        raise AppError("own_assessment_read_only", status.HTTP_403_FORBIDDEN)


async def detailed_results_scope(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
) -> None:
    """403 on one's own assessment started by somebody else (HRP-1226). A
    missing or out-of-scope row stays the service's 404."""
    facts = await _load_facts(db, current_user.tenant_id, assessment_id)
    if facts is not None and assessment_access(viewer, facts).restricted:
        raise AppError("auth_insufficient_permissions", status.HTTP_403_FORBIDDEN)


async def assessment_group_scope(
    group_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    visible: set[uuid.UUID] | None = Depends(assessment_visible_ids),
) -> None:
    """A mass assessment is the caller's when every assessment in it is.

    An ``AssessmentGroup`` carries no assessee and no division, only an
    author. This applies HRP-638's own rule to the children, which do
    carry an assessee: without it a
    division head could name anybody in the create body and then drive
    those assessments through the group's lifecycle routes, which is the
    same write the per-assessment routes refuse.

    An empty group is refused as well — nobody's subtree owns it.

    HRP-640 (Vladimir, 29.09): below the admin level the group's own
    actions are its author's too, so a head does not rename, re-criteria
    or bulk-move a run HR started over their team. Each assessment in it
    still follows the assessee rule on its own routes.
    """
    if visible is None:
        return
    await assert_authored(
        db,
        current_user,
        AssessmentGroup.initiator_id,
        (AssessmentGroup.id == group_id)
        & (AssessmentGroup.tenant_id == current_user.tenant_id),
    )
    row = (
        await db.execute(
            select(
                func.count(Assessment.id),
                func.count(Assessment.id).filter(
                    Assessment.employee_id.notin_(visible)
                ),
            ).where(
                Assessment.group_id == group_id,
                Assessment.tenant_id == current_user.tenant_id,
            )
        )
    ).one()
    total, outside = row
    if not total or outside:
        _refuse()


async def cpa_scope(
    cpa_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """HRP-640: below the admin level a CPA round is its author's alone."""
    await assert_authored(
        db,
        current_user,
        CPA.author_id,
        (CPA.id == cpa_id) & (CPA.tenant_id == current_user.tenant_id),
    )


async def pdp_scope(
    pdp_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    visible: set[uuid.UUID] | None = Depends(assessment_visible_ids),
) -> None:
    await _assert_owner_visible(
        db,
        visible,
        select(PDP.employee_id).where(
            PDP.id == pdp_id,
            PDP.tenant_id == current_user.tenant_id,
        ),
    )


async def pdp_status_scope(
    pdp_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    visible: set[uuid.UUID] | None = Depends(assessment_visible_ids),
) -> None:
    """``pdp_scope`` plus the named reviewer.

    The status route is the one place a plan is legitimately driven by
    somebody outside the assessee's division: ``PDP.reviewer_id`` may
    point at any user, and the review step is exactly what they were
    named for. The implicit reviewer — the assessee's line manager, the
    head of their division or of one above it — passes the subtree check
    anyway.
    """
    if visible is None:
        return
    row = (
        await db.execute(
            select(PDP.employee_id, PDP.reviewer_id).where(
                PDP.id == pdp_id,
                PDP.tenant_id == current_user.tenant_id,
            )
        )
    ).first()
    if row is None:
        _refuse()
        return
    employee_id, reviewer_id = row
    if reviewer_id == current_user.id or employee_id in visible:
        return
    _refuse()


async def runs_plans(db: AsyncSession, user: User) -> bool:
    """Walks the full status graph of other people's plans: an admin-level
    role or ``manage`` on ``development`` (HRP-825). Used to be
    "admin-level or manager" - the level replaced the manager role, the
    admin tier stays: it keeps driving plans at ``view`` as in 2.5.4
    (Maxim, on QA 27.10). Who sees drafts is ``reads_plans``."""
    if any(r.code in ADMIN_ROLE_CODES for r in user.roles):
        return True
    return (await matrix_levels(db, user))["development"] == "manage"


async def reads_plans(db: AsyncSession, user: User) -> bool:
    """Sees other people's draft plans in the read scope: ``manage``, or
    ``view`` for admin, hr and manager (``reads_section``, QA 27.10)."""
    return await reads_section(db, user, "development")


async def runs_assessments(db: AsyncSession, user: User) -> bool:
    """Sees drafts and results of the assessments in the caller's read
    scope: ``manage`` on ``assessments``, or ``view`` for admin, hr and
    manager, read-only (``reads_section``; HRP-826, QA 27.10). Only reads
    ask this; writing asks ``manage`` on the route. Anyone else reads
    active assessments they take part in, without results. One's own
    assessment is the exception both ways: ``assessment_access``."""
    return await reads_section(db, user, "assessments")
