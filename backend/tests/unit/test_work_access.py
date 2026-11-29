"""HRP-810: who reads and who edits a Coverage container - the section's
managers, the owner, the access rules and the people on the steps; a
stranger gets nothing, not even a 403 that confirms the process exists."""

from __future__ import annotations

import inspect
import uuid
from datetime import date

import pytest
from app.core.errors import AppError
from app.core.sections import SECTIONS_BY_CODE
from app.main import app
from app.modules.employee.models import Employee
from app.modules.primitives import catalog_data
from app.modules.primitives.catalog_data import CATALOG_VERSION
from app.modules.work import access
from app.modules.work.models import (
    WorkContainer,
    WorkContainerAccessRule,
    WorkStep,
    WorkStepExecutor,
)
from sqlalchemy import select, update

from tests.unit.test_coverage_matching import _employee
from tests.unit.test_section_gate import _save
from tests.unit.test_work_containers import _user_with_role


async def _container(db, tenant, *, visibility="restricted", owner_id=None):
    row = WorkContainer(
        tenant_id=tenant.id,
        type="process",
        title=f"Process {uuid.uuid4().hex[:6]}",
        visibility=visibility,
        owner_id=owner_id,
        catalog_version=CATALOG_VERSION,
    )
    db.add(row)
    await db.commit()
    return row


_COVERAGE_DEFAULTS = SECTIONS_BY_CODE[access.SECTION].defaults


def _actor(
    tenant, *, codes=("employee",), user_id=None, employee_id=None, position_id=None
):
    return access.Actor(
        user_id=user_id or uuid.uuid4(),
        tenant_id=tenant.id,
        # HRP-821: who manages the section is the matrix's answer; these
        # roles reach ``manage`` on ``coverage`` by default.
        manage=any(_COVERAGE_DEFAULTS.get(code) == "manage" for code in codes),
        role_codes=tuple(codes),
        employee_id=employee_id,
        position_id=position_id,
    )


async def _visible(db, actor) -> set[uuid.UUID]:
    rows = await db.execute(
        select(WorkContainer.id).where(
            WorkContainer.tenant_id == actor.tenant_id, access.visible(actor)
        )
    )
    return set(rows.scalars())


class TestVisible:
    async def test_stranger_reads_only_company_wide(self, db, tenant):
        open_ = await _container(db, tenant, visibility="company")
        closed = await _container(db, tenant)
        assert await _visible(db, _actor(tenant)) == {open_.id}
        assert closed.id not in await _visible(db, _actor(tenant, codes=("manager",)))

    async def test_section_managers_read_everything(self, db, tenant):
        closed = await _container(db, tenant)
        for code in ("admin", "hr"):
            assert closed.id in await _visible(db, _actor(tenant, codes=(code,)))

    async def test_owner_reads_and_edits(self, db, tenant, user):
        closed = await _container(db, tenant, owner_id=user.id)
        owner = _actor(tenant, user_id=user.id)
        assert closed.id in await _visible(db, owner)
        assert access.level(owner, closed) == "edit"
        assert access.level(_actor(tenant, codes=("hr",)), closed) == "manage"
        assert access.level(_actor(tenant), closed) == "read"

    async def test_rules_by_role_position_and_employee(self, db, tenant, position):
        emp = await _employee(db, tenant, position=position)
        by_role = await _container(db, tenant)
        by_position = await _container(db, tenant)
        by_employee = await _container(db, tenant)
        db.add_all(
            [
                WorkContainerAccessRule(
                    tenant_id=tenant.id, container_id=by_role.id, role_code="manager"
                ),
                WorkContainerAccessRule(
                    tenant_id=tenant.id,
                    container_id=by_position.id,
                    position_id=position.id,
                ),
                WorkContainerAccessRule(
                    tenant_id=tenant.id, container_id=by_employee.id, employee_id=emp.id
                ),
            ]
        )
        await db.commit()
        assert await _visible(db, _actor(tenant, codes=("manager",))) == {by_role.id}
        assert await _visible(
            db, _actor(tenant, employee_id=emp.id, position_id=position.id)
        ) == {by_position.id, by_employee.id}

    async def test_step_executor_and_accountable_read(self, db, tenant):
        doer = await _employee(db, tenant, last_name="Doer")
        checker = await _employee(db, tenant, last_name="Checker")
        closed = await _container(db, tenant)
        step = WorkStep(
            tenant_id=tenant.id,
            container_id=closed.id,
            position=1,
            title="Release the payment",
            accountable_employee_id=checker.id,
        )
        db.add(step)
        await db.flush()
        # HRP-1197: one of several people who do the step.
        db.add(
            WorkStepExecutor(tenant_id=tenant.id, step_id=step.id, employee_id=doer.id)
        )
        await db.commit()
        for emp in (doer, checker):
            assert closed.id in await _visible(db, _actor(tenant, employee_id=emp.id))

    async def test_other_tenant_is_never_visible(self, db, tenant):
        from app.modules.company.models import Tenant

        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        foreign = await _container(db, other, visibility="company")
        assert foreign.id not in await _visible(db, _actor(tenant, codes=("admin",)))

    async def test_ensure_hides_then_refuses(self, db, tenant, user):
        closed = await _container(db, tenant, owner_id=user.id)
        with pytest.raises(AppError) as exc:
            await access.ensure(db, _actor(tenant), closed.id, edit=False)
        assert exc.value.status_code == 404
        await db.execute(
            update(WorkContainer)
            .where(WorkContainer.id == closed.id)
            .values(visibility="company")
        )
        await db.commit()
        reader = _actor(tenant)
        assert (await access.ensure(db, reader, closed.id, edit=False)).id == closed.id
        with pytest.raises(AppError) as exc:
            await access.ensure(db, reader, closed.id, edit=True)
        assert exc.value.status_code == 403
        owner = _actor(tenant, user_id=user.id)
        assert (await access.ensure(db, owner, closed.id, edit=True)).id == closed.id


