import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from types import EllipsisType
from typing import Any

from fastapi import status
from sqlalchemy import ColumnElement, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.access_scope import (
    ADMIN_ROLE_CODES,
    assert_division_write_scope,
    assert_employee_write_scope,
    assert_not_self_edit_via_employees,
    directory_show_grades,
    get_visible_employee_ids,
)
from app.core.errors import AppError
from app.core.s3 import get_presigned_url
from app.core.sections import matrix_levels

# Accepted cross-module coupling (review item [35]): this service reads other
# domains' MODELS only — identity (auth), org structure (company), positions,
# avatar files (storage), and the delete-dependency check over assessment /
# exam / talent_market rows. All model modules are leaves (they import only
# app.models), so these imports cannot cycle. Service-to-service imports
# remain forbidden; cross-domain writes go through events.
from app.modules.ai_workforce.service import ensure_not_an_owner
from app.modules.assessment.models import PDP, Assessment
from app.modules.auth.models import Invitation, Role, User, user_roles
from app.modules.auth.roles import BASELINE_ROLE_CODE, ensure_baseline_employee_role
from app.modules.auth.service import can_send_set_password_link
from app.modules.company.models import Division
from app.modules.employee.alerts import (
    ALERT_LABELS,
    ALERT_PRIORITY,
    FILTERABLE_ALERT_CODES,
    AlertCode,
    compute_employee_alerts_bulk_all,
    scan_employee_alerts,
)
from app.modules.employee.competence_overview import compute_competence_overview
from app.modules.employee.duration import compute_duration
from app.modules.employee.issues import (
    ISSUE_LABELS,
    ISSUE_PRIORITY,
    collect_issue_facts,
    issue_cohorts,
    issue_deadlines,
    issues_by_employee,
    sort_by_severity,
)
from app.modules.employee.models import (
    Compensation,
    Course,
    CourseCompetence,
    Education,
    Employee,
    EmployeeEvent,
    PreviousEmployment,
    WorkExperience,
    WorkExperienceCompetence,
)
from app.modules.employee.schemas import (
    CompensationCreate,
    CompensationUpdate,
    CourseCreate,
    CourseUpdate,
    EducationCreate,
    EducationUpdate,
    EmployeeCreate,
    EmployeeEventCreate,
    EmployeeUpdate,
    PreviousEmploymentCreate,
    PreviousEmploymentUpdate,
    WorkExperienceCreate,
    WorkExperienceUpdate,
)
from app.modules.exam.models import Exam
from app.modules.position.models import Position
from app.modules.storage.models import File
from app.modules.talent_market.models import TalentCandidate

logger = logging.getLogger(__name__)


def _coerce_filter_list(value: Any) -> list[Any] | None:
    """Normalize a query filter argument to a non-empty list (or None)."""
    if value is None:
        return None
    if isinstance(value, list):
        return value or None
    return [value]


def _alert_payload(code: AlertCode | None) -> dict | None:
    if code is None:
        return None
    return {"code": code, "label": ALERT_LABELS[code]}


# The two code families share one badge list in the UI, so they share one
# label map here. Keys cannot collide — the literals are disjoint.
_ALL_ISSUE_LABELS: dict[str, str] = dict(
    (*ALERT_LABELS.items(), *ISSUE_LABELS.items())
)


def _issue_payload(
    codes: list[str], deadlines: Mapping[str, date] | None = None
) -> list[dict]:
    """HRP-638: badge payloads, most urgent first.

    HRP-720: each badge also carries the date its problem is scheduled to
    resolve, where one exists. The list omits them — a row badge is a pointer
    to the card, and the card is where the date has room to be read.
    """
    ordered = sorted(
        codes,
        key=lambda c: (
            ISSUE_PRIORITY.index(c) if c in ISSUE_PRIORITY else len(ISSUE_PRIORITY)
        ),
    )
    due = deadlines or {}
    return [
        {"code": c, "label": _ALL_ISSUE_LABELS[c], "deadline": due.get(c)}
        for c in ordered
    ]


def _employee_to_read(
    emp: Employee,
    avatar_url: str | None = None,
    alert: AlertCode | None = None,
    issues: list[str] | None = None,
    deadlines: Mapping[str, date] | None = None,
) -> dict:
    pos = emp.position
    spec = pos.specialization if pos else None
    grade = pos.grade if pos else None
    return {
        "id": emp.id,
        "user_id": emp.user_id,
        "division_id": emp.division_id,
        "position_id": emp.position_id,
        "position_title": emp.position_title,
        "specialization_id": spec.id if spec else None,
        "specialization_title": spec.title if spec else None,
        "grade_id": grade.id if grade else None,
        "grade_title": grade.title if grade else None,
        "hire_date": emp.hire_date,
        "status": emp.status,
        # HRP-246: Status / Tenure KPI tiles on the profile page.
        "status_changed_at": emp.status_changed_at,
        "tenant_id": emp.tenant_id,
        "created_at": emp.created_at,
        "user_email": emp.user.email if emp.user else None,
        "user_name": (
            f"{emp.user.first_name} {emp.user.last_name}" if emp.user else None
        ),
        "user_first_login_at": emp.user.first_login_at if emp.user else None,
        "set_password_link_available": (
            can_send_set_password_link(emp.user, emp.status) if emp.user else False
        ),
        # HRP-621: the role was invisible everywhere except the holder's own
        # profile. ``User.roles`` is mapper-level ``lazy="selectin"``, so a
        # page of 100 rows costs one extra query, not one per row.
        "roles": sorted(r.code for r in emp.user.roles) if emp.user else [],
        "division_name": emp.division.name if emp.division else None,
        "avatar_url": avatar_url,
        "alert": _alert_payload(alert),
        "issues": _issue_payload(issues, deadlines) if issues else [],
    }


# HRP-623 REDO: the only statuses a colleague's row is listed in. Someone
# who left (``terminated`` / ``inactive``) is HR history, not a coworker.
DIRECTORY_STATUSES = ("active", "on_leave")


async def directory_rows(
    db: AsyncSession, tenant_id: uuid.UUID, rows: list[dict]
) -> list[dict]:
    """HRP-623: trim full read rows down to what a colleague may see.

    Built by narrowing ``_employee_to_read`` output rather than by a second
    query, so the directory can never drift away from the card it mirrors:
    a field added to the full row stays invisible here until it is listed.
    ``status`` and ``specialization_title`` were added on purpose by the
    HRP-623 REDO (QA, 05.10): the list is limited to ``DIRECTORY_STATUSES``,
    so the status only tells active from on leave.
    """
    show_grades = await directory_show_grades(db, tenant_id)
    return [
        {
            "id": row["id"],
            "user_name": row["user_name"],
            "user_email": row["user_email"],
            "avatar_url": row["avatar_url"],
            "position_title": row["position_title"],
            "division_id": row["division_id"],
            "division_name": row["division_name"],
            "status": row["status"],
            "specialization_title": row["specialization_title"],
            "grade_title": row["grade_title"] if show_grades else None,
        }
        for row in rows
    ]


def is_row_in_read_scope(
    employee_id: uuid.UUID, visible_employee_ids: set[uuid.UUID] | None
) -> bool:
    """HRP-633: may the caller read this employee's full HR row?

    ``visible_employee_ids`` is ``get_visible_employee_ids`` output: ``None``
    means no restriction (admin / hr), anything else is the exact set.
    """
    return visible_employee_ids is None or employee_id in visible_employee_ids


