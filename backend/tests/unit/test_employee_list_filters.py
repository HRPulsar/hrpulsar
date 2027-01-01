"""EMP4: GET /employees multi-select filters.

Covers:
- Array params for division_id, status, position_id, specialization_id, grade_id.
- Specialization/grade filtering through Position (not SpecializationDivision).
- Manager scope intersected with division filter.
- AND-semantics across multiple filters.
- Pagination preserved.
"""

import uuid
from datetime import UTC, date, datetime

import pytest_asyncio
from app.core.security import hash_password
from app.modules.auth.models import Role, User, user_roles
from app.modules.company.models import Division
from app.modules.dictionary.models import DictionaryItem
from app.modules.employee import issues, service
from app.modules.employee.models import Employee
from app.modules.position import service as position_service
from app.modules.position.models import Position
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload


@pytest_asyncio.fixture
async def manager_role(db: AsyncSession):
    result = await db.execute(
        select(Role).where(Role.code == "manager", Role.is_system.is_(True))
    )
    role = result.scalar_one_or_none()
    if role is None:
        role = Role(name="Manager", code="manager", is_system=True)
        db.add(role)
        await db.commit()
        await db.refresh(role)
    return role


@pytest_asyncio.fixture
async def employee_role(db: AsyncSession):
    result = await db.execute(
        select(Role).where(Role.code == "employee", Role.is_system.is_(True))
    )
    role = result.scalars().first()
    if role is None:
        role = Role(name="Employee", code="employee", is_system=True)
        db.add(role)
        await db.commit()
        await db.refresh(role)
    return role


async def _mk_user(db: AsyncSession, tenant_id: uuid.UUID, role: Role | None) -> User:
    u = User(
        email=f"u-{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password("x"),
        first_name="U",
        last_name=str(uuid.uuid4().hex[:4]),
        tenant_id=tenant_id,
        email_verified_at=datetime.now(UTC),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    if role is not None:
        await db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
        await db.commit()
    db.expunge(u)
    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == u.id)
    )
    return result.scalar_one()


async def _mk_dict(
    db: AsyncSession, tenant_id: uuid.UUID, type_: str, title: str
) -> DictionaryItem:
    item = DictionaryItem(type=type_, title=title, tenant_id=tenant_id)
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


async def _mk_position(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    title: str,
    specialization_id: uuid.UUID | None = None,
    grade_id: uuid.UUID | None = None,
) -> Position:
    pos = Position(
        tenant_id=tenant_id,
        title=title,
        specialization_id=specialization_id,
        grade_id=grade_id,
        source="manual",
    )
    db.add(pos)
    await db.commit()
    await db.refresh(pos)
    return pos


async def _mk_employee(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    division_id: uuid.UUID | None = None,
    position_id: uuid.UUID | None = None,
    position_title: str | None = None,
    status: str = "active",
) -> Employee:
    user = await _mk_user(db, tenant_id, role=None)
    emp = Employee(
        tenant_id=tenant_id,
        user_id=user.id,
        division_id=division_id,
        position_id=position_id,
        position_title=position_title,
        hire_date=date(2024, 1, 1),
        status=status,
    )
    db.add(emp)
    await db.commit()
    await db.refresh(emp)
    return emp