# The guard each route must carry - a read route drifting onto an edit
# guard, or a paid route onto a read one, fails here rather than in review.
EXPECTED_GUARDS = {
    "list_containers": "current_actor",
    "create_container": "manage_actor",
    "get_container": "read_container",
    "update_container": "edit_container",
    "delete_container": "manage_actor",
    "accept_container": "edit_container",
    "get_container_access": "edit_container",
    "set_container_access": "edit_container",
    "list_people": "edit_container",
    "list_steps": "read_container",
    "create_step": "edit_container",
    "reorder_steps": "edit_container",
    "update_step": "edit_step",
    "delete_step": "edit_step",
    "set_step_primitives": "edit_step",
    "remove_step_primitive": "edit_step",
    "confirm_step_primitive": "edit_step",
    "reclassify_step": "edit_step",
    # HRP-1197: the assign dialog's ranked list, for the editors.
    "list_step_people": "edit_step",
    "get_coverage": "read_container",
    "list_gaps": "read_container",
    "create_hire_need": "manage_actor",
    # HRP-801: the vacancy's and the card's own guards decide who asks;
    # the actor only decides whether the title links.
    "get_vacancy_origin": "current_actor",
    "get_talent_card_origin": "current_actor",
    "generate_step_skill": "edit_step",
    "get_step_skill": "read_step",
    "download_step_skill": "read_step",
    "download_agent_bundle": "read_container",
    "create_session": "current_actor",
    "latest_session": "read_container",
    "get_session": "read_session",
    "apply_session": "edit_session",
    "cancel_session": "edit_session",
}
GUARDS = set(EXPECTED_GUARDS.values())
# Guarded in the body: the list filters by the predicate, a new run names its
# container in the payload.
BODY_GUARDED = {
    "list_containers": "access.visible(",
    "create_session": "access.ensure(db, actor, data.container_id, edit=True)",
}


def test_every_work_route_carries_its_access_guard():
    seen, wrong = set(), []
    for route in app.routes:
        endpoint = getattr(route, "endpoint", None)
        if getattr(endpoint, "__module__", "") != "app.modules.work.router":
            continue
        name = endpoint.__name__
        seen.add(name)
        guards = {d.call.__name__ for d in route.dependant.dependencies if d.call}
        if guards & GUARDS != {EXPECTED_GUARDS.get(name)}:
            wrong.append(f"{name}: {sorted(guards & GUARDS)}")
        marker = BODY_GUARDED.get(name)
        if marker and marker not in inspect.getsource(endpoint):
            wrong.append(f"{name}: no {marker!r} in the body")
    assert not wrong, f"/api/work routes with the wrong access guard: {wrong}"
    assert seen == set(EXPECTED_GUARDS), seen ^ set(EXPECTED_GUARDS)


async def _person(db, tenant, code, position=None):
    user, token = await _user_with_role(db, tenant, code)
    emp = Employee(
        user_id=user.id,
        tenant_id=tenant.id,
        hire_date=date(2024, 1, 1),
        position_id=position.id if position else None,
    )
    db.add(emp)
    await db.commit()
    return user, emp, {"Authorization": f"Bearer {token}"}