async def apply_directory_scope(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    rows: list[dict],
    visible_employee_ids: set[uuid.UUID] | None,
) -> list[dict]:
    """HRP-633: narrow the rows the caller may not read in full.

    Used by the position drill-down, the specialization tab and a manager's
    tenant-wide employee list, which build the same row shape. Order is
    preserved — a caller reading the list top to bottom must not be able to
    tell which rows were trimmed from where they sit.

    HRP-623 REDO: a trimmed row is listed only in ``DIRECTORY_STATUSES``,
    like the directory itself - it now carries ``status``, so someone who
    left would otherwise be shown as having left. Such rows are dropped, not
    trimmed; the rows the caller reads in full stay whatever their status.
    """
    if visible_employee_ids is None:
        return rows
    rows = [
        row
        for row in rows
        if row["id"] in visible_employee_ids or row["status"] in DIRECTORY_STATUSES
    ]
    out_of_scope = [row for row in rows if row["id"] not in visible_employee_ids]
    if not out_of_scope:
        return rows
    trimmed = {
        row["id"]: row for row in await directory_rows(db, tenant_id, out_of_scope)
    }
    return [trimmed.get(row["id"], row) for row in rows]


async def readable_card_ids(
    db: AsyncSession,
    current_user: User,
    ids: Sequence[uuid.UUID],
    *,
    visible: set[uuid.UUID] | None | EllipsisType = ...,
) -> set[uuid.UUID]:
    """HRP-829 REDO (QA 14.10): whose card the caller may open - the one
    rule behind ``GET /employees/{id}`` and every employee name the UI
    renders as a link (``GET /employees/card-access``).

    - ``none`` on employees: nobody's, one's own included - the name is
      plain text everywhere and the card answers as for an unknown id.
    - otherwise the read scope at any status (admin-level: the workspace;
      a division head: their own card and the managed subtree; anyone else:
      their own card), and every other colleague while in
      ``DIRECTORY_STATUSES`` - someone inactive or terminated outside the
      scope is HR history, not a colleague.

    Ids of another tenant or of no employee are simply not returned.
    ``visible`` is ``get_visible_employee_ids`` output for a caller that
    already holds it (the card route); left out, it is read here.
    """
    if not ids or (await matrix_levels(db, current_user))["employees"] == "none":
        return set()
    if isinstance(visible, EllipsisType):
        visible = await get_visible_employee_ids(db, current_user)
    query = select(Employee.id).where(
        Employee.tenant_id == current_user.tenant_id, Employee.id.in_(ids)
    )
    if visible is not None:
        query = query.where(
            or_(Employee.id.in_(visible), Employee.status.in_(DIRECTORY_STATUSES))
        )
    return set((await db.scalars(query)).all())


def _event_to_read(event: EmployeeEvent) -> dict:
    return {
        "id": event.id,
        "employee_id": event.employee_id,
        "event_type": event.event_type,
        "description": event.description,
        "event_date": event.event_date,
        "metadata": event.metadata_,
        "old_value": event.old_value,
        "new_value": event.new_value,
        "created_at": event.created_at,
    }