@pytest_asyncio.fixture
async def filter_dataset(db: AsyncSession, tenant):
    """Build a small dataset for combinatorial filter checks."""
    div_a = Division(name="Engineering", tenant_id=tenant.id)
    div_b = Division(name="Sales", tenant_id=tenant.id)
    div_c = Division(name="Marketing", tenant_id=tenant.id)
    db.add_all([div_a, div_b, div_c])
    await db.commit()
    for d in (div_a, div_b, div_c):
        await db.refresh(d)

    spec_fe = await _mk_dict(db, tenant.id, "specialization", "Frontend")
    spec_be = await _mk_dict(db, tenant.id, "specialization", "Backend")
    grade_jr = await _mk_dict(db, tenant.id, "grade", "Junior")
    grade_sr = await _mk_dict(db, tenant.id, "grade", "Senior")

    pos_fe_jr = await _mk_position(
        db,
        tenant.id,
        title="FE Junior",
        specialization_id=spec_fe.id,
        grade_id=grade_jr.id,
    )
    pos_fe_sr = await _mk_position(
        db,
        tenant.id,
        title="FE Senior",
        specialization_id=spec_fe.id,
        grade_id=grade_sr.id,
    )
    pos_be_sr = await _mk_position(
        db,
        tenant.id,
        title="BE Senior",
        specialization_id=spec_be.id,
        grade_id=grade_sr.id,
    )

    e1 = await _mk_employee(
        db,
        tenant.id,
        division_id=div_a.id,
        position_id=pos_fe_jr.id,
        position_title=pos_fe_jr.title,
        status="active",
    )
    e2 = await _mk_employee(
        db,
        tenant.id,
        division_id=div_a.id,
        position_id=pos_fe_sr.id,
        position_title=pos_fe_sr.title,
        status="active",
    )
    e3 = await _mk_employee(
        db,
        tenant.id,
        division_id=div_b.id,
        position_id=pos_be_sr.id,
        position_title=pos_be_sr.title,
        status="terminated",
    )
    e4 = await _mk_employee(
        db,
        tenant.id,
        division_id=div_c.id,
        position_id=None,
        position_title=None,
        status="inactive",
    )

    return {
        "divisions": {"a": div_a, "b": div_b, "c": div_c},
        "specs": {"fe": spec_fe, "be": spec_be},
        "grades": {"jr": grade_jr, "sr": grade_sr},
        "positions": {"fe_jr": pos_fe_jr, "fe_sr": pos_fe_sr, "be_sr": pos_be_sr},
        "employees": {"e1": e1, "e2": e2, "e3": e3, "e4": e4},
    }