class TestHttpMatrix:
    async def test_reader_owner_stranger_and_manager(
        self, client, auth_client, db, tenant
    ):
        await db.execute(catalog_data.seed_insert())
        await db.commit()
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Payroll run"}
        )
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        assert created.json()["my_access"] == "manage"
        step = await auth_client.post(
            f"/api/work/containers/{cid}/steps", json={"title": "Approve the payroll"}
        )
        sid = step.json()["id"]

        owner, _, owner_h = await _person(db, tenant, "employee")
        _, executor_emp, executor_h = await _person(db, tenant, "employee")
        _, _, manager_h = await _person(db, tenant, "manager")
        _, _, stranger_h = await _person(db, tenant, "employee")
        handed = await auth_client.patch(
            f"/api/work/containers/{cid}", json={"owner_id": str(owner.id)}
        )
        assert handed.status_code == 200, handed.text

        # A stranger learns nothing, not even that the process exists.
        listed = await client.get("/api/work/containers", headers=stranger_h)
        assert listed.status_code == 200 and listed.json()["items"] == []
        for path in (
            f"/api/work/containers/{cid}",
            f"/api/work/containers/{cid}/steps",
            f"/api/work/containers/{cid}/coverage",
            f"/api/work/containers/{cid}/gaps",
            f"/api/work/containers/{cid}/decomposition/latest",
            f"/api/work/steps/{sid}/skill",
        ):
            got = await client.get(path, headers=stranger_h)
            assert got.status_code == 404, path
        hidden = await client.patch(
            f"/api/work/steps/{sid}", json={"title": "x"}, headers=stranger_h
        )
        assert hidden.status_code == 404

        # The owner edits, but neither deletes nor hands the process over.
        got = await client.get(f"/api/work/containers/{cid}", headers=owner_h)
        assert got.status_code == 200 and got.json()["my_access"] == "edit"
        edited = await client.patch(
            f"/api/work/steps/{sid}", json={"title": "Approve"}, headers=owner_h
        )
        assert edited.status_code == 200, edited.text
        for refused in (
            client.patch(
                f"/api/work/containers/{cid}", json={"owner_id": None}, headers=owner_h
            ),
            client.delete(f"/api/work/containers/{cid}", headers=owner_h),
            client.post(
                f"/api/work/containers/{cid}/gaps/hire-need",
                json={"step_ids": [sid], "label": "hire"},
                headers=owner_h,
            ),
        ):
            assert (await refused).status_code == 403

        # A rule naming the role gives a manager read, not edit.
        db.add(
            WorkContainerAccessRule(
                tenant_id=tenant.id, container_id=uuid.UUID(cid), role_code="manager"
            )
        )
        await db.commit()
        got = await client.get(f"/api/work/containers/{cid}", headers=manager_h)
        assert got.status_code == 200 and got.json()["my_access"] == "read"
        refused = await client.patch(
            f"/api/work/steps/{sid}", json={"title": "x"}, headers=manager_h
        )
        assert refused.status_code == 403

        # Doing a step is enough to read the process.
        assigned = await auth_client.patch(
            f"/api/work/steps/{sid}",
            json={"executor_employee_ids": [str(executor_emp.id)]},
        )
        assert assigned.status_code == 200, assigned.text
        listed = await client.get("/api/work/containers", headers=executor_h)
        assert [c["id"] for c in listed.json()["items"]] == [cid]
        assert listed.json()["items"][0]["my_access"] == "read"


    async def test_the_matrix_decides_who_manages_the_section(
        self, client, auth_client, db, tenant
    ):
        # HRP-821: ``manage`` on ``coverage`` replaced the admin/hr constant,
        # so the tenant moves it - away from hr, over to the managers - and
        # both the container reads and the privileged routes follow.
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Severance"}
        )
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        _, _, hr_h = await _person(db, tenant, "hr")
        _, _, manager_h = await _person(db, tenant, "manager")

        assert (await client.get(f"/api/work/containers/{cid}", headers=hr_h)).status_code == 200
        assert (await client.get(f"/api/work/containers/{cid}", headers=manager_h)).status_code == 404

        await _save(auth_client, levels={"coverage": {"hr": "view", "manager": "manage"}})

        # hr still reads every process (HRP-810 REDO: admins and HR see
        # them all), but only reads - managing the section moved away.
        got = await client.get(f"/api/work/containers/{cid}", headers=hr_h)
        assert got.status_code == 200 and got.json()["my_access"] == "read"
        refused = await client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Payroll"}, headers=hr_h
        )
        assert refused.status_code == 403
        me = await client.get("/api/auth/me", headers=hr_h)
        assert me.json()["sections"]["coverage"] == "view"

        # The managers manage it, with no process of their own to start from.
        assert (await client.get(f"/api/work/containers/{cid}", headers=manager_h)).status_code == 200
        started = await client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Payroll"}, headers=manager_h
        )
        assert started.status_code == 201, started.text
        me = await client.get("/api/auth/me", headers=manager_h)
        assert me.json()["sections"]["coverage"] == "manage"

        # ... but Coverage does not hand them a section the matrix keeps
        # closed: a hire need is Recruitment's record, and `manager` reads
        # Recruitment without managing it.
        step = await auth_client.post(
            f"/api/work/containers/{cid}/steps", json={"title": "Sign off"}
        )
        blocked = await client.post(
            f"/api/work/containers/{cid}/gaps/hire-need",
            json={"step_ids": [step.json()["id"]], "label": "Payroll clerk"},
            headers=manager_h,
        )
        assert blocked.status_code == 403

    @pytest.mark.parametrize(
        ("levels", "expected"),
        [
            # The defaults: admin and hr manage the section.
            ({}, {"admin": "manage", "hr": "manage", "manager": None, "employee": None}),
            # HRP-810 REDO: lowered to ``view``, admin and hr still read every
            # process - the list, its total and the card - without a rule;
            # the matrix sets how much they may do there, not whether they see.
            (
                {"admin": "view", "hr": "view"},
                {"admin": "read", "hr": "read", "manager": None, "employee": None},
            ),
        ],
    )
    async def test_admin_and_hr_read_every_process(
        self, client, auth_client, db, tenant, levels, expected
    ):
        created = await auth_client.post(
            "/api/work/containers",
            json={"description": "Test process", "type": "process", "title": "Severance"},
        )
        cid = created.json()["id"]
        heads = {code: (await _person(db, tenant, code))[2] for code in expected}
        if levels:
            await _save(auth_client, levels={"coverage": levels})
        for code, level in expected.items():
            listed = (await client.get("/api/work/containers", headers=heads[code])).json()
            got = await client.get(f"/api/work/containers/{cid}", headers=heads[code])
            if level is None:
                assert listed == {"items": [], "total": 0}, code
                assert got.status_code == 404, code
            else:
                assert [c["id"] for c in listed["items"]] == [cid], code
                assert listed["total"] == 1, code
                assert got.status_code == 200 and got.json()["my_access"] == level, code

    async def test_the_platform_admin_manages_every_process(self, client, auth_client, db, tenant):
        # The matrix answers ``manage`` on every section for
        # ``platform_admin`` (core/sections.py), and Coverage now reads the
        # matrix - so the support account is not stopped by a restricted
        # process the way a tenant role without the section is.
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Compensation"}
        )
        cid = created.json()["id"]
        _, _, platform_h = await _person(db, tenant, "platform_admin")
        got = await client.get(f"/api/work/containers/{cid}", headers=platform_h)
        assert got.status_code == 200 and got.json()["my_access"] == "manage"


