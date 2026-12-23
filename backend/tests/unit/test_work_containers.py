"""HRP-754: work containers and steps — the step lifecycle flips in the
service, accept pins the catalog version, reorder is one statement, and
the role and tenant gates of ``/api/work/*``."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password
from app.modules.auth.models import Role, User, user_roles
from app.modules.company.models import Tenant
from app.modules.primitives import catalog_data
from app.modules.work import service
from app.modules.work.models import WorkContainer, WorkStep
from app.modules.work.schemas import (
    ContainerCreate,
    ContainerUpdate,
    StepCreate,
    StepUpdate,
)
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit.test_coverage_matching import _employee


@pytest.fixture
async def primitives(db: AsyncSession):
    await db.execute(catalog_data.seed_insert())
    await db.commit()


async def _role(db: AsyncSession, code: str) -> Role:
    role = (await db.execute(select(Role).where(Role.code == code))).scalars().first()
    if role is None:
        role = Role(name=code.title(), code=code, is_system=True)
        db.add(role)
        await db.commit()
    return role


async def _user_with_role(
    db: AsyncSession, tenant: Tenant, code: str
) -> tuple[User, str]:
    role = await _role(db, code)
    u = User(
        email=f"{code}-{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password("testpass123"),
        first_name=code.title(),
        last_name="User",
        tenant_id=tenant.id,
        email_verified_at=datetime.now(UTC),
    )
    db.add(u)
    await db.commit()
    await db.execute(user_roles.insert().values(user_id=u.id, role_id=role.id))
    await db.commit()
    return u, create_access_token(str(u.id), str(tenant.id))


async def _container(db: AsyncSession, tenant, user, **overrides):
    data = ContainerCreate(
        type="process",
        title="Contract review",
        description="Legal reviews contracts",
        **overrides,
    )
    return await service.create_container(db, tenant.id, data, user_id=user.id)


async def _suggested_step(
    db: AsyncSession, container, position: int, title: str
) -> WorkStep:
    """A step the way apply_session writes it — straight from the model."""
    step = WorkStep(
        tenant_id=container.tenant_id,
        container_id=container.id,
        position=position,
        title=title,
        state="system_suggested",
    )
    db.add(step)
    await db.commit()
    await db.refresh(step)
    return step


class TestSteps:
    async def test_step_without_primitives_is_valid(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        step = await service.create_step(
            db,
            tenant.id,
            c.id,
            StepCreate(
                title="Signature by the authorised signatory",
                responsibility="regulatory",
                output_type="external_change",
            ),
        )
        assert step["primitive_codes"] == []
        assert step["position"] == 1
        # A step the tenant typed in is already the tenant's own.
        assert step["state"] == "tenant_edited"

    async def test_patch_flips_state_in_the_service(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "Intake with a structured form")
        updated = await service.update_step(
            db, tenant.id, step.id, StepUpdate(responsibility="formal")
        )
        assert updated["responsibility"] == "formal"
        assert updated["state"] == "tenant_edited"

    async def test_set_primitives_flips_state_and_rejects_unknown_codes(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "Check against the playbook")
        updated = await service.set_step_primitives(
            db, tenant.id, step.id, ["P2", "P1"]
        )
        # Catalog order, whatever order the caller sent.
        assert updated["primitive_codes"] == ["P1", "P2"]
        assert updated["state"] == "tenant_edited"

        with pytest.raises(HTTPException) as exc:
            await service.set_step_primitives(db, tenant.id, step.id, ["P1", "P99"])
        assert exc.value.status_code == 404

        # The unknown codes came from the request: the message names a few,
        # cut to a code's length, rather than mirroring what was sent.
        with pytest.raises(HTTPException) as exc:
            await service.set_step_primitives(
                db, tenant.id, step.id, [f"{i}{'x' * 500}" for i in range(20)]
            )
        assert exc.value.status_code == 404
        assert len(exc.value.params["codes"]) <= (
            service.UNKNOWN_CODES_ECHOED * (service.CODE_ECHO_MAX + 2)
        )

        cleared = await service.set_step_primitives(db, tenant.id, step.id, [])
        assert cleared["primitive_codes"] == []

    async def test_accept_flips_every_step_and_pins_catalog_version(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        await _suggested_step(db, c, 1, "Intake")
        edited = await _suggested_step(db, c, 2, "Triage")
        await service.update_step(
            db, tenant.id, edited.id, StepUpdate(title="Triage by risk")
        )
        c.catalog_version = "v0"
        await db.commit()

        accepted = await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        assert accepted.status == "active"
        assert accepted.catalog_version == catalog_data.CATALOG_VERSION
        states = {s["state"] for s in await service.list_steps(db, tenant.id, c.id)}
        assert states == {"accepted"}

    async def test_accept_needs_owner_or_manage_role(
        self, db, tenant, user, primitives
    ):
        owner, _ = await _user_with_role(db, tenant, "manager")
        c = await _container(db, tenant, user, owner_id=owner.id)
        await _suggested_step(db, c, 1, "one")
        with pytest.raises(HTTPException) as exc:
            await service.accept_container(
                db, tenant.id, c.id, user_id=uuid.uuid4(), can_manage=False
            )
        assert exc.value.status_code == 403
        accepted = await service.accept_container(
            db, tenant.id, c.id, user_id=owner.id, can_manage=False
        )
        assert accepted.status == "active"

    async def test_accept_refuses_an_empty_breakdown(
        self, db, tenant, user, primitives
    ):
        """``active`` means every step is accepted, so a container with no
        steps has nothing to say it about - and the last step leaving an
        active one takes the status with it."""
        c = await _container(db, tenant, user)
        with pytest.raises(HTTPException) as exc:
            await service.accept_container(
                db, tenant.id, c.id, user_id=user.id, can_manage=True
            )
        assert exc.value.status_code == 422
        assert exc.value.code == "work_container_accept_empty"

        step = await _suggested_step(db, c, 1, "one")
        accepted = await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        assert accepted.status == "active"
        await service.delete_step(db, tenant.id, step.id)
        await db.refresh(c)
        assert c.status == "draft"

    async def test_positions_close_up_after_a_delete(
        self, db, tenant, user, primitives
    ):
        """HRP-1280: the process screen numbers the steps by ``position``,
        the Steps tab by their order - a gap left by a delete read as "1, 3"
        on one and "1, 2" on the other. Not content: states stay."""
        c = await _container(db, tenant, user)
        s1 = await _suggested_step(db, c, 1, "one")
        s2 = await _suggested_step(db, c, 2, "two")
        s3 = await _suggested_step(db, c, 3, "three")

        await service.delete_step(db, tenant.id, s2.id)

        steps = await service.list_steps(db, tenant.id, c.id)
        assert [s["id"] for s in steps] == [s1.id, s3.id]
        assert [s["position"] for s in steps] == [1, 2]
        assert {s["state"] for s in steps} == {"system_suggested"}

    async def test_a_delete_and_an_append_at_once_keep_the_numbers(
        self, db, tenant, user, primitives, session_factory
    ):
        """HRP-1280 review: the renumbering after a delete takes the
        container's row lock, as an append does - otherwise the append reads
        the old ``max(position)`` while the delete closes the gap, and the
        new step lands past the end."""
        import asyncio

        c = await _container(db, tenant, user)
        steps = [await _suggested_step(db, c, n, f"step {n}") for n in (1, 2, 3)]
        tenant_id, container_id = tenant.id, c.id

        async def _delete() -> None:
            async with session_factory() as other:
                await service.delete_step(other, tenant_id, steps[0].id)

        async def _append() -> None:
            async with session_factory() as other:
                await service.create_step(
                    other, tenant_id, container_id, StepCreate(title="four")
                )

        await asyncio.gather(_delete(), _append())
        db.expire_all()  # the other sessions wrote the positions
        listed = await service.list_steps(db, tenant_id, container_id)
        assert [s["position"] for s in listed] == [1, 2, 3]

    async def test_two_deletes_of_one_step_at_once_answer_404_once(
        self, db, tenant, user, primitives, session_factory
    ):
        """HRP-1280 review: the second delete waits on the container's lock;
        by then the step is gone, and it says so rather than deleting
        nothing and answering as if it had."""
        import asyncio

        c = await _container(db, tenant, user)
        steps = [await _suggested_step(db, c, n, f"step {n}") for n in (1, 2, 3)]
        tenant_id = tenant.id

        async def _delete() -> str:
            async with session_factory() as other:
                try:
                    await service.delete_step(other, tenant_id, steps[1].id)
                except HTTPException as exc:
                    return str(exc.status_code)
                return "deleted"

        assert sorted(await asyncio.gather(_delete(), _delete())) == [
            "404",
            "deleted",
        ]

    async def test_reorder_renumbers_every_step(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        s1 = await _suggested_step(db, c, 1, "one")
        s2 = await _suggested_step(db, c, 2, "two")
        s3 = await _suggested_step(db, c, 3, "three")

        ordered = await service.reorder_steps(
            db, tenant.id, c.id, [s3.id, s1.id, s2.id]
        )

        assert [s["id"] for s in ordered] == [s3.id, s1.id, s2.id]
        assert [s["position"] for s in ordered] == [1, 2, 3]
        # Order is not content: the steps stay as the model suggested them.
        assert {s["state"] for s in ordered} == {"system_suggested"}

        with pytest.raises(HTTPException) as exc:
            await service.reorder_steps(db, tenant.id, c.id, [s1.id, s2.id])
        assert exc.value.status_code == 422

    async def test_parallel_appends_do_not_share_a_position(
        self, db, tenant, user, primitives, session_factory
    ):
        """Appending reads ``max(position)`` and the step count, so the two
        writers take the container's row lock first. Without it both read
        the same maximum, two steps land on one position, and every later
        reorder is refused for good - it must name each position once."""
        import asyncio

        c = await _container(db, tenant, user)
        tenant_id, container_id = tenant.id, c.id

        async def _append(title: str) -> dict:
            async with session_factory() as other:
                return await service.create_step(
                    other, tenant_id, container_id, StepCreate(title=title)
                )

        first, second = await asyncio.gather(_append("one"), _append("two"))
        assert sorted([first["position"], second["position"]]) == [1, 2]

    async def test_put_primitives_keeps_provenance_of_kept_codes(
        self, db, tenant, user, primitives
    ):
        from app.modules.work.models import WorkStepPrimitive

        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "Screen against sanctions lists")
        await service.set_step_primitives(db, tenant.id, step.id, ["P2"])
        await db.execute(
            WorkStepPrimitive.__table__.update()
            .where(WorkStepPrimitive.step_id == step.id)
            .values(source="system_suggested")
        )
        await db.commit()
        await service.set_step_primitives(db, tenant.id, step.id, ["P2", "P3"])
        rows = await db.execute(
            select(WorkStepPrimitive.source).where(WorkStepPrimitive.step_id == step.id)
        )
        assert sorted(rows.scalars().all()) == ["system_suggested", "tenant_edited"]

    async def test_archived_container_is_read_only(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "one")
        c.status = "archived"
        await db.commit()
        for call in (
            service.create_step(db, tenant.id, c.id, StepCreate(title="two")),
            service.update_step(db, tenant.id, step.id, StepUpdate(title="x")),
            service.set_step_primitives(db, tenant.id, step.id, ["P1"]),
            service.reorder_steps(db, tenant.id, c.id, [step.id]),
            service.accept_container(
                db, tenant.id, c.id, user_id=user.id, can_manage=True
            ),
        ):
            with pytest.raises(HTTPException) as exc:
                await call
            assert exc.value.status_code == 409
        # The container's own fields are content too - only un-archiving passes.
        with pytest.raises(HTTPException) as exc:
            await service.update_container(
                db, tenant.id, c.id, ContainerUpdate(title="renamed")
            )
        assert exc.value.status_code == 409
        await service.update_container(
            db, tenant.id, c.id, ContainerUpdate(status="draft")
        )
        assert c.status == "draft"

    async def test_content_change_reopens_an_accepted_breakdown(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "one")
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        # Same links again: nothing changed, nothing flips.
        await service.set_step_primitives(db, tenant.id, step.id, [])
        await db.refresh(c)
        assert c.status == "active"
        await service.set_step_primitives(db, tenant.id, step.id, ["P1"])
        await db.refresh(c)
        assert c.status == "draft"
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        await service.update_step(db, tenant.id, step.id, StepUpdate(title="two"))
        await db.refresh(c)
        assert c.status == "draft"

    async def test_assign_and_clear_executor_and_accountable(
        self, db, tenant, user, primitives
    ):
        """HRP-809: an assignment names people, not content - the step keeps
        its state and an accepted breakdown stays accepted."""
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "Sign off the report")
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        doer = await _employee(db, tenant, last_name="Doer")
        checker = await _employee(db, tenant, last_name="Checker")
        updated = await service.update_step(
            db,
            tenant.id,
            step.id,
            StepUpdate(
                executor_employee_ids=[doer.id], accountable_employee_id=checker.id
            ),
        )
        assert updated["executor_employee_ids"] == [doer.id]
        assert updated["accountable_employee_id"] == checker.id
        assert updated["state"] == "accepted"
        await db.refresh(c)
        assert c.status == "active"

        cleared = await service.update_step(
            db, tenant.id, step.id, StepUpdate(executor_employee_ids=[])
        )
        assert cleared["executor_employee_ids"] == []
        assert cleared["accountable_employee_id"] == checker.id
        assert cleared["state"] == "accepted"

    async def test_assignee_must_be_an_active_employee_of_the_tenant(
        self, db, tenant, user, primitives
    ):
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "Approve")
        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        stranger = await _employee(db, other)
        gone = await _employee(db, tenant, status="terminated")
        for employee_id in (stranger.id, gone.id, uuid.uuid4()):
            for data in (
                StepUpdate(executor_employee_ids=[employee_id]),
                StepUpdate(accountable_employee_id=employee_id),
            ):
                with pytest.raises(AppError) as exc:
                    await service.update_step(db, tenant.id, step.id, data)
                assert exc.value.status_code == 422
                assert exc.value.code == "work_step_employee_invalid"
        await db.refresh(step)
        assert (await service.step_executor_ids(db, [step.id]))[step.id] == []
        assert step.accountable_employee_id is None

    async def test_deleting_the_added_step_restores_active(
        self, db, tenant, user, primitives
    ):
        """A step added to an accepted breakdown reopens it; removing that
        step again leaves every remaining step accepted, so the container is
        active again rather than a draft with nothing left to accept."""
        c = await _container(db, tenant, user)
        await _suggested_step(db, c, 1, "one")
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        added = await service.create_step(db, tenant.id, c.id, StepCreate(title="two"))
        await db.refresh(c)
        assert c.status == "draft"
        await service.delete_step(db, tenant.id, added["id"])
        await db.refresh(c)
        assert c.status == "active"

    async def test_delete_container_takes_its_steps(self, db, tenant, user, primitives):
        c = await _container(db, tenant, user)
        step = await _suggested_step(db, c, 1, "one")
        await service.set_step_primitives(db, tenant.id, step.id, ["P1"])
        await service.delete_container(db, tenant.id, c.id)
        gone = await db.execute(select(WorkStep.id).where(WorkStep.id == step.id))
        assert gone.first() is None


class TestRouter:
    async def test_a_step_takes_a_phase_by_hand(self, auth_client, primitives):
        """HRP-1280: the stage a step belongs to - trimmed, cleared by an
        empty one, capped, and only a label: it does not reopen an accepted
        breakdown. The coverage row carries it for the process screen."""
        url = "/api/work/containers"
        created = await auth_client.post(
            url, json={"type": "process", "title": "Payroll", "description": "Pay"}
        )
        cid = created.json()["id"]
        step = await auth_client.post(
            f"{url}/{cid}/steps",
            json={"title": "Collect the hours", "primitive_codes": ["P1"]},
        )
        assert step.status_code == 201, step.text
        assert step.json()["phase"] is None
        sid = step.json()["id"]
        assert (await auth_client.post(f"{url}/{cid}/accept")).status_code == 200

        patched = await auth_client.patch(
            f"/api/work/steps/{sid}", json={"phase": " Intake "}
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["phase"] == "Intake"
        assert patched.json()["state"] == "accepted"
        coverage = (await auth_client.get(f"{url}/{cid}/coverage")).json()
        assert coverage["steps"][0]["phase"] == "Intake"
        assert (await auth_client.get(f"{url}/{cid}")).json()["status"] == "active"

        cleared = await auth_client.patch(f"/api/work/steps/{sid}", json={"phase": ""})
        assert cleared.json()["phase"] is None
        too_long = await auth_client.patch(
            f"/api/work/steps/{sid}", json={"phase": "x" * 81}
        )
        assert too_long.status_code == 422
        typed = await auth_client.post(
            f"{url}/{cid}/steps", json={"title": "Pay out", "phase": "  Payout "}
        )
        assert typed.json()["phase"] == "Payout"

    async def test_a_step_takes_a_subject_area_by_hand(
        self, auth_client, primitives, db
    ):
        """HRP-1281: the business function a step needs - one of the list,
        cleared by ``null``, and only a label: it does not reopen an
        accepted breakdown. A hand pick is marked so a re-run of the step
        keeps it."""
        url = "/api/work/containers"
        created = await auth_client.post(
            url, json={"type": "process", "title": "Payroll", "description": "Pay"}
        )
        cid = created.json()["id"]
        step = await auth_client.post(
            f"{url}/{cid}/steps",
            json={"title": "Collect the hours", "primitive_codes": ["P1"]},
        )
        assert step.status_code == 201, step.text
        assert step.json()["subject_area"] is None
        sid = step.json()["id"]
        assert (await auth_client.post(f"{url}/{cid}/accept")).status_code == 200

        patched = await auth_client.patch(
            f"/api/work/steps/{sid}", json={"subject_area": "sales"}
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["subject_area"] == "sales"
        assert patched.json()["state"] == "accepted"
        row = await db.get(WorkStep, uuid.UUID(sid))
        await db.refresh(row)
        assert row.subject_area_manual is True
        assert (await auth_client.get(f"{url}/{cid}")).json()["status"] == "active"

        cleared = await auth_client.patch(
            f"/api/work/steps/{sid}", json={"subject_area": None}
        )
        assert cleared.json()["subject_area"] is None
        bad = await auth_client.patch(
            f"/api/work/steps/{sid}", json={"subject_area": "retail"}
        )
        assert bad.status_code == 422
        typed = await auth_client.post(
            f"{url}/{cid}/steps", json={"title": "Pay out", "subject_area": "finance"}
        )
        assert typed.json()["subject_area"] == "finance"
        typed_row = await db.get(WorkStep, uuid.UUID(typed.json()["id"]))
        assert typed_row.subject_area_manual is True

    async def test_description_is_required(self, auth_client, primitives):
        """HRP-1055: the breakdown is generated from the description, so a
        container is neither created nor saved without one."""
        url = "/api/work/containers"
        for body in (
            {"type": "process", "title": "Payroll"},
            {"type": "process", "title": "Payroll", "description": None},
            {"type": "process", "title": "Payroll", "description": "   "},
        ):
            refused = await auth_client.post(url, json=body)
            assert refused.status_code == 422, body

        created = await auth_client.post(
            url, json={"type": "process", "title": "Payroll", "description": "Pay"}
        )
        assert created.status_code == 201, created.text
        cid = created.json()["id"]
        for description in (None, "", "  "):
            cleared = await auth_client.patch(
                f"{url}/{cid}", json={"description": description}
            )
            assert cleared.status_code == 422, description
        # A save that leaves the description out keeps it.
        renamed = await auth_client.patch(f"{url}/{cid}", json={"title": "Payroll run"})
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["description"] == "Pay"

    async def test_a_row_from_before_without_a_description_still_works(
        self, auth_client, db, primitives
    ):
        """HRP-1055 left the column nullable: a container saved before the rule
        still lists, reads and takes a save that does not touch the text."""
        url = "/api/work/containers"
        created = await auth_client.post(
            url, json={"type": "process", "title": "Legacy", "description": "x"}
        )
        cid = created.json()["id"]
        row = await db.get(WorkContainer, uuid.UUID(cid))
        row.description = None
        await db.commit()

        listed = await auth_client.get(url)
        assert listed.status_code == 200, listed.text
        assert cid in {c["id"] for c in listed.json()["items"]}
        read = await auth_client.get(f"{url}/{cid}")
        assert read.status_code == 200 and read.json()["description"] is None
        renamed = await auth_client.patch(f"{url}/{cid}", json={"title": "Legacy run"})
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["description"] is None

    async def test_roles_and_tenants(self, client, auth_client, db, tenant, primitives):
        admin_headers = dict(client.headers)
        created = await auth_client.post(
            "/api/work/containers",
            json={
                "type": "process",
                "title": "Goods receipt",
                "description": "Inbound",
            },
        )
        assert created.status_code == 201, created.text
        container_id = created.json()["id"]
        assert created.json()["catalog_version"] == catalog_data.CATALOG_VERSION

        step = await auth_client.post(
            f"/api/work/containers/{container_id}/steps",
            json={"title": "Count and scan against the PO", "primitive_codes": ["P2"]},
        )
        assert step.status_code == 201, step.text
        step_id = step.json()["id"]
        assert step.json()["primitive_codes"] == ["P2"]

        bad_enum = await auth_client.post(
            f"/api/work/containers/{container_id}/steps",
            json={"title": "x", "responsibility": "total"},
        )
        assert bad_enum.status_code == 422

        _, employee_token = await _user_with_role(db, tenant, "employee")
        _, manager_token = await _user_with_role(db, tenant, "manager")
        _, hr_token = await _user_with_role(db, tenant, "hr")

        # HRP-810: a new process is restricted - neither an employee nor a
        # manager sees it, and its steps are as absent as it is.
        for token in (employee_token, manager_token):
            client.headers["Authorization"] = f"Bearer {token}"
            listed = await client.get("/api/work/containers")
            assert listed.status_code == 200 and listed.json()["items"] == []
            assert (
                await client.get(f"/api/work/containers/{container_id}/steps")
            ).status_code == 404

        # Opened to the company, a manager reads it and still cannot write.
        await db.execute(
            update(WorkContainer)
            .where(WorkContainer.id == uuid.UUID(container_id))
            .values(visibility="company")
        )
        await db.commit()
        client.headers["Authorization"] = f"Bearer {manager_token}"
        assert (await client.get("/api/work/containers")).status_code == 200
        assert (
            await client.get(f"/api/work/containers/{container_id}/steps")
        ).status_code == 200
        for refused in (
            client.patch(f"/api/work/steps/{step_id}", json={"title": "x"}),
            client.patch(f"/api/work/containers/{container_id}", json={"title": "x"}),
            client.post(
                f"/api/work/containers/{container_id}/steps", json={"title": "x"}
            ),
            client.post(f"/api/work/containers/{container_id}/accept"),
            client.post(
                "/api/work/containers",
                json={"description": "Test process", "type": "process", "title": "x"},
            ),
            client.delete(f"/api/work/containers/{container_id}"),
            client.delete(f"/api/work/steps/{step_id}"),
            client.put(
                f"/api/work/containers/{container_id}/steps/order",
                json={"step_ids": [step_id]},
            ),
            client.put(f"/api/work/steps/{step_id}/primitives", json={"codes": []}),
        ):
            assert (await refused).status_code == 403

        client.headers["Authorization"] = f"Bearer {hr_token}"
        patched = await client.patch(
            f"/api/work/steps/{step_id}", json={"hours_per_run": 2.5}
        )
        assert patched.status_code == 200
        assert patched.json()["state"] == "tenant_edited"
        assert patched.json()["hours_per_run"] == 2.5
        # W6: the CHECK bounds are validated before the flush.
        for body in (
            {"hours_per_run": 0},
            # Numeric(6, 2) would round this to 0.00 and fail the CHECK
            # with a 500; the schema floor turns it into a 422.
            {"hours_per_run": 0.004},
            {"hours_per_run": 201},
            {"runs_per_year": 0},
        ):
            assert (
                await client.patch(f"/api/work/steps/{step_id}", json=body)
            ).status_code == 422, body
        # An explicit null on a NOT NULL column is a validation error, not a
        # 500 - and the error names the field.
        null_title = await client.patch(
            f"/api/work/steps/{step_id}", json={"title": None}
        )
        assert null_title.status_code == 422
        assert "title" in str(null_title.json())
        assert (
            await client.patch(
                f"/api/work/containers/{container_id}", json={"status": "active"}
            )
        ).status_code == 422
        # ...while clearing a nullable one is fine.
        cleared = await client.patch(
            f"/api/work/steps/{step_id}", json={"hours_per_run": None}
        )
        assert cleared.status_code == 200
        # HRP-809: a null assignee is how the screen takes the assignment off.
        unassigned = await client.patch(
            f"/api/work/steps/{step_id}",
            json={"executor_employee_ids": [], "accountable_employee_id": None},
        )
        assert unassigned.status_code == 200, unassigned.text
        assert unassigned.json()["executor_employee_ids"] == []
        assert cleared.json()["hours_per_run"] is None
        put = await client.put(
            f"/api/work/steps/{step_id}/primitives", json={"codes": ["B1", "P2"]}
        )
        assert put.status_code == 200
        assert put.json()["primitive_codes"] == ["P2", "B1"]

        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        _, other_admin = await _user_with_role(db, other, "admin")
        client.headers["Authorization"] = f"Bearer {other_admin}"
        assert (
            await client.get(f"/api/work/containers/{container_id}")
        ).status_code == 404
        assert (
            await client.patch(f"/api/work/steps/{step_id}", json={"title": "x"})
        ).status_code == 404
        assert (
            await client.put(
                f"/api/work/containers/{container_id}/steps/order",
                json={"step_ids": [step_id]},
            )
        ).status_code == 404
        assert (
            await client.put(
                f"/api/work/steps/{step_id}/primitives", json={"codes": ["P1"]}
            )
        ).status_code == 404
        assert (await client.get("/api/work/containers")).json()["total"] == 0

        client.headers.clear()
        client.headers.update(admin_headers)
        listed = await client.get("/api/work/containers", params={"type": "process"})
        assert listed.status_code == 200
        assert listed.json()["total"] == 1
        deleted = await client.delete(f"/api/work/containers/{container_id}")
        assert deleted.status_code == 204
        assert (
            await client.get(f"/api/work/containers/{container_id}")
        ).status_code == 404

    async def test_owner_manager_accepts(
        self, client, auth_client, db, tenant, primitives
    ):
        owner, owner_token = await _user_with_role(db, tenant, "manager")
        created = await auth_client.post(
            "/api/work/containers",
            json={
                "description": "Test process",
                "type": "initiative",
                "title": "Launch",
                "owner_id": str(owner.id),
            },
        )
        assert created.status_code == 201, created.text
        container_id = created.json()["id"]
        step = await auth_client.post(
            f"/api/work/containers/{container_id}/steps", json={"title": "Kick off"}
        )
        assert step.status_code == 201, step.text
        unknown_owner = await auth_client.patch(
            f"/api/work/containers/{container_id}", json={"owner_id": str(uuid.uuid4())}
        )
        assert unknown_owner.status_code == 404

        client.headers["Authorization"] = f"Bearer {owner_token}"
        accepted = await client.post(f"/api/work/containers/{container_id}/accept")
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "active"

    async def test_a_restore_returns_the_status_the_archive_took(
        self, client, auth_client, db, tenant, primitives
    ):
        """HRP-1286: ``draft`` on an archived container restores it to the
        status it was archived from - ``active`` when every step is accepted,
        ``draft`` otherwise - read off the PATCH's own answer, as the screen
        reads it. The same request twice gives the same status. Nobody asks
        for ``active`` by hand, and whoever may not edit the container may
        not restore it."""
        admin_headers = dict(client.headers)

        async def _make(title: str, *, steps: int = 1) -> str:
            created = await auth_client.post(
                "/api/work/containers",
                json={"type": "process", "title": title, "description": "Inbound"},
            )
            assert created.status_code == 201, created.text
            for n in range(steps):
                step = await auth_client.post(
                    f"/api/work/containers/{created.json()['id']}/steps",
                    json={"title": f"Step {n + 1}"},
                )
                assert step.status_code == 201, step.text
            return f"/api/work/containers/{created.json()['id']}"

        accepted, draft, empty = (
            await _make("Accepted"),
            await _make("Draft"),
            await _make("Empty", steps=0),
        )
        took = await auth_client.post(f"{accepted}/accept")
        assert took.json()["status"] == "active"

        for url, before in ((accepted, "active"), (draft, "draft"), (empty, "draft")):
            archived = await auth_client.patch(url, json={"status": "archived"})
            assert archived.json()["status"] == "archived", url
            # Still history: no content edit, and no ``active`` on request.
            assert (
                await auth_client.patch(url, json={"title": "x"})
            ).status_code == 409
            by_hand = await auth_client.patch(url, json={"status": "active"})
            assert by_hand.status_code == 422, by_hand.text
            restored = await auth_client.patch(url, json={"status": "draft"})
            assert restored.status_code == 200, restored.text
            assert restored.json()["status"] == before, url
            assert (await auth_client.get(url)).json()["status"] == before, url
            # A second Restore - another tab still showing the archived row,
            # a retry after a timeout - lands on the same status: it does
            # not take the acceptance away.
            again = await auth_client.patch(url, json={"status": "draft"})
            assert again.status_code == 200, again.text
            assert again.json()["status"] == before, url
            assert (await auth_client.get(url)).json()["status"] == before, url
            # ...and writes nothing: the row is not touched, so the process
            # keeps its place in a list sorted by the last change.
            assert again.json()["updated_at"] == restored.json()["updated_at"], url

        # A reader - the container is open to the company - restores nothing.
        assert (
            await auth_client.patch(draft, json={"status": "archived"})
        ).status_code == 200
        await db.execute(
            update(WorkContainer)
            .where(WorkContainer.id == uuid.UUID(draft.rsplit("/", 1)[1]))
            .values(visibility="company")
        )
        await db.commit()
        _, reader_token = await _user_with_role(db, tenant, "manager")
        client.headers["Authorization"] = f"Bearer {reader_token}"
        assert (await client.get(draft)).json()["my_access"] == "read"
        refused = await client.patch(draft, json={"status": "draft"})
        assert refused.status_code == 403, refused.text
        client.headers.update(admin_headers)
        assert (await auth_client.get(draft)).json()["status"] == "archived"


# HRP-1229 (review): the goal is trimmed like the description, and a blank
# one is no goal - the page shows its card with a dash either way, but a
# goal of spaces and line breaks would read as filled everywhere else.
@pytest.mark.parametrize(
    ("given", "stored"),
    [("  \n\n ", None), ("", None), ("  Close in five days\n", "Close in five days")],
)
def test_the_goal_is_trimmed_and_a_blank_one_is_none(given, stored):
    base = {"type": "process", "title": "T", "description": "D"}
    assert ContainerCreate(**base, goal=given).goal == stored
    assert ContainerUpdate(goal=given).goal == stored


@pytest.mark.asyncio
async def test_a_blank_goal_clears_a_stored_one(db, tenant, user):
    container = await _container(db, tenant, user, goal="Close in five days")
    assert container.goal == "Close in five days"
    updated = await service.update_container(
        db, tenant.id, container.id, ContainerUpdate(goal=" \n "), user_id=user.id
    )
    assert updated.goal is None