class TestListEmployeesMultiFilters:
    async def test_multi_division_filter(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        items, total = await service.list_employees(
            db,
            tenant.id,
            division_id=[ds["divisions"]["a"].id, ds["divisions"]["b"].id],
            visible_employee_ids=None,
        )
        ids = {e["id"] for e in items}
        assert ds["employees"]["e1"].id in ids
        assert ds["employees"]["e2"].id in ids
        assert ds["employees"]["e3"].id in ids
        assert ds["employees"]["e4"].id not in ids
        assert total == 3

    async def test_multi_status_filter(self, db: AsyncSession, tenant, filter_dataset):
        items, total = await service.list_employees(
            db,
            tenant.id,
            status_filter=["active", "terminated"],
            visible_employee_ids=None,
        )
        statuses = {e["status"] for e in items}
        assert statuses == {"active", "terminated"}
        assert total == 3

    async def test_grade_filter_via_position(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        items, total = await service.list_employees(
            db, tenant.id, grade_id=[ds["grades"]["sr"].id], visible_employee_ids=None
        )
        ids = {e["id"] for e in items}
        assert ids == {ds["employees"]["e2"].id, ds["employees"]["e3"].id}
        assert total == 2

    async def test_specialization_filter_via_position(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        items, total = await service.list_employees(
            db,
            tenant.id,
            specialization_id=[ds["specs"]["fe"].id],
            visible_employee_ids=None,
        )
        ids = {e["id"] for e in items}
        assert ids == {ds["employees"]["e1"].id, ds["employees"]["e2"].id}
        assert total == 2

    async def test_combined_and_semantics(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        items, total = await service.list_employees(
            db,
            tenant.id,
            status_filter=["active"],
            grade_id=[ds["grades"]["sr"].id],
            division_id=[ds["divisions"]["a"].id],
            visible_employee_ids=None,
        )
        ids = {e["id"] for e in items}
        assert ids == {ds["employees"]["e2"].id}
        assert total == 1

    async def test_manager_scope_intersection_empty(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        # Manager who only sees employee e1 (division A) tries to filter by division B.
        items, total = await service.list_employees(
            db,
            tenant.id,
            division_id=[ds["divisions"]["b"].id],
            visible_employee_ids={ds["employees"]["e1"].id},
        )
        assert items == []
        assert total == 0

    async def test_pagination_preserved(self, db: AsyncSession, tenant, filter_dataset):
        items_p1, total = await service.list_employees(
            db,
            tenant.id,
            skip=0,
            limit=2,
            status_filter=["active", "terminated", "inactive"],
            visible_employee_ids=None,
        )
        assert total == 4
        assert len(items_p1) == 2
        items_p2, _ = await service.list_employees(
            db,
            tenant.id,
            skip=2,
            limit=2,
            status_filter=["active", "terminated", "inactive"],
            visible_employee_ids=None,
        )
        assert len(items_p2) == 2
        ids = {e["id"] for e in items_p1} | {e["id"] for e in items_p2}
        assert len(ids) == 4

    async def test_empty_filter_lists_returns_all(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        items_empty, total_empty = await service.list_employees(
            db, tenant.id, division_id=[], status_filter=[], visible_employee_ids=None
        )
        items_none, total_none = await service.list_employees(
            db, tenant.id, visible_employee_ids=None
        )
        assert total_empty == total_none == 4
        assert {e["id"] for e in items_empty} == {e["id"] for e in items_none}

    async def test_scalar_backward_compat(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        """Service still accepts a single UUID/str (helps internal callers)."""
        ds = filter_dataset
        items, total = await service.list_employees(
            db,
            tenant.id,
            division_id=ds["divisions"]["a"].id,
            status_filter="active",
            visible_employee_ids=None,
        )
        ids = {e["id"] for e in items}
        assert ids == {ds["employees"]["e1"].id, ds["employees"]["e2"].id}
        assert total == 2


async def _employee_for(db: AsyncSession, tenant_id: uuid.UUID, user: User) -> Employee:
    emp = Employee(
        tenant_id=tenant_id,
        user_id=user.id,
        hire_date=date(2024, 1, 1),
        status="active",
    )
    db.add(emp)
    await db.commit()
    await db.refresh(emp)
    return emp


class TestListEmployeesRoleFilter:
    """HRP-621: `role=` filters on the user behind the employee.

    ``employee`` is special: every account keeps that baseline role, so a
    plain membership test would return the whole workspace while the Role
    column (which shows the strongest role) said "Manager".
    """

    async def test_filters_by_a_strong_role(
        self, db: AsyncSession, tenant, manager_role, employee_role
    ):
        mgr_user = await _mk_user(db, tenant.id, manager_role)
        emp_user = await _mk_user(db, tenant.id, employee_role)
        mgr = await _employee_for(db, tenant.id, mgr_user)
        emp = await _employee_for(db, tenant.id, emp_user)

        items, total = await service.list_employees(
            db, tenant.id, role=["manager"], visible_employee_ids=None
        )

        ids = {e["id"] for e in items}
        assert mgr.id in ids
        assert emp.id not in ids
        assert total == len(items)

    async def test_employee_filter_excludes_a_promoted_manager(
        self, db: AsyncSession, tenant, manager_role, employee_role
    ):
        promoted = await _mk_user(db, tenant.id, employee_role)
        await db.execute(
            user_roles.insert().values(user_id=promoted.id, role_id=manager_role.id)
        )
        plain = await _mk_user(db, tenant.id, employee_role)
        await db.commit()
        promoted_emp = await _employee_for(db, tenant.id, promoted)
        plain_emp = await _employee_for(db, tenant.id, plain)

        items, _ = await service.list_employees(
            db, tenant.id, role=["employee"], visible_employee_ids=None
        )

        ids = {e["id"] for e in items}
        assert plain_emp.id in ids
        assert promoted_emp.id not in ids


class TestListEmployeesSearch:
    """HRP-120: server-side `q` search must find employees across all pages."""

    async def test_q_matches_first_name(self, db: AsyncSession, tenant, filter_dataset):
        ds = filter_dataset
        target = ds["employees"]["e1"]
        # Refresh to load relationships consistently
        await db.refresh(target, ["user"])
        needle = target.user.first_name
        items, total = await service.list_employees(
            db, tenant.id, q=needle, visible_employee_ids=None
        )
        ids = {e["id"] for e in items}
        assert target.id in ids
        assert total >= 1

    async def test_q_matches_last_name_case_insensitive(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        target = ds["employees"]["e2"]
        await db.refresh(target, ["user"])
        items, _ = await service.list_employees(
            db, tenant.id, q=target.user.last_name.upper(), visible_employee_ids=None
        )
        assert target.id in {e["id"] for e in items}

    async def test_q_matches_full_name(self, db: AsyncSession, tenant, filter_dataset):
        ds = filter_dataset
        target = ds["employees"]["e3"]
        await db.refresh(target, ["user"])
        full = f"{target.user.first_name} {target.user.last_name}"
        items, _ = await service.list_employees(
            db, tenant.id, q=full, visible_employee_ids=None
        )
        assert target.id in {e["id"] for e in items}

    async def test_q_matches_email_fragment(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        target = ds["employees"]["e4"]
        await db.refresh(target, ["user"])
        # Take a unique slice from the auto-generated email
        fragment = target.user.email.split("@")[0]
        items, _ = await service.list_employees(
            db, tenant.id, q=fragment, visible_employee_ids=None
        )
        assert target.id in {e["id"] for e in items}

    async def test_q_matches_position_title(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        """HRP-1067: the global search finds a colleague by job title, and
        it now asks the server instead of filtering one loaded page."""
        ds = filter_dataset
        items, total = await service.list_employees(
            db, tenant.id, q="be SENIOR", visible_employee_ids=None
        )
        assert {e["id"] for e in items} == {ds["employees"]["e3"].id}
        assert total == 1

    async def test_q_no_match_returns_empty(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        items, total = await service.list_employees(
            db, tenant.id, q="definitely-not-a-real-name-zzz", visible_employee_ids=None
        )
        assert items == []
        assert total == 0

    async def test_q_works_across_pages(self, db: AsyncSession, tenant, filter_dataset):
        """The bug fix: a match on page 2 must be returned even when limit=1."""
        ds = filter_dataset
        target = ds["employees"]["e3"]
        await db.refresh(target, ["user"])
        items, total = await service.list_employees(
            db,
            tenant.id,
            skip=0,
            limit=1,
            q=target.user.last_name,
            visible_employee_ids=None,
        )
        assert total == 1
        assert items[0]["id"] == target.id

    async def test_q_combines_with_other_filters(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        """q AND status — search restricted by status filter."""
        ds = filter_dataset
        target = ds["employees"]["e2"]  # active
        await db.refresh(target, ["user"])
        items, _ = await service.list_employees(
            db,
            tenant.id,
            q=target.user.first_name,
            status_filter=["terminated"],
            visible_employee_ids=None,
        )
        # e2 is active, so the terminated filter must exclude it.
        assert target.id not in {e["id"] for e in items}

    async def test_q_empty_string_returns_all(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        items_empty, total_empty = await service.list_employees(
            db, tenant.id, q="", visible_employee_ids=None
        )
        items_ws, _ = await service.list_employees(
            db, tenant.id, q="   ", visible_employee_ids=None
        )
        items_none, total_none = await service.list_employees(
            db, tenant.id, visible_employee_ids=None
        )
        assert total_empty == total_none == 4
        assert {e["id"] for e in items_empty} == {e["id"] for e in items_none}
        assert {e["id"] for e in items_ws} == {e["id"] for e in items_none}

    async def test_q_wildcards_match_literally(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        """HRP-1077: ``%`` and ``_`` in q are characters, not LIKE wildcards."""
        target = filter_dataset["employees"]["e4"]
        target.position_title = "Lead_QA 50%"
        await db.commit()
        for q in ("%", "_", "50%", "d_q"):
            items, total = await service.list_employees(
                db, tenant.id, q=q, visible_employee_ids=None
            )
            assert {e["id"] for e in items} == {target.id}, q
            assert total == 1, q
        # A wildcard ``_`` would stand for the space in "FE Junior".
        _, total = await service.list_employees(
            db, tenant.id, q="fe_junior", visible_employee_ids=None
        )
        assert total == 0


class TestPositionSearchWildcards:
    async def test_search_wildcards_match_literally(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        """HRP-1077: the positions list, same rule on ``icontains``."""
        literal = await _mk_position(db, tenant.id, title="QA_Lead 100%")
        for search in ("%", "_", "a_l"):
            items, total = await position_service.list_positions(
                db, tenant.id, search=search
            )
            assert [p["id"] for p in items] == [literal.id], search
            assert total == 1, search
        _, total = await position_service.list_positions(
            db, tenant.id, search="fe_junior"
        )
        assert total == 0


class TestListEmployeesIssueFilter:
    """HRP-638: ``?issue=`` selects the cohort the dashboard just counted."""

    async def test_stale_assessment_selects_the_never_assessed(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        items, total = await service.list_employees(
            db, tenant.id, issue=["assessment_stale"], visible_employee_ids=None
        )
        ids = {e["id"] for e in items}
        # Nobody in the dataset has an assessment, so every active row is stale
        # and the terminated one stays out — the loop is about active people.
        assert ds["employees"]["e1"].id in ids
        assert total == sum(
            1 for e in ds["employees"].values() if e.status == "active"
        )

    async def test_unknown_code_matches_nobody(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        items, total = await service.list_employees(
            db, tenant.id, issue=["not_a_real_code"], visible_employee_ids=None
        )
        assert (items, total) == ([], 0)

    async def test_several_codes_or_together(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        _, only_stale = await service.list_employees(
            db, tenant.id, issue=["assessment_stale"], visible_employee_ids=None
        )
        _, with_gaps = await service.list_employees(
            db,
            tenant.id,
            issue=["assessment_stale", "competence_gap"],
            visible_employee_ids=None,
        )
        # No gaps exist in this dataset, so the union adds nobody — but it must
        # not drop anyone either (OR, not AND).
        assert with_gaps == only_stale

    async def test_issue_filter_intersects_the_read_scope(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        target = ds["employees"]["e1"]
        items, total = await service.list_employees(
            db,
            tenant.id,
            visible_employee_ids={target.id},
            issue=["assessment_stale"],
        )
        assert total == 1
        assert items[0]["id"] == target.id

    async def test_empty_scope_short_circuits(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        items, total = await service.list_employees(
            db, tenant.id, visible_employee_ids=set(), issue=["assessment_stale"]
        )
        assert (items, total) == ([], 0)

    async def test_with_alerts_renders_the_badges(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        ds = filter_dataset
        items, _ = await service.list_employees(
            db, tenant.id, with_alerts=True, visible_employee_ids=None
        )
        row = next(e for e in items if e["id"] == ds["employees"]["e1"].id)
        codes = [i["code"] for i in row["issues"]]
        assert "assessment_stale" in codes
        assert all(i["label"] for i in row["issues"])
        # ``alert`` keeps its old contract: hygiene codes only, never a
        # development-loop one.
        if row["alert"]:
            assert row["alert"]["code"] not in issues.ISSUE_CODES

    async def test_issues_are_absent_without_the_flag(
        self, db: AsyncSession, tenant, filter_dataset
    ):
        items, _ = await service.list_employees(
            db, tenant.id, visible_employee_ids=None
        )
        assert all(e["issues"] == [] for e in items)