class TestAccessApi:
    async def test_rules_history_and_owner(
        self, client, auth_client, db, tenant, user, position
    ):
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Severance"}
        )
        body = created.json()
        cid = body["id"]
        assert body["visibility"] == "restricted"
        assert body["owner_id"] == str(user.id)

        emp = await _employee(db, tenant, last_name="Reviewer")
        position_title = position.title
        saved = await auth_client.put(
            f"/api/work/containers/{cid}/access",
            json={
                "visibility": "company",
                "rules": [
                    {"role_code": "manager"},
                    {"position_id": str(position.id)},
                    {"employee_id": str(emp.id)},
                    {"role_code": "manager"},
                ],
            },
        )
        assert saved.status_code == 200, saved.text
        state = saved.json()
        assert state["visibility"] == "company"
        labels = {
            (r["role_code"], r["position_id"], r["employee_id"]): r["label"]
            for r in state["rules"]
        }
        assert labels == {
            ("manager", None, None): None,
            (None, str(position.id), None): position_title,
            (None, None, str(emp.id)): "Jane Reviewer",
        }
        # One save writes these in one statement; clock_timestamp() may tie,
        # so compare the set of actions, not their order.
        assert sorted(e["action"] for e in state["history"]) == [
            "rule_added",
            "rule_added",
            "rule_added",
            "visibility_changed",
        ]

        again = await auth_client.put(
            f"/api/work/containers/{cid}/access",
            json={"visibility": "company", "rules": [{"role_code": "manager"}]},
        )
        assert again.status_code == 200, again.text
        removed = [e for e in again.json()["history"] if e["action"] == "rule_removed"]
        assert {e["payload"]["label"] for e in removed} == {
            position_title,
            "Jane Reviewer",
        }

        for bad in (
            {
                "visibility": "company",
                "rules": [{"role_code": "manager", "employee_id": str(emp.id)}],
            },
            {"visibility": "company", "rules": [{}]},
            {"visibility": "company", "rules": [{"position_id": str(uuid.uuid4())}]},
            {"visibility": "company", "rules": [{"role_code": "admin"}]},
        ):
            refused = await auth_client.put(
                f"/api/work/containers/{cid}/access", json=bad
            )
            assert refused.status_code == 422, bad
        # The refusals rolled back the shared session and expired the fixtures.
        await db.refresh(tenant)

        new_owner, owner_emp, owner_h = await _person(db, tenant, "employee")
        handed = await auth_client.patch(
            f"/api/work/containers/{cid}", json={"owner_id": str(new_owner.id)}
        )
        assert handed.status_code == 200, handed.text
        # The owner configures access; a reader does not see the panel.
        mine = await client.get(f"/api/work/containers/{cid}/access", headers=owner_h)
        assert mine.status_code == 200, mine.text
        assert mine.json()["history"][0]["action"] == "owner_changed"
        owner = mine.json()["owner"]
        assert owner["user_id"] == str(new_owner.id)
        assert owner["name"] == "Employee User"
        assert owner["status"] == "active"
        assert owner["active"] is True
        # HRP-810 REDO: the same summary on the list and the detail, for the
        # Owner column.
        listed = await auth_client.get("/api/work/containers")
        in_list = next(i for i in listed.json()["items"] if i["id"] == cid)
        assert in_list["owner"] == owner
        detail = await auth_client.get(f"/api/work/containers/{cid}")
        assert detail.json()["owner"] == owner
        _, _, reader_h = await _person(db, tenant, "employee")
        panel = await client.get(f"/api/work/containers/{cid}/access", headers=reader_h)
        assert panel.status_code == 403

        owner_emp.status = "on_leave"
        await db.commit()
        away = await auth_client.get(f"/api/work/containers/{cid}/access")
        assert away.json()["owner"]["status"] == "on_leave"
        assert away.json()["owner"]["active"] is True

        # A switched-off account is not with the company, whatever the card
        # says: the card's status stays on the chip, ``active`` goes False.
        new_owner.is_active = False
        await db.commit()
        off = await auth_client.get(f"/api/work/containers/{cid}/access")
        assert off.json()["owner"]["status"] == "on_leave"
        assert off.json()["owner"]["active"] is False
        new_owner.is_active = True
        await db.commit()

        owner_emp.status = "terminated"
        await db.commit()
        left = await auth_client.get(f"/api/work/containers/{cid}/access")
        assert left.json()["owner"]["status"] == "terminated"
        assert left.json()["owner"]["active"] is False
        listed = await auth_client.get("/api/work/containers")
        in_list = next(i for i in listed.json()["items"] if i["id"] == cid)
        assert in_list["owner"]["status"] == "terminated"

    async def test_access_change_keeps_an_accepted_breakdown(self, auth_client):
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Month end"}
        )
        cid = created.json()["id"]
        step = await auth_client.post(
            f"/api/work/containers/{cid}/steps", json={"title": "Close the books"}
        )
        assert step.status_code == 201, step.text
        accepted = await auth_client.post(f"/api/work/containers/{cid}/accept")
        assert accepted.status_code == 200, accepted.text
        opened = await auth_client.put(
            f"/api/work/containers/{cid}/access",
            json={"visibility": "company", "rules": []},
        )
        assert opened.status_code == 200, opened.text
        got = await auth_client.get(f"/api/work/containers/{cid}")
        assert got.json()["status"] == "active"