async def _get_employee(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> Employee:
    emp = await db.get(Employee, employee_id)
    if not emp or emp.tenant_id != tenant_id:
        raise AppError("employee_not_found", status.HTTP_404_NOT_FOUND)
    return emp


async def _create_event(
    db: AsyncSession,
    employee_id: uuid.UUID,
    event_type: str,
    description: str,
    event_date: date,
    metadata: dict | None = None,
    old_value: dict | None = None,
    new_value: dict | None = None,
) -> EmployeeEvent:
    event = EmployeeEvent(
        employee_id=employee_id,
        event_type=event_type,
        description=description,
        event_date=event_date,
        metadata_=metadata,
        old_value=old_value,
        new_value=new_value,
    )
    db.add(event)

    # GF11: Publish event for notification dispatch
    try:
        emp = await db.get(Employee, employee_id)
        if emp and emp.user:
            from app.core.events import publish

            await publish(
                "employee.event_created",
                {
                    "tenant_id": emp.tenant_id,
                    "employee_id": employee_id,
                    "user_id": emp.user_id,
                    "user_email": emp.user.email,
                    "employee_name": f"{emp.user.first_name} {emp.user.last_name}",
                    "event_type": event_type,
                    "description": description,
                },
            )
    except Exception:  # noqa: BLE001 - best-effort event fan-out
        pass  # Don't fail event creation if notification dispatch fails

    return event


# --- Available users ---


async def list_available_users(
    db: AsyncSession, tenant_id: uuid.UUID, *, admin_level: bool = True
) -> list[dict]:
    """Return tenant users that don't yet have an Employee record.

    HRP-829: below the admin level the admin-level accounts are left out -
    filing a card for one of them is refused (``assert_may_write_person``).
    """
    query = select(User).where(
        User.tenant_id == tenant_id,
        User.is_active.is_(True),
        ~User.id.in_(select(Employee.user_id).where(Employee.tenant_id == tenant_id)),
    )
    if not admin_level:
        query = query.where(
            ~User.roles.any(Role.code.in_(ADMIN_ROLE_CODES))
        )
    result = await db.execute(query)
    users = result.scalars().all()

    # Find which emails came through accepted invitations
    invited_emails: set[str] = set()
    if users:
        inv_result = await db.execute(
            select(Invitation.email).where(
                Invitation.tenant_id == tenant_id,
                Invitation.status == "accepted",
            )
        )
        invited_emails = {row[0] for row in inv_result.all()}

    return [
        {
            "id": u.id,
            "email": u.email,
            "first_name": u.first_name,
            "last_name": u.last_name,
            "origin": "invited" if u.email in invited_emails else "self-registered",
        }
        for u in users
    ]


# --- CRUD ---


async def create_employee(
    db: AsyncSession, tenant_id: uuid.UUID, data: EmployeeCreate
) -> dict:
    # Validate user belongs to tenant
    user = await db.get(User, data.user_id)
    if not user or user.tenant_id != tenant_id:
        raise AppError("employee_invalid_user", status.HTTP_400_BAD_REQUEST)

    # HRP-1035: a deactivated account — a deleted employee's — cannot be
    # handed a card directly: login would stay refused forever and no
    # set-password link goes out. Re-hiring goes through a new invitation,
    # whose acceptance reactivates the account.
    if not user.is_active:
        raise AppError("user_account_deactivated", status.HTTP_409_CONFLICT)

    # Check not already an employee
    existing = await db.execute(
        select(Employee).where(
            Employee.user_id == data.user_id, Employee.tenant_id == tenant_id
        )
    )
    if existing.scalar_one_or_none():
        raise AppError("user_already_employee", status.HTTP_409_CONFLICT)

    # Resolve position_title from position_id
    fields = data.model_dump()
    if data.position_id:
        pos = await db.get(Position, data.position_id)
        if not pos or pos.tenant_id != tenant_id:
            raise AppError("invalid_position_id", status.HTTP_400_BAD_REQUEST)
        fields["position_title"] = pos.title

    # HRP-246: stamp ``status_changed_at`` at create time so the Status
    # KPI tile shows "since {hire moment}" for fresh records too, not a
    # null fallback to ``created_at``.
    emp = Employee(
        tenant_id=tenant_id,
        status_changed_at=datetime.now(UTC),
        **fields,
    )
    db.add(emp)
    await db.flush()

    # Auto-create hire event
    title = emp.position_title or "Employee"
    # HRP-999: the position as a value, so the timeline words the hire in the
    # viewer's language instead of this English sentence.
    await _create_event(
        db,
        emp.id,
        "hire",
        f"Hired as {title}",
        data.hire_date,
        new_value={"position_title": emp.position_title},
    )

    await db.commit()
    await db.refresh(emp)
    return _employee_to_read(emp)


# HRP-729: the one ordering the list offers besides its default.
SORT_SEVERITY = "severity"


async def list_employees(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skip: int = 0,
    limit: int = 50,
    division_id: list[uuid.UUID] | uuid.UUID | None = None,
    status_filter: list[str] | str | None = None,
    *, visible_employee_ids: set[uuid.UUID] | None,
    specialization_id: list[uuid.UUID] | uuid.UUID | None = None,
    position_id: list[uuid.UUID] | uuid.UUID | None = None,
    grade_id: list[uuid.UUID] | uuid.UUID | None = None,
    role: list[str] | str | None = None,
    unassigned_only: bool = False,
    with_alerts: bool = False,
    q: str | None = None,
    include_sub_divisions: bool = False,
    issue: Sequence[str] | str | None = None,
    sort: str | None = None,
    directory_outside: set[uuid.UUID] | None = None,
) -> tuple[list[dict], int]:
    """``directory_outside``: rows outside this set reach the caller as
    directory rows (HRP-623), so they are listed only in
    ``DIRECTORY_STATUSES``. ``None`` means no directory rows at all."""
    division_ids = _coerce_filter_list(division_id)
    # HRP-58: opt-in widening of the division filter to the whole subtree.
    # A division page that reports per-specialization headcount has to see
    # the people sitting in child departments too, otherwise every parent
    # division reports zero. Local import keeps the module graph acyclic
    # (company.service already imports employee.models).
    if division_ids and include_sub_divisions:
        from app.modules.company.service import get_division_subtree_ids

        division_ids = await get_division_subtree_ids(db, tenant_id, division_ids)
        if not division_ids:
            return [], 0
    status_list = _coerce_filter_list(status_filter)
    position_ids = _coerce_filter_list(position_id)
    specialization_ids = _coerce_filter_list(specialization_id)
    grade_ids = _coerce_filter_list(grade_id)
    role_codes = _coerce_filter_list(role)

    query = select(Employee).where(Employee.tenant_id == tenant_id)
    count_query = select(func.count(Employee.id)).where(Employee.tenant_id == tenant_id)

    if visible_employee_ids is not None:
        if not visible_employee_ids:
            return [], 0
        query = query.where(Employee.id.in_(visible_employee_ids))
        count_query = count_query.where(Employee.id.in_(visible_employee_ids))
    if directory_outside is not None:
        listed: ColumnElement[bool] = Employee.status.in_(DIRECTORY_STATUSES)
        if directory_outside:
            listed = or_(Employee.id.in_(directory_outside), listed)
        query = query.where(listed)
        count_query = count_query.where(listed)

    # HRP-638: "show me the people the dashboard is talking about". Resolved
    # tenant-wide (inside the caller's read scope) because the predicate has
    # to select rows before pagination, and against the same cohorts the
    # dashboard counts — a tile's number and this list cannot disagree.
    # Several codes OR together, like every other multi-value filter here.
    issue_codes = _coerce_filter_list(issue)
    # HRP-729: worst first once the list is about a problem. The order is
    # resolved here, from the same tenant-wide pass the filter already needs,
    # and handed to Postgres as a rank — paging stays in SQL.
    severity_order: list[uuid.UUID] = []
    if issue_codes:
        # One code only. Severity is a score within a kind of problem, not
        # across kinds: ranking a mixed list by each person's worst code would
        # compare "3 competences below the bar" against "21 days in review",
        # and park every never-assessed employee on top for good. The UI hides
        # the control in that case; the API falls back the same way.
        by_severity = sort in (None, SORT_SEVERITY) and len(issue_codes) == 1
        matched: set[uuid.UUID] = set()
        loop_codes = [c for c in issue_codes if c not in FILTERABLE_ALERT_CODES]
        alert_codes = [c for c in issue_codes if c in FILTERABLE_ALERT_CODES]
        if loop_codes:
            facts = await collect_issue_facts(
                db, tenant_id, visible_employee_ids=visible_employee_ids
            )
            cohorts = issue_cohorts(facts)
            for code in loop_codes:
                matched |= cohorts.get(code, set())
            if by_severity:
                severity_order = [
                    e.id
                    for e in sort_by_severity(
                        facts,
                        [
                            facts.active_by_id[i]
                            for i in matched
                            if i in facts.active_by_id
                        ],
                        issue_codes,
                    )
                ]
        if alert_codes:
            # HRP-729 REDO: the hygiene badges answer the filter through the
            # very scan that draws them, over every employee in scope — the
            # badges are not limited to active people, so neither is the list.
            # ponytail: one IN list of the scope's ids; chunk the scan if a
            # tenant ever nears asyncpg's 32767 bind parameters.
            scope_q = select(Employee).where(Employee.tenant_id == tenant_id)
            if visible_employee_ids is not None:
                scope_q = scope_q.where(Employee.id.in_(visible_employee_ids))
            scope = list((await db.execute(scope_q)).scalars().all())
            scan = await scan_employee_alerts(db, tenant_id, scope)
            hits = [e for e in scope if any(c in scan[e.id] for c in alert_codes)]
            matched |= {e.id for e in hits}
            if by_severity:
                # Oldest first: added longest ago, in review longest, missed
                # its end date earliest. Same tie-break as ``sort_by_severity``.
                code = alert_codes[0]
                severity_order = [
                    e.id
                    for e in sorted(
                        hits,
                        key=lambda e: (
                            scan[e.id][code],
                            e.user.last_name if e.user else "",
                            str(e.id),
                        ),
                    )
                ]
        if not matched:
            return [], 0
        query = query.where(Employee.id.in_(matched))
        count_query = count_query.where(Employee.id.in_(matched))

    if division_ids:
        query = query.where(Employee.division_id.in_(division_ids))
        count_query = count_query.where(Employee.division_id.in_(division_ids))
    if status_list:
        query = query.where(Employee.status.in_(status_list))
        count_query = count_query.where(Employee.status.in_(status_list))
    if position_ids:
        query = query.where(Employee.position_id.in_(position_ids))
        count_query = count_query.where(Employee.position_id.in_(position_ids))
    if unassigned_only:
        query = query.where(Employee.position_id.is_(None))
        count_query = count_query.where(Employee.position_id.is_(None))

    # HRP-621: role lives on the user behind the employee, so filter through
    # a subquery instead of a join — the join would duplicate rows for users
    # holding several roles and break the count.
    if role_codes:

        def _holders(codes: list[str]):
            return (
                select(user_roles.c.user_id)
                .join(Role, Role.id == user_roles.c.role_id)
                .where(Role.code.in_(codes))
            )

        conditions = []
        stronger = [c for c in role_codes if c != BASELINE_ROLE_CODE]
        if stronger:
            conditions.append(Employee.user_id.in_(_holders(stronger)))
        if BASELINE_ROLE_CODE in role_codes:
            # "Employee" means *only* the baseline: every account keeps that
            # role, so a plain membership test would return the whole
            # workspace — and the Role column shows the strongest role, which
            # would then disagree with the filter that produced the row.
            conditions.append(
                ~Employee.user_id.in_(
                    select(user_roles.c.user_id)
                    .join(Role, Role.id == user_roles.c.role_id)
                    .where(Role.code != BASELINE_ROLE_CODE)
                )
            )
        role_predicate = or_(*conditions)
        query = query.where(role_predicate)
        count_query = count_query.where(role_predicate)

    # spec/grade live on Position; if either filter is active, restrict the
    # employee's position with a single subquery so the predicates compose
    # cleanly when both filters are present.
    if specialization_ids or grade_ids:
        position_subq = select(Position.id).where(Position.tenant_id == tenant_id)
        if specialization_ids:
            position_subq = position_subq.where(
                Position.specialization_id.in_(specialization_ids)
            )
        if grade_ids:
            position_subq = position_subq.where(Position.grade_id.in_(grade_ids))
        query = query.where(Employee.position_id.in_(position_subq))
        count_query = count_query.where(Employee.position_id.in_(position_subq))

    # HRP-120: search by employee's user first/last name or email. Without a
    # server-side predicate the UI used to filter the current page only, so
    # entries on other pages stayed invisible. HRP-1067: and by job title,
    # which the global search matched when it still filtered client-side.
    # The directory shows the title, so it answers no hidden question.
    # HRP-1077: autoescape keeps ``%`` and ``_`` in q literal.
    if q and q.strip():
        needle = q.strip().lower()
        full_name = func.lower(User.first_name + " " + User.last_name)
        reverse_name = func.lower(User.last_name + " " + User.first_name)
        search_predicate = or_(
            full_name.contains(needle, autoescape=True),
            reverse_name.contains(needle, autoescape=True),
            func.lower(User.first_name).contains(needle, autoescape=True),
            func.lower(User.last_name).contains(needle, autoescape=True),
            func.lower(User.email).contains(needle, autoescape=True),
            func.lower(Employee.position_title).contains(needle, autoescape=True),
        )
        # Defense-in-depth: enforce tenant equality on the User join even
        # though Employee.tenant_id is already constrained — keeps the
        # predicate honest if the 1:1 invariant ever loosens.
        join_clause = (Employee.user_id == User.id) & (User.tenant_id == tenant_id)
        query = query.join(User, join_clause).where(search_predicate)
        count_query = count_query.join(User, join_clause).where(search_predicate)

    # Stable order so paginated results don't drift when rows are inserted
    # concurrently or when the planner picks a different default order.
    if severity_order:
        # array_position gives each row its precomputed rank, so LIMIT/OFFSET
        # still happen in Postgres — pulling the whole cohort to slice a page
        # in Python would scale with the tenant, not with the page.
        query = query.order_by(
            func.array_position(
                literal(severity_order, PG_ARRAY(PG_UUID(as_uuid=True))), Employee.id
            ),
            Employee.id,
        )
    else:
        query = query.order_by(Employee.created_at.desc(), Employee.id)

    total = (await db.execute(count_query)).scalar() or 0
    result = await db.execute(query.offset(skip).limit(limit))
    employees = list(result.scalars().all())

    issues_map: dict[uuid.UUID, list[str]] = {}
    # HRP-623 REDO: a directory row drops the badges, so they are never
    # computed for one.
    badged = (
        employees
        if directory_outside is None
        else [e for e in employees if e.id in directory_outside]
    )
    if with_alerts and badged:
        alerts_map = await compute_employee_alerts_bulk_all(db, tenant_id, badged)
        # Scoped to this page, not the tenant: the badges only have to
        # explain the twenty rows on screen, and the tenant-wide pass is
        # the filter's job.
        page_facts = await collect_issue_facts(
            db,
            tenant_id,
            visible_employee_ids=visible_employee_ids,
            employee_ids={e.id for e in badged},
        )
        loop_issues = issues_by_employee(issue_cohorts(page_facts))
        for emp in badged:
            issues_map[emp.id] = [
                *alerts_map.get(emp.id, []),
                *loop_issues.get(emp.id, []),
            ]

    # One SELECT for the whole page instead of one per row: the directory
    # (HRP-623) turned this into a 500-row read for any account.
    avatars = await _resolve_emp_avatars_bulk(db, employees)
    items = [
        _employee_to_read(
            e,
            avatars.get(e.id),
            _top_alert(issues_map.get(e.id)),
            issues_map.get(e.id),
        )
        for e in employees
    ]
    return items, total


def _top_alert(codes: list[str] | None) -> AlertCode | None:
    """The legacy single-alert field: highest-priority hygiene code only.

    Development-loop codes never land in ``alert`` — its consumers (position
    and specialization drill-downs) validate against the five-code literal.
    """
    for code in ALERT_PRIORITY:
        if codes and code in codes:
            return code
    return None


async def _resolve_emp_avatar(db: AsyncSession, emp: Employee) -> str | None:
    fid = emp.user.avatar_file_id if emp.user else None
    if not fid:
        return None
    f = await db.get(File, fid)
    return get_presigned_url(f.path) if f else None


async def _resolve_emp_avatars_bulk(
    db: AsyncSession, employees: list[Employee]
) -> dict[uuid.UUID, str]:
    """Batch presigned-URL lookup for a list of employees (single SELECT).

    Avoids N+1 in /positions/{id}/employees and /specializations/{id}/employees.
    """
    file_ids = {
        emp.user.avatar_file_id
        for emp in employees
        if emp.user and emp.user.avatar_file_id
    }
    if not file_ids:
        return {}
    files = (
        (await db.execute(select(File).where(File.id.in_(file_ids)))).scalars().all()
    )
    paths_by_id = {f.id: f.path for f in files}
    out: dict[uuid.UUID, str] = {}
    for emp in employees:
        fid = emp.user.avatar_file_id if emp.user else None
        path = paths_by_id.get(fid) if fid else None
        if not path:
            continue
        url = get_presigned_url(path)
        if url:
            out[emp.id] = url
    return out


async def employee_issue_codes(
    db: AsyncSession, tenant_id: uuid.UUID, emp: Employee
) -> tuple[list[str], dict[str, date]]:
    """Every problem one employee has — hygiene alerts plus loop issues.

    Same two families, same codes and same suppression rules the employee
    list renders, so a card and the row that linked to it can never name the
    problem differently. The cohort is the single employee: the tenant-wide
    pass exists for the ``?issue=`` filter, which has to select rows before
    pagination — a card only has to explain itself.
    """
    alerts = await compute_employee_alerts_bulk_all(db, tenant_id, [emp])
    facts = await collect_issue_facts(
        db, tenant_id, visible_employee_ids=None, employee_ids={emp.id}
    )
    loop = issues_by_employee(issue_cohorts(facts))
    codes: list[str] = [*alerts.get(emp.id, []), *loop.get(emp.id, [])]
    # HRP-720: same pass, second answer — "when does it resolve?".
    return codes, issue_deadlines(facts, emp.id, codes)


async def get_employee(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    *,
    with_issues: bool = False,
) -> dict:
    emp = await _get_employee(db, tenant_id, employee_id)
    url = await _resolve_emp_avatar(db, emp)
    # HRP-660: opt-in — the card wants the badges, the dozen internal
    # callers that just need the row should not pay for the scan.
    issues, deadlines = (
        await employee_issue_codes(db, tenant_id, emp) if with_issues else (None, {})
    )
    return _employee_to_read(emp, url, _top_alert(issues), issues, deadlines)


async def update_employee(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: EmployeeUpdate,
    current_user: User,
) -> dict:
    emp = await _get_employee(db, tenant_id, employee_id)
    await assert_employee_write_scope(db, current_user, emp)
    assert_not_self_edit_via_employees(current_user, emp)
    updates = data.model_dump(exclude_unset=True)
    # HRP-829: a transfer lands in the caller's subtree - anywhere, or out
    # of every division, only for an admin-level role (Maxim, 24.09).
    if "division_id" in updates and updates["division_id"] != emp.division_id:
        await assert_division_write_scope(db, current_user, updates["division_id"])
    today = date.today()

    # HRP-121: Name/Last name live on the underlying User row. Strip them
    # out so the Employee loop below doesn't try to setattr them on the
    # wrong model, then apply to the eagerly-loaded user directly. RBAC is
    # already enforced via assert_employee_write_scope above.
    user_updates: dict[str, str] = {}
    for field in ("first_name", "last_name"):
        if field in updates:
            value = updates.pop(field)
            if value is None:
                continue
            trimmed = value.strip()
            if not trimmed:
                raise AppError(
                    "employee_name_field_empty",
                    status.HTTP_400_BAD_REQUEST,
                    field=field,
                )
            user_updates[field] = trimmed
    if user_updates:
        if emp.user is None:
            # Employee.user_id is FK NOT NULL; a missing user means broken
            # invariant, not "no name to update". Surface it.
            raise AppError("user_not_found", status.HTTP_404_NOT_FOUND)
        before = {"first_name": emp.user.first_name, "last_name": emp.user.last_name}
        for field, value in user_updates.items():
            setattr(emp.user, field, value)
        after = {"first_name": emp.user.first_name, "last_name": emp.user.last_name}
        if before != after:
            await _create_event(
                db,
                emp.id,
                "name_change",
                "Name updated",
                today,
                old_value=before,
                new_value=after,
            )

    # Auto-create events for tracked changes
    if "division_id" in updates and updates["division_id"] != emp.division_id:
        await _create_event(
            db,
            emp.id,
            "division_change",
            "Division changed",
            today,
            old_value={
                "division_id": str(emp.division_id) if emp.division_id else None
            },
            new_value={
                "division_id": (
                    str(updates["division_id"]) if updates["division_id"] else None
                )
            },
        )
    # Reject position_title-only updates (must go through position_id)
    if "position_title" in updates and "position_id" not in updates:
        del updates["position_title"]

    # Resolve position_title when position_id changes
    if "position_id" in updates and updates["position_id"] != emp.position_id:
        pos = None
        if updates["position_id"]:
            pos = await db.get(Position, updates["position_id"])
            if not pos or pos.tenant_id != tenant_id:
                raise AppError("invalid_position_id", status.HTTP_400_BAD_REQUEST)
            await assert_position_in_scope(db, current_user, pos.id)
            updates["position_title"] = pos.title
        else:
            updates["position_title"] = None
        # HRP-732: ids alongside the title. A title is not an identity — it is
        # renamed, reused and duplicated — so "was this a promotion?" cannot be
        # answered from one. Grade is what actually moves, and it only exists on
        # the position, so it is recorded here or nowhere. JSONB columns, so this
        # is a wider payload rather than a schema change.
        old_pos = emp.position
        await _create_event(
            db,
            emp.id,
            "position_change",
            f"Position changed to {updates.get('position_title', '')}",
            today,
            old_value={
                "position_title": emp.position_title,
                "position_id": str(emp.position_id) if emp.position_id else None,
                "grade_id": (
                    str(old_pos.grade_id) if old_pos and old_pos.grade_id else None
                ),
            },
            new_value={
                "position_title": updates.get("position_title"),
                "position_id": str(pos.id) if pos else None,
                "grade_id": str(pos.grade_id) if pos and pos.grade_id else None,
            },
        )
    if "status" in updates and updates["status"] != emp.status:
        old_status = emp.status
        new_status = updates["status"]
        diff = {
            "old_value": {"status": old_status},
            "new_value": {"status": new_status},
        }
        # HRP-246: stamp so the profile STATUS KPI tile can render
        # "since {date of last status change}" without re-deriving it
        # from the events log on every page render.
        emp.status_changed_at = datetime.now(UTC)
        if new_status == "terminated":
            await _create_event(
                db, emp.id, "termination", "Employment terminated", today, **diff
            )
        elif new_status == "inactive":
            await _create_event(
                db,
                emp.id,
                "status_inactive",
                "Employment marked inactive",
                today,
                **diff,
            )
        elif new_status == "active" and old_status in ("terminated", "inactive"):
            await _create_event(
                db,
                emp.id,
                "status_reactivated",
                "Employment reactivated",
                today,
                **diff,
            )

    for field, value in updates.items():
        setattr(emp, field, value)
    if "status" in updates:
        # HRP-984: AI agent grants this employee answers for wait for a new owner.
        from app.modules.ai_workforce import service as ai_workforce_service

        await ai_workforce_service.release_dismissed_owner(
            db, emp, user_id=current_user.id
        )
    await db.commit()
    await db.refresh(emp)
    return _employee_to_read(emp)


async def delete_employee(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    current_user: User,
) -> dict:
    emp = await _get_employee(db, tenant_id, employee_id)
    await assert_employee_write_scope(db, current_user, emp)

    # HRP-65: hard-delete blocked when the employee has dependent objects.
    # CASCADE / SET NULL on the FKs would silently nuke or demote linked rows,
    # which is destructive — the API returns 409 instead and the operator
    # must clean those up first (or terminate via status update).
    #   - Assessment / PDP / Exam: ondelete=CASCADE on employee_id
    #   - TalentCandidate: ondelete=CASCADE on employee_id (required for
    #     demo purge — see talentcand_employee_cascade migration); the
    #     explicit check below preserves the has_connections guard so we
    #     don't silently drop talent_market entries on a direct delete.
    #   - Division.manager_id / deputy_manager_id: ondelete=SET NULL (silent)
    has_connections = False
    for model in (Assessment, PDP, Exam, TalentCandidate):
        exists_q = select(model.id).where(model.employee_id == emp.id).limit(1)
        if (await db.execute(exists_q)).scalar_one_or_none() is not None:
            has_connections = True
            break
    if not has_connections:
        manages_division_q = (
            select(Division.id)
            .where(
                Division.tenant_id == tenant_id,
                or_(
                    Division.manager_id == emp.id,
                    Division.deputy_manager_id == emp.id,
                ),
            )
            .limit(1)
        )
        if (await db.execute(manages_division_q)).scalar_one_or_none() is not None:
            has_connections = True

    if has_connections:
        first = (emp.user.first_name if emp.user else None) or ""
        last = (emp.user.last_name if emp.user else None) or ""
        full_name = f"{first} {last}".strip() or "Employee"
        raise AppError(
            "employee_has_connections",
            status.HTTP_409_CONFLICT,
            detail_extra={},
            detail_code_key="error_code",
            detail_code="has_connections",
            full_name=full_name,
        )
    await ensure_not_an_owner(db, emp.id)  # HRP-988: AI agent ownership first

    snapshot = _employee_to_read(emp)
    # HRP-1035: deleting the card removes the person from the company, so
    # the account goes with it — otherwise auth has no Employee row left to
    # judge and the deleted employee keeps signing in. Deactivation closes
    # every token path (login, refresh, magic link, verify link), and the
    # version bump kills tokens already issued.
    if emp.user is not None:
        emp.user.is_active = False
        emp.user.token_version += 1
    await db.delete(emp)
    await db.commit()
    return snapshot


#: Granted by the platform, never by a tenant admin — the change-role
#: endpoint neither assigns nor strips it (accepted core mention of an
#: enterprise role, see docs/guides/OPEN_CORE.md).
_PLATFORM_ROLE_CODE = "platform_admin"

#: Roles that may lead a division. Mirrors ``_MANAGER_OR_HIGHER`` in
#: company/service.py, which is what decides whether assigning someone as
#: division manager grants them ``manager`` at all — service-to-service
#: imports stay forbidden here, so the set is repeated rather than shared.
_DIVISION_LEADER_ROLES = frozenset({"manager", "admin", "hr", _PLATFORM_ROLE_CODE})


async def _role_codes_of(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Role]:
    rows = await db.execute(
        select(Role)
        .join(user_roles, user_roles.c.role_id == Role.id)
        .where(user_roles.c.user_id == user_id)
    )
    return {r.code: r for r in rows.scalars().all()}


async def set_employee_role(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    role_code: str,
    current_user: User,
) -> dict:
    """Replace an employee's tier role with ``role_code`` (HRP-620).

    Supersedes the old manager-only downgrade: a role is now a thing an
    admin sets, not a thing that only ever decays. A user carries the
    requested role plus the ``employee`` baseline afterwards (HRP-832;
    ``employee`` itself means the baseline alone, and the no-op check reads
    the tier the same way); a ``platform_admin``
    membership is left alone (it is granted platform-side, not per tenant).
    """
    emp = await _get_employee(db, tenant_id, employee_id)

    if emp.user_id == current_user.id:
        raise AppError("cannot_change_own_role", status.HTTP_422_UNPROCESSABLE_ENTITY)

    role = (
        (
            await db.execute(
                select(Role).where(
                    Role.code == role_code,
                    Role.is_system == True,  # noqa: E712
                    Role.code != _PLATFORM_ROLE_CODE,
                )
            )
        )
        .scalars()
        .first()
    )
    if role is None:
        raise AppError(
            "role_code_not_found",
            status.HTTP_400_BAD_REQUEST,
            role_code=role_code,
        )

    current = await _role_codes_of(db, emp.user_id)
    tenant_role_codes = {c for c in current if c != _PLATFORM_ROLE_CODE}
    stronger = tenant_role_codes - {BASELINE_ROLE_CODE}
    # Nothing to do only when the baseline is already held: an account with
    # no tenant role at all set to ``employee`` must get it (HRP-832).
    if BASELINE_ROLE_CODE in tenant_role_codes and (
        stronger or {BASELINE_ROLE_CODE}
    ) == {role_code}:
        return {
            "employee_id": emp.id,
            "user_id": emp.user_id,
            "role_code": role_code,
            "changed": False,
        }

    if "admin" in current and role_code != "admin":
        other_admins = (
            await db.execute(
                select(func.count(User.id))
                .join(user_roles, user_roles.c.user_id == User.id)
                .join(Role, Role.id == user_roles.c.role_id)
                .where(
                    User.tenant_id == tenant_id,
                    User.id != emp.user_id,
                    User.is_active.is_(True),
                    Role.code == "admin",
                )
            )
        ).scalar() or 0
        if other_admins == 0:
            raise AppError("last_admin", status.HTTP_422_UNPROCESSABLE_ENTITY)

    # Keyed off the NEW role, not the old one: division leadership is held by
    # anyone in ``_DIVISION_LEADER_ROLES``, so an admin or hr running a
    # division never carries the ``manager`` code and an old-role check would
    # let them keep the subtree scope (which reads Division.manager_id, not
    # the role) while the UI claims they were reduced to own-data-only.
    if role_code not in _DIVISION_LEADER_ROLES:
        still_managing = (
            await db.execute(
                select(func.count(Division.id)).where(
                    Division.tenant_id == tenant_id,
                    or_(
                        Division.manager_id == emp.id,
                        Division.deputy_manager_id == emp.id,
                    ),
                )
            )
        ).scalar() or 0
        if still_managing > 0:
            raise AppError(
                "still_division_manager",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                count=still_managing,
            )

    stripped = sorted(stronger)
    if stripped:
        await db.execute(
            user_roles.delete().where(
                user_roles.c.user_id == emp.user_id,
                user_roles.c.role_id.in_([current[c].id for c in stripped]),
            )
        )
    if role_code != BASELINE_ROLE_CODE:
        await db.execute(user_roles.insert().values(user_id=emp.user_id, role_id=role.id))
    await ensure_baseline_employee_role(db, emp.user_id)
    await _create_event(
        db,
        emp.id,
        "role_changed",
        f"Role changed to {role.name}",
        date.today(),
        old_value={"roles": stripped or [BASELINE_ROLE_CODE]},
        new_value={"roles": [role_code]},
    )
    await db.commit()
    logger.info(
        "employee.role_changed",
        extra={
            "event": "employee.role_changed",
            "tenant_id": str(tenant_id),
            "user_id": str(emp.user_id),
            "employee_id": str(emp.id),
            "from_roles": stripped or [BASELINE_ROLE_CODE],
            "to_role": role_code,
        },
    )
    return {
        "employee_id": emp.id,
        "user_id": emp.user_id,
        "role_code": role_code,
        "changed": True,
    }


# --- Events ---


async def assert_position_in_scope(
    db: AsyncSession, current_user: User, position_id: uuid.UUID | None
) -> None:
    """HRP-829 (Maxim, 24.09): a person takes a seat of the caller's subtree
    or a workspace-wide one (no division) - not another department's."""
    pos = await db.get(Position, position_id) if position_id else None
    # Another tenant's position is left to the service's own refusal:
    # judging scope by a foreign row told the caller it exists.
    if pos is not None and pos.tenant_id == current_user.tenant_id and pos.division_id:
        await assert_division_write_scope(db, current_user, pos.division_id)


async def reads_pay(db: AsyncSession, current_user: User, emp: Employee) -> bool:
    """HRP-829 (Maxim, 24.09): who sees an employee's pay - whoever reads
    their compensation rows, and the person themselves, who is mailed every
    change anyway. The events tab carries the amounts too, so it asks this."""
    if emp.user_id == current_user.id:
        return True
    try:
        await assert_employee_write_scope(db, current_user, emp)
    except AppError:
        return False
    return True


async def list_events(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    event_type: str | None,
    current_user: User,
) -> list[dict]:
    emp = await _get_employee(db, tenant_id, employee_id)
    query = (
        select(EmployeeEvent)
        .where(EmployeeEvent.employee_id == emp.id)
        .order_by(EmployeeEvent.event_date.desc())
    )
    if event_type:
        query = query.where(EmployeeEvent.event_type == event_type)
    if not await reads_pay(db, current_user, emp):
        query = query.where(EmployeeEvent.event_type != "compensation_change")
    result = await db.execute(query)
    return [_event_to_read(e) for e in result.scalars().all()]


async def create_event(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: EmployeeEventCreate,
    current_user: User,
) -> dict:
    emp = await _get_employee(db, tenant_id, employee_id)
    await assert_employee_write_scope(db, current_user, emp)
    # HRP-829 (Maxim, 24.09): nobody below the admin level writes their own
    # history - a free-typed event is a forged ``compensation_change`` away.
    assert_not_self_edit_via_employees(current_user, emp)
    event = await _create_event(
        db,
        emp.id,
        data.event_type,
        data.description or "",
        data.event_date,
        data.metadata,
    )
    await db.commit()
    await db.refresh(event)
    return _event_to_read(event)


# ---------------------------------------------------------------------------
# HRP-153: Competence overview
# ---------------------------------------------------------------------------


async def get_competence_overview(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> dict:
    emp = await _get_employee(db, tenant_id, employee_id)
    return await compute_competence_overview(db, tenant_id, emp)


# ---------------------------------------------------------------------------
# Generic child-resource helpers (used by GF1 + GF2 entities)
# ---------------------------------------------------------------------------


async def _get_child(
    db: AsyncSession,
    model: Any,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    label: str,
) -> Any:
    item = await db.get(model, item_id)
    if not item or item.tenant_id != tenant_id:
        raise AppError(
            "employee_child_not_found", status.HTTP_404_NOT_FOUND, label=label
        )
    return item


async def _list_children(
    db: AsyncSession,
    model: Any,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
) -> list[dict[str, Any]]:
    await _get_employee(db, tenant_id, employee_id)
    result = await db.execute(
        select(model)
        .where(model.employee_id == employee_id)
        .order_by(model.created_at.desc())
    )
    return [dict_from_model(r) for r in result.scalars().all()]


def dict_from_model(obj) -> dict:
    """Convert an ORM instance to a dict of its column values."""
    return {c.key: getattr(obj, c.key) for c in obj.__table__.columns}


async def _assert_child_scope(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    current_user: User,
    *,
    allow_self_owner: bool = False,
) -> Employee:
    """Guard for "write something under /employees/{id}/...".

    Default behaviour is admin/manager-only (delegated to
    `assert_employee_write_scope`). Pass `allow_self_owner=True` to let a
    regular employee modify their *own* records — HRP-66 carves out the
    Education / Courses sections so people can keep their training history
    current without HR babysitting.
    """
    emp = await _get_employee(db, tenant_id, employee_id)
    if allow_self_owner and emp.user_id == current_user.id:
        return emp
    await assert_employee_write_scope(db, current_user, emp)
    # HRP-829 (Maxim, 24.09): below the admin level one's own card - work
    # history and pay included - is not one's to write here; education and
    # courses returned above.
    assert_not_self_edit_via_employees(current_user, emp)
    return emp


async def _create_child(
    db: AsyncSession,
    model: Any,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: Any,
    current_user: User,
    *,
    allow_self_owner: bool = False,
) -> dict[str, Any]:
    await _assert_child_scope(
        db, tenant_id, employee_id, current_user, allow_self_owner=allow_self_owner
    )
    item = model(
        tenant_id=tenant_id,
        employee_id=employee_id,
        **data.model_dump(),
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return dict_from_model(item)


async def _update_child(
    db: AsyncSession,
    model: Any,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    data: Any,
    label: str,
    current_user: User,
    *,
    allow_self_owner: bool = False,
) -> dict[str, Any]:
    item = await _get_child(db, model, tenant_id, item_id, label)
    await _assert_child_scope(
        db, tenant_id, item.employee_id, current_user, allow_self_owner=allow_self_owner
    )
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(item, field, value)
    await db.commit()
    await db.refresh(item)
    return dict_from_model(item)


async def _delete_child(
    db: AsyncSession,
    model: Any,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    label: str,
    current_user: User,
    *,
    allow_self_owner: bool = False,
) -> dict[str, Any]:
    item = await _get_child(db, model, tenant_id, item_id, label)
    await _assert_child_scope(
        db, tenant_id, item.employee_id, current_user, allow_self_owner=allow_self_owner
    )
    result = dict_from_model(item)
    await db.delete(item)
    await db.commit()
    return result


# ---------------------------------------------------------------------------
# Competence link helpers (GF1 / GF2 Improve)
# ---------------------------------------------------------------------------


def _competence_refs(links) -> list[dict]:
    """Extract competence refs from relationship links."""
    return [
        {
            "id": link.competence_id,
            "title": link.competence.title if link.competence else "",
        }
        for link in links
    ]


async def _sync_competence_links(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    link_model: Any,
    fk_field: str,
    parent_id: uuid.UUID,
    competence_ids: list[uuid.UUID],
) -> None:
    """Diff existing competence links against the desired set and only
    touch rows that change.

    HRP-141: the previous implementation deleted every row then re-inserted
    the desired ones in the same flush. Whenever the desired set kept a
    competence that was already linked, SQLAlchemy emitted the INSERT
    before the matching DELETE, tripping the (parent_id, competence_id)
    UNIQUE constraint. Diffing keeps untouched links in place so editing a
    course or work experience without changing its competences just works.
    """
    from app.modules.competence.service import assert_catalogue_competences

    await assert_catalogue_competences(db, tenant_id, competence_ids)
    result = await db.execute(
        select(link_model).where(getattr(link_model, fk_field) == parent_id)
    )
    existing: dict[uuid.UUID, Any] = {
        link.competence_id: link for link in result.scalars().all()
    }
    desired = set(competence_ids)

    for cid, link in existing.items():
        if cid not in desired:
            await db.delete(link)

    for cid in desired:
        if cid not in existing:
            db.add(link_model(**{fk_field: parent_id, "competence_id": cid}))


def _we_to_read(we: WorkExperience) -> dict:
    d = dict_from_model(we)
    d["competences"] = _competence_refs(we.competence_links)
    d["division_name"] = we.division.name if we.division else None
    d["position_title"] = we.position.title if we.position else d.get("title")
    d["duration_parts"] = compute_duration(we.start_date, we.end_date)
    return d


async def _resolve_employment_refs(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    division_id: uuid.UUID | None,
    position_id: uuid.UUID | None,
) -> tuple[Division | None, Position | None]:
    """Validate that a Division/Position pair belongs to the tenant.

    HRP-151 — the rebuilt Current Employment form requires both refs, so
    the validation has to surface a 400 instead of a 500 when a stale
    UUID is sent.
    """
    division: Division | None = None
    position: Position | None = None
    if division_id is not None:
        division = await db.get(Division, division_id)
        if not division or division.tenant_id != tenant_id:
            raise AppError("invalid_division_id", status.HTTP_400_BAD_REQUEST)
    if position_id is not None:
        position = await db.get(Position, position_id)
        if not position or position.tenant_id != tenant_id:
            raise AppError("invalid_position_id", status.HTTP_400_BAD_REQUEST)
    return division, position


def _course_to_read(course: Course) -> dict:
    d = dict_from_model(course)
    d["competences"] = _competence_refs(course.competence_links)
    return d


# ---------------------------------------------------------------------------
# GF1: Work Experience
# ---------------------------------------------------------------------------


async def list_work_experiences(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> list[dict]:
    await _get_employee(db, tenant_id, employee_id)
    result = await db.execute(
        select(WorkExperience)
        .options(
            selectinload(WorkExperience.competence_links),
            # HRP-163: ``division`` / ``position`` are no longer eager-
            # loaded on the model; opt in here so ``_we_to_read`` can
            # render names/titles without per-row lazy SELECTs.
            selectinload(WorkExperience.division),
            selectinload(WorkExperience.position),
        )
        .where(WorkExperience.employee_id == employee_id)
        .order_by(WorkExperience.start_date.desc(), WorkExperience.created_at.desc())
    )
    return [_we_to_read(we) for we in result.scalars().unique().all()]


async def create_work_experience(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: WorkExperienceCreate,
    current_user: User,
) -> dict:
    await _assert_child_scope(db, tenant_id, employee_id, current_user)
    _division, position = await _resolve_employment_refs(
        db, tenant_id, data.division_id, data.position_id
    )
    fields = data.model_dump(exclude={"competence_ids"})
    # HRP-151: title is legacy (project-style entries) but the DB column
    # is still queried by Work history widgets — backfill from the
    # canonical Position so reads stay populated.
    if not fields.get("title") and position is not None:
        fields["title"] = position.title
    we = WorkExperience(tenant_id=tenant_id, employee_id=employee_id, **fields)
    db.add(we)
    await db.flush()
    if data.competence_ids:
        await _sync_competence_links(
            db,
            tenant_id,
            WorkExperienceCompetence,
            "work_experience_id",
            we.id,
            data.competence_ids,
        )
    await db.commit()
    await db.refresh(we)
    # HRP-163: division / position are lazy=select after the model change;
    # refresh them explicitly so ``_we_to_read`` can render division_name
    # and position_title.
    await db.refresh(we, ["competence_links", "division", "position"])
    return _we_to_read(we)


async def update_work_experience(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    data: WorkExperienceUpdate,
    current_user: User,
) -> dict:
    we = await _get_child(db, WorkExperience, tenant_id, item_id, "Work experience")
    await _assert_child_scope(db, tenant_id, we.employee_id, current_user)
    updates = data.model_dump(exclude_unset=True, exclude={"competence_ids"})
    if "division_id" in updates or "position_id" in updates:
        new_div_id = updates.get("division_id", we.division_id)
        new_pos_id = updates.get("position_id", we.position_id)
        await _resolve_employment_refs(db, tenant_id, new_div_id, new_pos_id)
    for field, value in updates.items():
        setattr(we, field, value)
    if data.competence_ids is not None:
        await _sync_competence_links(
            db,
            tenant_id,
            WorkExperienceCompetence,
            "work_experience_id",
            we.id,
            data.competence_ids,
        )
    await db.commit()
    await db.refresh(we)
    await db.refresh(we, ["competence_links", "division", "position"])
    return _we_to_read(we)


async def delete_work_experience(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User,
) -> dict:
    return await _delete_child(
        db, WorkExperience, tenant_id, item_id, "Work experience", current_user
    )


# ---------------------------------------------------------------------------
# GF1: Previous Employment
# ---------------------------------------------------------------------------


async def list_previous_employments(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> list[dict]:
    return await _list_children(db, PreviousEmployment, tenant_id, employee_id)


async def create_previous_employment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: PreviousEmploymentCreate,
    current_user: User,
) -> dict:
    return await _create_child(
        db, PreviousEmployment, tenant_id, employee_id, data, current_user
    )


async def update_previous_employment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    data: PreviousEmploymentUpdate,
    current_user: User,
) -> dict:
    return await _update_child(
        db,
        PreviousEmployment,
        tenant_id,
        item_id,
        data,
        "Previous employment",
        current_user,
    )


async def delete_previous_employment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User,
) -> dict:
    return await _delete_child(
        db,
        PreviousEmployment,
        tenant_id,
        item_id,
        "Previous employment",
        current_user,
    )


# ---------------------------------------------------------------------------
# GF2: Education
# ---------------------------------------------------------------------------


async def list_education(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> list[dict]:
    return await _list_children(db, Education, tenant_id, employee_id)


async def create_education(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: EducationCreate,
    current_user: User,
) -> dict:
    # HRP-66: employees may manage their own Education entries.
    return await _create_child(
        db,
        Education,
        tenant_id,
        employee_id,
        data,
        current_user,
        allow_self_owner=True,
    )


async def update_education(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    data: EducationUpdate,
    current_user: User,
) -> dict:
    return await _update_child(
        db,
        Education,
        tenant_id,
        item_id,
        data,
        "Education",
        current_user,
        allow_self_owner=True,
    )


async def delete_education(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User,
) -> dict:
    return await _delete_child(
        db,
        Education,
        tenant_id,
        item_id,
        "Education",
        current_user,
        allow_self_owner=True,
    )


# ---------------------------------------------------------------------------
# GF2: Courses & Certifications
# ---------------------------------------------------------------------------


async def list_courses(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> list[dict]:
    await _get_employee(db, tenant_id, employee_id)
    result = await db.execute(
        select(Course)
        .options(selectinload(Course.competence_links))
        .where(Course.employee_id == employee_id)
        .order_by(Course.created_at.desc())
    )
    return [_course_to_read(c) for c in result.scalars().unique().all()]


async def create_course(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: CourseCreate,
    current_user: User,
) -> dict:
    # HRP-66: Courses live under the Education tab and inherit the same
    # self-service carve-out — employees may add/edit their own entries.
    await _assert_child_scope(
        db, tenant_id, employee_id, current_user, allow_self_owner=True
    )
    fields = data.model_dump(exclude={"competence_ids"})
    course = Course(tenant_id=tenant_id, employee_id=employee_id, **fields)
    db.add(course)
    await db.flush()
    if data.competence_ids:
        await _sync_competence_links(
            db, tenant_id, CourseCompetence, "course_id", course.id, data.competence_ids
        )
    await db.commit()
    await db.refresh(course)
    await db.refresh(course, ["competence_links"])
    return _course_to_read(course)


async def update_course(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    data: CourseUpdate,
    current_user: User,
) -> dict:
    course = await _get_child(db, Course, tenant_id, item_id, "Course")
    await _assert_child_scope(
        db, tenant_id, course.employee_id, current_user, allow_self_owner=True
    )
    updates = data.model_dump(exclude_unset=True, exclude={"competence_ids"})
    for field, value in updates.items():
        setattr(course, field, value)
    if data.competence_ids is not None:
        await _sync_competence_links(
            db, tenant_id, CourseCompetence, "course_id", course.id, data.competence_ids
        )
    await db.commit()
    await db.refresh(course)
    await db.refresh(course, ["competence_links"])
    return _course_to_read(course)


async def delete_course(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User,
) -> dict:
    return await _delete_child(
        db, Course, tenant_id, item_id, "Course", current_user, allow_self_owner=True
    )


# ---------------------------------------------------------------------------
# GF5: Compensation
# ---------------------------------------------------------------------------


async def list_compensations(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    current_user: User,
) -> list[dict]:
    # HRP-221 (REDO): division managers can list Compensation only for
    # employees inside their managed subtree — mirrors the write-scope
    # check on the mutating endpoints. Admin / HR / platform_admin pass
    # through unconditionally.
    emp = await _get_employee(db, tenant_id, employee_id)
    await assert_employee_write_scope(db, current_user, emp)
    assert_not_self_edit_via_employees(current_user, emp)
    return await _list_children(db, Compensation, tenant_id, employee_id)


async def create_compensation(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    employee_id: uuid.UUID,
    data: CompensationCreate,
    current_user: User,
) -> dict:
    result = await _create_child(
        db, Compensation, tenant_id, employee_id, data, current_user
    )
    # HRP-221: serialize through Pydantic with mode="json" so any date/uuid
    # fields land as ISO strings in JSONB — mirrors update_compensation
    # (line 1302) and protects against the same "datetime is not JSON
    # serializable" 500 once the model picks up new fields.
    new_value = data.model_dump(include={"type", "amount", "currency"}, mode="json")
    await _create_event(
        db,
        employee_id,
        "compensation_change",
        f"New {data.type}: {data.amount} {data.currency}",
        data.effective_date,
        new_value=new_value,
    )
    await db.commit()
    return result


async def update_compensation(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    data: CompensationUpdate,
    current_user: User,
) -> dict:
    old = await _get_child(db, Compensation, tenant_id, item_id, "Compensation")
    # Scope first: a date error on someone else's row would tell its dates.
    await _assert_child_scope(db, tenant_id, old.employee_id, current_user)
    old_vals = {"type": old.type, "amount": old.amount, "currency": old.currency}
    effective = (
        data.effective_date if data.effective_date is not None else old.effective_date
    )
    end = data.end_date if "end_date" in data.model_fields_set else old.end_date
    if end is not None and end < effective:
        raise AppError(
            "compensation_end_date_before_effective_date",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    result = await _update_child(
        db, Compensation, tenant_id, item_id, data, "Compensation", current_user
    )
    updates = data.model_dump(exclude_unset=True, mode="json")
    if "amount" in updates or "type" in updates:
        await _create_event(
            db,
            old.employee_id,
            "compensation_change",
            "Compensation updated",
            date.today(),
            old_value=old_vals,
            new_value=updates,
        )
        await db.commit()
    return result


async def delete_compensation(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_id: uuid.UUID,
    current_user: User,
) -> dict:
    item = await _get_child(db, Compensation, tenant_id, item_id, "Compensation")
    employee_id = item.employee_id
    result = await _delete_child(
        db, Compensation, tenant_id, item_id, "Compensation", current_user
    )
    await _create_event(
        db,
        employee_id,
        "compensation_change",
        "Compensation record removed",
        date.today(),
    )
    await db.commit()
    return result