class TestMeSections:
    async def test_coverage_section_follows_reads(
        self, client, auth_client, db, tenant
    ):
        me = await auth_client.get("/api/auth/me")
        assert me.json()["sections"]["coverage"] == "manage"
        _, _, employee_h = await _person(db, tenant, "employee")
        me = await client.get("/api/auth/me", headers=employee_h)
        assert "coverage" not in me.json()["sections"]
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Onboarding"}
        )
        opened = await auth_client.put(
            f"/api/work/containers/{created.json()['id']}/access",
            json={"visibility": "company", "rules": []},
        )
        assert opened.status_code == 200, opened.text
        me = await client.get("/api/auth/me", headers=employee_h)
        assert me.json()["sections"]["coverage"] == "view"


class TestReviewFollowUps:
    """Paths the first matrix left open: paid and panel routes per actor,
    runs and downloads of a hidden process, rules and assignments opening
    the section, and what a reader without HR data sees on coverage."""

    async def test_owner_reader_and_stranger_on_the_other_routes(
        self, client, auth_client, db, tenant, position
    ):
        from app.modules.work.models import WorkDecompositionSession

        await db.execute(catalog_data.seed_insert())
        await db.commit()
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Bonus pool"}
        )
        cid = created.json()["id"]
        step = await auth_client.post(
            f"/api/work/containers/{cid}/steps",
            json={"title": "Decide the split", "primitive_codes": ["P6"]},
        )
        sid = step.json()["id"]
        owner, _, owner_h = await _person(db, tenant, "employee")
        _, reader_emp, reader_h = await _person(db, tenant, "employee", position)
        _, doer_emp, doer_h = await _person(db, tenant, "employee")
        _, _, stranger_h = await _person(db, tenant, "employee")
        await auth_client.patch(
            f"/api/work/containers/{cid}", json={"owner_id": str(owner.id)}
        )
        run = WorkDecompositionSession(
            tenant_id=tenant.id,
            user_id=owner.id,
            container_id=uuid.UUID(cid),
            prompt_version="test",
            status="error",
        )
        db.add(run)
        await db.commit()
        run_id = run.id

        # A stranger: every door of the hidden process is a 404.
        for method, path, body in (
            ("get", f"/api/work/decomposition/sessions/{run_id}", None),
            ("get", f"/api/work/steps/{sid}/skill/download", None),
            ("post", "/api/work/decomposition/sessions", {"container_id": cid}),
            ("get", f"/api/work/containers/{cid}/people", None),
        ):
            got = await client.request(method, path, json=body, headers=stranger_h)
            assert got.status_code == 404, (method, path, got.text)

        # The owner runs the panel and accepts; the people list is theirs too.
        assert (
            await client.put(
                f"/api/work/containers/{cid}/access",
                json={
                    "visibility": "restricted",
                    "rules": [{"position_id": str(position.id)}],
                },
                headers=owner_h,
            )
        ).status_code == 200
        people = await client.get(f"/api/work/containers/{cid}/people", headers=owner_h)
        assert people.status_code == 200
        assert str(reader_emp.id) in {p["employee_id"] for p in people.json()}
        assert (
            await client.post(f"/api/work/containers/{cid}/accept", headers=owner_h)
        ).status_code == 200

        # The position rule, end to end: the reader reads, the panel stays shut.
        assert (
            await client.get(f"/api/work/containers/{cid}", headers=reader_h)
        ).status_code == 200
        me = await client.get("/api/auth/me", headers=reader_h)
        assert me.json()["sections"]["coverage"] == "view"
        for method, path, body in (
            (
                "put",
                f"/api/work/containers/{cid}/access",
                {"visibility": "company", "rules": []},
            ),
            ("get", f"/api/work/containers/{cid}/people", None),
            ("post", "/api/work/decomposition/sessions", {"container_id": cid}),
        ):
            got = await client.request(method, path, json=body, headers=reader_h)
            assert got.status_code == 403, (method, path, got.text)

        # An assignment opens the section. The assignee reads their own card
        # (what they lack included, as access_scope has it); a reader with no
        # HR scope sees the assignee but not what they lack.
        assert "coverage" not in (
            await client.get("/api/auth/me", headers=doer_h)
        ).json()["sections"]
        assigned = await auth_client.patch(
            f"/api/work/steps/{sid}",
            json={"executor_employee_ids": [str(doer_emp.id)]},
        )
        assert assigned.status_code == 200, assigned.text
        assert (await client.get("/api/auth/me", headers=doer_h)).json()["sections"][
            "coverage"
        ] == "view"
        full = (await auth_client.get(f"/api/work/containers/{cid}/coverage")).json()
        row = next(r for r in full["steps"] if r["step_id"] == sid)
        assert row["human"]["label"] == "assigned"
        assert row["human"]["missing_codes"] == ["P6"]
        seen = (
            await client.get(f"/api/work/containers/{cid}/coverage", headers=doer_h)
        ).json()
        row = next(r for r in seen["steps"] if r["step_id"] == sid)
        assert row["human"]["employee_id"] == str(doer_emp.id)
        assert row["human"]["missing_codes"] == ["P6"]
        seen = (
            await client.get(f"/api/work/containers/{cid}/coverage", headers=reader_h)
        ).json()
        row = next(r for r in seen["steps"] if r["step_id"] == sid)
        assert row["human"]["employee_id"] == str(doer_emp.id)
        assert row["human"]["missing_codes"] == []

        # An archived process still gets a new owner.
        assert (
            await auth_client.patch(
                f"/api/work/containers/{cid}", json={"status": "archived"}
            )
        ).status_code == 200
        handed = await auth_client.patch(
            f"/api/work/containers/{cid}", json={"owner_id": None}
        )
        assert handed.status_code == 200, handed.text

    async def test_on_leave_is_still_with_the_company(self, auth_client, db, tenant):
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Parental leave"}
        )
        cid = created.json()["id"]
        owner, owner_emp, _ = await _person(db, tenant, "employee")
        owner_emp.status = "on_leave"
        await db.commit()
        handed = await auth_client.patch(
            f"/api/work/containers/{cid}", json={"owner_id": str(owner.id)}
        )
        assert handed.status_code == 200, handed.text
        saved = await auth_client.put(
            f"/api/work/containers/{cid}/access",
            json={
                "visibility": "restricted",
                "rules": [{"employee_id": str(owner_emp.id)}],
            },
        )
        assert saved.status_code == 200, saved.text
        state = saved.json()
        assert state["owner"]["active"] is True
        change = next(e for e in state["history"] if e["action"] == "owner_changed")
        assert change["payload"]["to_name"] == "Employee User"


async def test_history_never_names_a_stranger(db, tenant):
    """The names on the panel are resolved within the tenant: an actor id
    from anywhere else stays unnamed, as an unknown rule target does."""
    from app.modules.company.models import Tenant
    from app.modules.work import service
    from app.modules.work.models import WorkContainerAccessLog

    other = Tenant(
        name=f"Other {uuid.uuid4().hex[:6]}", slug=f"other-{uuid.uuid4().hex[:8]}"
    )
    db.add(other)
    await db.commit()
    stranger, _ = await _user_with_role(db, other, "employee")
    container = await _container(db, tenant)
    db.add(
        WorkContainerAccessLog(
            tenant_id=tenant.id,
            container_id=container.id,
            actor_id=stranger.id,
            action="visibility_changed",
            payload={},
        )
    )
    await db.commit()
    state = await service.get_container_access(db, tenant.id, container.id)
    assert [e["actor_name"] for e in state["history"]] == [None]


def test_redact_people_keeps_verdicts_and_assignees():
    from app.modules.work import coverage

    assignee = {
        "employee_id": "e1",
        "name": "A",
        "position": None,
        "label": "assigned",
        "missing_codes": ["P6"],
    }
    matched = {
        "employee_id": "e2",
        "name": "B",
        "position": "Controller",
        "label": "assessed",
        "missing_codes": [],
    }
    result = {
        "steps": [
            {
                "verdict": "human",
                "human": assignee,
                "human_backup": False,
                "executors": [assignee],
                "candidates": [],
            },
            {
                "verdict": "agent",
                "human": matched,
                "human_backup": True,
                "executors": [],
                "candidates": [matched],
            },
            {
                "verdict": "gap",
                "human": None,
                "human_backup": False,
                "executors": [],
                "candidates": [],
            },
        ]
    }
    steps = coverage.redact_people(result, visible=set())["steps"]
    assert steps[0]["human"] == {**assignee, "missing_codes": []}
    assert steps[0]["executors"] == [{**assignee, "missing_codes": []}]
    assert steps[1]["human"] is None and steps[1]["human_backup"] is False
    assert [s["verdict"] for s in steps] == ["human", "agent", "gap"]


def test_redact_people_keeps_the_status():
    # HRP-1020 REDO (QA 30.10): leave shows to every reader of the section,
    # ``view`` as ``manage`` - with nobody in the reader's HR scope too. The
    # scope still drops what comes from assessments, not the status.
    from app.modules.work import coverage

    def person(eid, status, label="assigned"):
        return {"employee_id": eid, "name": eid, "position": None, "label": label,
                "missing_codes": [], "status": status}

    result = {
        "steps": [
            {"verdict": "human", "human": person("e1", "on_leave"), "human_backup": False,
             "executors": [person("e1", "on_leave")],
             "candidates": [],
             "accountable": person("e2", "on_leave")},
            {"verdict": "human", "human": person("e3", "terminated"), "human_backup": False,
             "executors": [person("e3", "terminated")],
             "candidates": [],
             "accountable": person("e4", "on_leave")},
        ]
    }
    steps = coverage.redact_people(result, visible=set())["steps"]
    assert steps[0]["human"]["status"] == "on_leave"
    assert steps[0]["accountable"]["status"] == "on_leave"
    assert steps[1]["human"]["status"] == "terminated"
    assert steps[1]["accountable"]["status"] == "on_leave"


async def test_owner_on_leave_reads_as_on_leave(db, tenant):
    from app.modules.work import service as work_service

    user, emp, _ = await _person(db, tenant, "employee")
    emp.status = "on_leave"
    await db.commit()
    shown = await work_service.owner_summaries(db, tenant.id, {user.id})
    assert shown[user.id]["status"] == "on_leave" and shown[user.id]["active"] is True


def test_redact_people_keeps_a_colleague_within_the_reader_scope():
    from app.modules.work import coverage

    matched = {
        "employee_id": "e2",
        "name": "B",
        "position": None,
        "label": "assessed",
        "missing_codes": [],
    }
    assignee = {
        "employee_id": "e1",
        "name": "A",
        "position": None,
        "label": "assigned",
        "missing_codes": ["P6"],
    }

    # HRP-1197: a second executor, inside the scope.
    other = {**assignee, "employee_id": "e3", "name": "C"}

    def payload():
        return {
            "steps": [
                {
                    "verdict": "agent",
                    "human": dict(matched),
                    "human_backup": True,
                    "executors": [],
                    "candidates": [dict(matched)],
                },
                {
                    "verdict": "human",
                    "human": dict(assignee),
                    "human_backup": False,
                    "executors": [dict(assignee), dict(other)],
                    "candidates": [],
                },
            ]
        }

    # A manager whose subtree holds both reads them as admin / hr would.
    steps = coverage.redact_people(payload(), visible={"e1", "e2"})["steps"]
    assert steps[0]["human"] == matched and steps[0]["human_backup"] is True
    assert steps[1]["human"] == assignee
    # Outside the subtree the match is dropped and the assignee's gaps hidden;
    # each executor is judged on their own.
    steps = coverage.redact_people(payload(), visible={"e3"})["steps"]
    assert steps[0]["human"] is None and steps[0]["human_backup"] is False
    assert steps[1]["human"] == {**assignee, "missing_codes": []}
    assert steps[1]["executors"] == [{**assignee, "missing_codes": []}, other]


class TestReaderScope:
    async def test_an_owner_at_view_sees_who_is_on_leave(
        self, client, auth_client, db, tenant
    ):
        """With the terminated already out of the list, ``assignable`` is the
        leave status; HRP-1020 REDO: an owner the matrix leaves at ``view``
        reads it as the section's managers do."""
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Rota"}
        )
        cid = created.json()["id"]
        owner, _, owner_h = await _person(db, tenant, "employee")
        _, away_emp, _ = await _person(db, tenant, "employee")
        away_emp.status = "on_leave"
        await db.commit()
        await auth_client.patch(
            f"/api/work/containers/{cid}", json={"owner_id": str(owner.id)}
        )
        as_admin = await auth_client.get(f"/api/work/containers/{cid}/people")
        flags = {p["employee_id"]: p["assignable"] for p in as_admin.json()}
        assert flags[str(away_emp.id)] is False
        as_owner = await client.get(
            f"/api/work/containers/{cid}/people", headers=owner_h
        )
        assert as_owner.status_code == 200, as_owner.text
        assert as_owner.json() == as_admin.json()

    async def test_only_a_manager_read_starts_a_mapping_run(
        self, client, auth_client, db, tenant
    ):
        """A plain reader's GET must not enqueue a model run over the
        tenant's competences; a manager's does (HRP-810)."""
        from unittest.mock import AsyncMock, patch

        from app.modules.work import coverage

        from tests.unit.test_coverage_matching import _competence

        await db.execute(catalog_data.seed_insert())
        await db.commit()
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Close"}
        )
        cid = created.json()["id"]
        await auth_client.post(
            f"/api/work/containers/{cid}/steps",
            json={"title": "Post the entries", "primitive_codes": ["P1"]},
        )
        await _competence(db, tenant.id, [], mapped=False)
        _, reader_emp, reader_h = await _person(db, tenant, "employee")
        await auth_client.put(
            f"/api/work/containers/{cid}/access",
            json={
                "visibility": "restricted",
                "rules": [{"employee_id": str(reader_emp.id)}],
            },
        )
        with patch.object(
            coverage, "_schedule_mapping", new=AsyncMock(return_value=True)
        ) as schedule:
            reader = await client.get(
                f"/api/work/containers/{cid}/coverage", headers=reader_h
            )
            assert reader.status_code == 200, reader.text
            assert reader.json()["mapping_pending"] is False
            schedule.assert_not_awaited()
            manager = await auth_client.get(f"/api/work/containers/{cid}/coverage")
            assert manager.json()["mapping_pending"] is True
            schedule.assert_awaited_once()


class TestLeaveFollowsTheSectionLevel:
    """HRP-1020 REDO (QA 30.10): the Coverage screen shows an assignee on
    leave at ``view`` as at ``manage``, under any role - the people on the
    rows stay the ones the reader saw before."""

    async def _away_on_a_step(self, auth_client, db, tenant) -> str:
        created = await auth_client.post(
            "/api/work/containers", json={"description": "Test process", "type": "process", "title": "Sign-off"}
        )
        cid = created.json()["id"]
        step = await auth_client.post(
            f"/api/work/containers/{cid}/steps", json={"title": "Approve"}
        )
        away = await _employee(db, tenant, last_name="Away", status="on_leave")
        step_id = uuid.UUID(step.json()["id"])
        await db.execute(
            update(WorkStep)
            .where(WorkStep.id == step_id)
            .values(accountable_employee_id=away.id)
        )
        db.add(
            WorkStepExecutor(tenant_id=tenant.id, step_id=step_id, employee_id=away.id)
        )
        await db.execute(
            update(WorkContainer)
            .where(WorkContainer.id == uuid.UUID(cid))
            .values(visibility="company")
        )
        await db.commit()
        return cid

    async def _statuses(self, client, cid, headers=None) -> tuple[str, str]:
        r = await client.get(f"/api/work/containers/{cid}/coverage", headers=headers)
        assert r.status_code == 200, r.text
        (row,) = r.json()["steps"]
        return row["human"]["status"], row["accountable"]["status"]

    async def test_a_manager_at_view_sees_leave_outside_the_subtree(
        self, client, auth_client, db, tenant
    ):
        cid = await self._away_on_a_step(auth_client, db, tenant)
        _, _, manager = await _person(db, tenant, "manager")
        assert await self._statuses(client, cid, manager) == ("on_leave", "on_leave")
        await _save(auth_client, levels={"coverage": {"manager": "manage"}})
        assert await self._statuses(client, cid, manager) == ("on_leave", "on_leave")

    async def test_admin_and_hr_lowered_to_view_still_see_leave(
        self, client, auth_client, db, tenant
    ):
        cid = await self._away_on_a_step(auth_client, db, tenant)
        _, _, hr = await _person(db, tenant, "hr")
        await _save(auth_client, levels={"coverage": {"admin": "view", "hr": "view"}})
        assert await self._statuses(client, cid, hr) == ("on_leave", "on_leave")
        assert await self._statuses(auth_client, cid) == ("on_leave", "on_leave")

    async def test_an_employee_at_view_sees_leave_and_no_more_people(
        self, client, auth_client, db, tenant
    ):
        cid = await self._away_on_a_step(auth_client, db, tenant)
        _, _, employee = await _person(db, tenant, "employee")
        r = await client.get(f"/api/work/containers/{cid}/coverage", headers=employee)
        (row,) = r.json()["steps"]
        assert row["human"]["status"] == "on_leave"
        assert row["accountable"]["status"] == "on_leave"
        # The status is the only thing that changed: what comes from
        # assessments stays within the reader's HR scope (HRP-810).
        assert row["human"]["label"] == "assigned" and row["human"]["missing_codes"] == []
        # ``none`` never reads Coverage at all, so nobody below ``view`` is
        # left to withhold leave from.
        await _save(auth_client, levels={"coverage": {"employee": "none"}})
        hidden = await client.get(f"/api/work/containers/{cid}/coverage", headers=employee)
        assert hidden.status_code == 403
