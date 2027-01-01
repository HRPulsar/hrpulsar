"""HRP-1360, HRP-1366: ``/api/bot-skills`` - who sees a skill, who changes
its Access and its owner, who deletes it, and what a reader is told about
the process behind it."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core.errors import AppError
from app.main import app
from app.modules.auth.models import user_roles
from app.modules.bot_skills import access, service
from app.modules.bot_skills.models import (
    SKILL_RULE_ROLE_CODES,
    BotSkill,
    BotSkillAccessRule,
    BotSkillVersion,
)
from app.modules.bot_skills.schemas import SkillAccessUpdate, SkillRuleRoleCode
from app.modules.company.models import Tenant
from app.modules.position.models import Position
from app.modules.work.access import Actor
from app.modules.work.models import (
    WorkContainer,
    WorkContainerAccessRule,
    WorkStep,
    WorkStepExecutor,
)
from sqlalchemy import delete, update

from tests.unit.test_section_gate import _save
from tests.unit.test_work_access import _person
from tests.unit.test_work_containers import _role

URL = "/api/bot-skills"
NOT_FOUND = (404, "bot_skill_not_found")
FORBIDDEN = (403, "bot_skill_edit_forbidden")
ADMIN_ONLY = (403, "auth_insufficient_permissions")


def _said(response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def _skill(db, tenant, name, *, bodies=("Do it.",), rule=None, **fields):
    skill = BotSkill(
        **{
            "tenant_id": tenant.id,
            "name": name,
            "title": name.title(),
            "source": "upload",
            "visibility": "restricted",
            "current_version": 0,
            **fields,
        }
    )
    db.add(skill)
    for body in bodies:
        await service.append_version(
            db, skill, body=body, source="upload", user_id=skill.owner_id
        )
    if rule:
        db.add(BotSkillAccessRule(tenant_id=tenant.id, skill_id=skill.id, **rule))
    await db.commit()
    return skill


async def _process(db, tenant, title="Release", step="Fetch requests", **fields):
    process = WorkContainer(
        tenant_id=tenant.id,
        type="process",
        title=title,
        catalog_version="x",
        **{"visibility": "company", **fields},
    )
    db.add(process)
    await db.flush()
    made = WorkStep(
        tenant_id=tenant.id, container_id=process.id, position=3, title=step
    )
    db.add(made)
    await db.commit()
    return process, made


async def _names(client, headers, **params) -> list[str]:
    r = await client.get(URL, headers=headers, params=params)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == len(r.json()["items"])
    return [item["name"] for item in r.json()["items"]]


def _requests(skill_id):
    """Every route that names a skill; the bodies are ones it would take."""
    base = f"{URL}/{skill_id}"
    return {
        "card": ("GET", base, None),
        "versions": ("GET", f"{base}/versions", None),
        "version": ("GET", f"{base}/versions/1", None),
        "file": ("GET", f"{base}/skill.md", None),
        "version file": ("GET", f"{base}/versions/1/skill.md", None),
        "access": ("GET", f"{base}/access", None),
        "people": ("GET", f"{base}/people", None),
        "set access": ("PUT", f"{base}/access", {"visibility": "company", "rules": []}),
        "owner": ("POST", f"{base}/owner", {"owner_id": str(uuid.uuid4())}),
        "delete": ("DELETE", base, None),
        "write": ("POST", f"{base}/versions", {"body": "---\nname: pull\n---\n"}),
        "restore": ("POST", f"{base}/versions/1/restore", None),
    }


READS = ("card", "versions", "version", "file", "version file")
ACCESS = ("access", "people", "set access")
CHANGES = ("set access", "delete", "write", "restore")


async def _ask(client, headers, skill_id, what, *, body=True):
    method, url, payload = _requests(skill_id)[what]
    return await client.request(
        method, url, headers=headers, json=payload if body else None
    )


EXPECTED_GUARDS = {
    "list_skills": "current_actor",
    "get_skill": "read_skill",
    "delete_skill": "admin_skill",
    "download_skill": "read_skill",
    "list_versions": "read_skill",
    "get_version": "read_skill",
    "download_version": "read_skill",
    "get_access": "owned_skill",
    "set_access": "owned_skill",
    "list_people": "owned_skill",
    "set_owner": "admin_skill",
    # The name in the file decides which skill it is: the handler asks.
    "upload_skill": "current_actor",
    "write_version": "edit_skill",
    "restore_version": "edit_skill",
}
SKILL_GUARDS = {"read_skill", "edit_skill", "owned_skill", "admin_skill"}


def test_every_route_carries_its_guard():
    seen, wrong = set(), []
    for route in app.routes:
        endpoint = getattr(route, "endpoint", None)
        if getattr(endpoint, "__module__", "") != "app.modules.bot_skills.router":
            continue
        seen.add(endpoint.__name__)
        held = {d.call.__name__ for d in route.dependant.dependencies if d.call}
        expected = {EXPECTED_GUARDS.get(endpoint.__name__)}
        if "{skill_id}" in route.path:
            held &= SKILL_GUARDS
        if not expected <= held or ("{skill_id}" in route.path and held != expected):
            wrong.append(f"{endpoint.__name__}: {sorted(held)}")
    assert not wrong, f"/api/bot-skills routes with the wrong guard: {wrong}"
    assert seen == set(EXPECTED_GUARDS), seen ^ set(EXPECTED_GUARDS)


def test_the_schema_names_the_roles_the_table_takes():
    assert set(SkillRuleRoleCode.__args__) == set(SKILL_RULE_ROLE_CODES)


@pytest.fixture
async def position(db, tenant):
    row = Position(tenant_id=tenant.id, title="Lead", source="manual")
    db.add(row)
    await db.commit()
    return row


class TestWhoMayDoWhat:
    async def _refused(self, client, headers, skill_id) -> dict[str, tuple]:
        """What is not here was let through; the ones that change the
        skill are asked apart."""
        refused = {}
        for what in _requests(skill_id):
            if what in CHANGES:
                continue
            r = await _ask(client, headers, skill_id, what)
            if r.status_code != 200:
                refused[what] = _said(r)
        return refused

    @pytest.mark.parametrize("visibility", ["restricted", "company"])
    @pytest.mark.parametrize("role", ["admin", "platform_admin"])
    async def test_the_admin_does_everything(
        self, client, db, tenant, visibility, role
    ):
        if role == "platform_admin":
            pytest.importorskip("ee")
        _, _, headers = await _person(db, tenant, role)
        new_owner, _, _ = await _person(db, tenant, "employee")
        skill = await _skill(db, tenant, "pull", visibility=visibility)
        assert await self._refused(client, headers, skill.id) == {
            "owner": (422, "bot_skill_owner_invalid")
        }
        card = (await _ask(client, headers, skill.id, "card")).json()
        assert card["my_access"] == "admin"
        r = await _ask(client, headers, skill.id, "set access")
        assert r.status_code == 200 and r.json()["visibility"] == "company"
        r = await client.post(
            f"{URL}/{skill.id}/owner",
            json={"owner_id": str(new_owner.id)},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["owner"] == {
            "user_id": str(new_owner.id),
            "name": "Employee User",
        }
        r = await _ask(client, headers, skill.id, "delete")
        assert (r.status_code, r.content) == (204, b"")

    @pytest.mark.parametrize("visibility", ["restricted", "company"])
    async def test_the_owner_edits_and_sets_access_but_nothing_more(
        self, client, db, tenant, visibility
    ):
        owner, _, headers = await _person(db, tenant, "employee")
        skill = await _skill(
            db, tenant, "pull", owner_id=owner.id, visibility=visibility
        )
        assert await self._refused(client, headers, skill.id) == {"owner": ADMIN_ONLY}
        assert (await _ask(client, headers, skill.id, "card")).json()[
            "my_access"
        ] == "owner"
        r = await client.put(
            f"{URL}/{skill.id}/access",
            json={"visibility": "restricted", "rules": []},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        # Closed to everyone, and the owner is still inside.
        assert (await _ask(client, headers, skill.id, "card")).status_code == 200
        assert _said(await _ask(client, headers, skill.id, "delete")) == ADMIN_ONLY

    @pytest.mark.parametrize("by", ["role", "hr role", "position", "employee"])
    async def test_a_rule_lets_in_and_lets_edit_a_restricted_skill(
        self, client, db, tenant, position, by
    ):
        role = "hr" if by == "hr role" else "recruiter"
        _, employee, headers = await _person(db, tenant, role, position)
        rule = {
            "position": {"position_id": position.id},
            "employee": {"employee_id": employee.id},
        }.get(by, {"role_code": role})
        skill = await _skill(db, tenant, "pull", rule=rule)
        assert await self._refused(client, headers, skill.id) == {
            "access": FORBIDDEN,
            "people": FORBIDDEN,
            "owner": ADMIN_ONLY,
        }
        card = (await _ask(client, headers, skill.id, "card")).json()
        assert card["my_access"] == "edit"
        assert _said(await _ask(client, headers, skill.id, "set access")) == FORBIDDEN
        assert _said(await _ask(client, headers, skill.id, "delete")) == ADMIN_ONLY

    async def test_company_wide_is_read_only_even_with_a_rule(self, client, db, tenant):
        _, employee, named = await _person(db, tenant, "employee")
        _, _, hr = await _person(db, tenant, "hr")
        skill = await _skill(
            db,
            tenant,
            "pull",
            visibility="company",
            rule={"employee_id": employee.id},
        )
        for headers in (named, hr):
            assert await self._refused(client, headers, skill.id) == {
                "access": FORBIDDEN,
                "people": FORBIDDEN,
                "owner": ADMIN_ONLY,
            }
            card = (await _ask(client, headers, skill.id, "card")).json()
            assert card["my_access"] == "read"
            r = await _ask(client, headers, skill.id, "set access")
            assert _said(r) == FORBIDDEN
            r = await _ask(client, headers, skill.id, "delete")
            assert _said(r) == ADMIN_ONLY

    @pytest.mark.parametrize(
        ("rules", "visibility", "expected"),
        [
            # Every account holds the role: the whole company, which only reads.
            (("employee",), "restricted", "read"),
            (("employee", "recruiter"), "restricted", "edit"),
            (("employee", "position"), "restricted", "edit"),
            (("employee", "person"), "restricted", "edit"),
            (("employee", "manager"), "restricted", "read"),  # not theirs
            (("employee", "recruiter"), "company", "read"),
        ],
    )
    async def test_the_role_of_every_account_only_reads(
        self, client, db, tenant, position, rules, visibility, expected
    ):
        user, employee, headers = await _person(db, tenant, "employee", position)
        await db.execute(
            user_roles.insert().values(
                user_id=user.id, role_id=(await _role(db, "recruiter")).id
            )
        )
        skill = await _skill(db, tenant, "pull", visibility=visibility)
        for rule in rules:
            target = {
                "position": {"position_id": position.id},
                "person": {"employee_id": employee.id},
            }.get(rule, {"role_code": rule})
            db.add(BotSkillAccessRule(tenant_id=tenant.id, skill_id=skill.id, **target))
        await db.commit()
        card = (await _ask(client, headers, skill.id, "card")).json()
        assert card["my_access"] == expected
        [item] = (await client.get(URL, headers=headers)).json()["items"]
        assert item == card
        # The guard of the routes that write a version (HRP-1362).
        actor = Actor(
            user_id=user.id,
            tenant_id=tenant.id,
            manage=False,
            role_codes=("employee", "recruiter"),
            employee_id=employee.id,
            position_id=position.id,
        )
        if expected == "edit":
            assert await access.edit_skill(skill, db, actor) is skill
        else:
            with pytest.raises(AppError) as refused:
                await access.edit_skill(skill, db, actor)
            assert (refused.value.status_code, refused.value.code) == FORBIDDEN

    async def test_hidden_deleted_foreign_and_unknown_are_one_404(
        self, client, auth_client, db, tenant
    ):
        _, _, headers = await _person(db, tenant, "hr")
        admin = {"Authorization": auth_client.headers["Authorization"]}
        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        hidden = await _skill(db, tenant, "hidden")
        deleted = await _skill(db, tenant, "deleted", visibility="company")
        deleted.deleted_at = datetime.now(UTC)
        await db.commit()
        foreign = await _skill(db, other, "foreign", visibility="company")
        for who, skill_id in (
            (headers, hidden.id),
            (admin, deleted.id),
            (admin, foreign.id),
            (admin, uuid.uuid4()),
        ):
            for what in _requests(skill_id):
                # Before the body too: an empty one is not told apart.
                for body in (True, False):
                    r = await _ask(client, who, skill_id, what, body=body)
                    assert _said(r) == NOT_FOUND, what
        assert await _names(client, headers) == []
        assert await _names(client, admin) == ["hidden"]

    async def test_a_refusal_comes_before_the_body_is_validated(
        self, client, db, tenant
    ):
        _, _, headers = await _person(db, tenant, "employee")
        skill = await _skill(db, tenant, "pull", visibility="company")
        for what, refusal in (
            ("set access", FORBIDDEN),
            ("owner", ADMIN_ONLY),
            ("write", FORBIDDEN),
        ):
            r = await _ask(client, headers, skill.id, what, body=False)
            assert _said(r) == refusal

    async def test_a_new_position_changes_what_its_holder_sees(
        self, client, db, tenant, position
    ):
        _, employee, headers = await _person(db, tenant, "employee", position)
        await _skill(db, tenant, "pull", rule={"position_id": position.id})
        assert await _names(client, headers) == ["pull"]
        employee.position_id = None
        await db.commit()
        assert await _names(client, headers) == []


class TestDelete:
    async def test_a_deleted_skill_is_gone_and_its_name_is_free(
        self, client, auth_client, db, tenant
    ):
        skill = await _skill(db, tenant, "pull", visibility="company")
        assert (await auth_client.delete(f"{URL}/{skill.id}")).status_code == 204
        assert (await auth_client.get(URL)).json() == {"items": [], "total": 0}
        for what in _requests(skill.id):
            r = await _ask(client, dict(auth_client.headers), skill.id, what)
            assert _said(r) == NOT_FOUND, what
        await db.refresh(skill)
        assert skill.deleted_at is not None
        await _skill(db, tenant, "pull")

    async def test_a_version_is_never_deleted(self, auth_client, db, tenant):
        skill = await _skill(db, tenant, "pull", bodies=("One", "Two"))
        r = await auth_client.delete(f"{URL}/{skill.id}/versions/1")
        assert r.status_code == 405
        r = await auth_client.get(f"{URL}/{skill.id}/versions/1")
        assert r.json()["body"] == "One"

    @pytest.mark.parametrize("what", ["delete_skill", "set_owner"])
    async def test_a_skill_deleted_meanwhile_is_a_404(self, db, tenant, what):
        """Between the guard and the lock another admin was faster."""
        skill = await _skill(
            db, tenant, "pull", deleted_at=datetime.now(UTC), bodies=()
        )
        args = (uuid.uuid4(),) if what == "set_owner" else ()
        with pytest.raises(AppError) as refused:
            await getattr(service, what)(db, tenant.id, skill.id, *args)
        assert (refused.value.status_code, refused.value.code) == NOT_FOUND


class TestAdminByRole:
    async def test_left_at_view_the_admin_still_sees_and_deletes_all(
        self, auth_client, db, tenant
    ):
        await _save(auth_client, levels={"bot-skills": {"admin": "view"}})
        skill = await _skill(db, tenant, "pull")
        me = (await auth_client.get("/api/auth/me")).json()
        assert me["sections"]["bot-skills"] == "view"
        card = (await auth_client.get(f"{URL}/{skill.id}")).json()
        assert card["my_access"] == "admin"
        assert (await auth_client.delete(f"{URL}/{skill.id}")).status_code == 204


class TestAccess:
    async def _put(self, client, skill, *rules, visibility="restricted", **more):
        return await client.put(
            f"{URL}/{skill.id}/access",
            json={"visibility": visibility, "rules": list(rules)},
            **more,
        )

    async def test_the_owner_lets_a_colleague_in_and_out(
        self, client, db, tenant, position
    ):
        owner, _, owner_h = await _person(db, tenant, "employee")
        _, colleague, colleague_h = await _person(db, tenant, "manager")
        skill = await _skill(db, tenant, "pull", owner_id=owner.id)
        assert await _names(client, colleague_h) == []
        rules = [
            {"employee_id": str(colleague.id)},
            {"position_id": str(position.id)},
            {"role_code": "hr"},
        ]
        # The same rule named twice is one rule.
        r = await self._put(client, skill, *rules, rules[0], headers=owner_h)
        assert r.status_code == 200, r.text
        assert set(r.json()) == {"visibility", "owner", "rules"}
        assert r.json()["owner"]["user_id"] == str(owner.id)
        assert {
            (x["role_code"], x["position_id"], x["employee_id"], x["label"])
            for x in r.json()["rules"]
        } == {
            (None, None, str(colleague.id), "Manager User"),
            (None, str(position.id), None, "Lead"),
            ("hr", None, None, None),
        }
        assert (await client.get(f"{URL}/{skill.id}/access", headers=owner_h)).json()[
            "rules"
        ] == r.json()["rules"]
        assert await _names(client, colleague_h) == ["pull"]
        # Company-wide keeps the rules; back to restricted they work again.
        r = await self._put(
            client, skill, *rules, visibility="company", headers=owner_h
        )
        assert (r.json()["visibility"], len(r.json()["rules"])) == ("company", 3)
        r = await self._put(client, skill, headers=owner_h)
        assert r.json()["rules"] == []
        assert await _names(client, colleague_h) == []

    async def test_the_rules_it_refuses(self, auth_client, db, tenant, position):
        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.flush()
        foreign = Position(tenant_id=other.id, title="Lead", source="manual")
        db.add(foreign)
        await db.commit()
        _, stranger, _ = await _person(db, other, "employee")
        _, left, _ = await _person(db, tenant, "employee")
        left.status = "terminated"
        await db.commit()
        skill = await _skill(db, tenant, "pull", rule={"role_code": "manager"})
        for rule, code in (
            ({}, "work_access_rule_invalid"),
            (
                {"role_code": "hr", "position_id": str(position.id)},
                "work_access_rule_invalid",
            ),
            ({"position_id": str(foreign.id)}, "work_access_position_invalid"),
            ({"employee_id": str(left.id)}, "work_access_employee_invalid"),
            ({"employee_id": str(stranger.id)}, "work_access_employee_invalid"),
        ):
            r = await self._put(auth_client, skill, rule, visibility="company")
            assert _said(r) == (422, code), rule
        # The admin reads everything anyway: no such rule.
        r = await self._put(auth_client, skill, {"role_code": "admin"})
        assert r.status_code == 422
        # Without the list: not a request to clear it.
        r = await auth_client.put(
            f"{URL}/{skill.id}/access", json={"visibility": "company"}
        )
        assert r.status_code == 422
        now = (await auth_client.get(f"{URL}/{skill.id}/access")).json()
        assert now["visibility"] == "restricted"
        assert [x["role_code"] for x in now["rules"]] == ["manager"]

    @pytest.mark.parametrize(
        ("visibility", "refusal"), [("restricted", NOT_FOUND), ("company", FORBIDDEN)]
    )
    async def test_an_owner_replaced_meanwhile_saves_nothing(
        self, db, tenant, session_factory, visibility, refusal
    ):
        """The admin names another owner while the save waits for the row."""
        was, _, _ = await _person(db, tenant, "employee")
        heir, _, _ = await _person(db, tenant, "employee")
        skill = await _skill(db, tenant, "pull", owner_id=was.id, visibility=visibility)
        actor = Actor(
            user_id=was.id,
            tenant_id=tenant.id,
            manage=False,
            role_codes=("employee",),
            employee_id=None,
            position_id=None,
        )
        data = SkillAccessUpdate(visibility=visibility, rules=[{"role_code": "hr"}])
        async with session_factory() as other:
            # As the guard of the route left it: read, and theirs.
            assert await access.owned_skill(
                await access.read_skill(skill.id, other, actor), other, actor
            )
            skill.owner_id = heir.id
            await db.flush()  # the admin holds the row
            save = asyncio.create_task(service.set_access(other, actor, skill.id, data))
            await asyncio.sleep(0.3)
            assert not save.done()
            await db.commit()
            with pytest.raises(AppError) as refused:
                await save
        assert (refused.value.status_code, refused.value.code) == refusal
        assert (await service.get_access(db, tenant.id, skill))["rules"] == []

    async def test_a_kept_rule_of_someone_who_left_does_not_block_a_save(
        self, auth_client, db, tenant
    ):
        _, left, _ = await _person(db, tenant, "employee")
        skill = await _skill(db, tenant, "pull", rule={"employee_id": left.id})
        left.status = "terminated"
        await db.commit()
        rule = {"employee_id": str(left.id)}
        r = await self._put(auth_client, skill, rule, {"role_code": "hr"})
        assert r.status_code == 200 and len(r.json()["rules"]) == 2, r.text


class TestOwner:
    async def test_without_an_owner_the_rules_still_read_and_the_admin_repairs(
        self, client, auth_client, db, tenant
    ):
        gone, gone_card, _ = await _person(db, tenant, "employee")
        heir, _, heir_h = await _person(db, tenant, "employee")
        _, _, reader_h = await _person(db, tenant, "manager")
        gone_card.status = "terminated"
        await db.commit()
        for name, owner_id in (("nobody", None), ("left", gone.id)):
            skill = await _skill(
                db, tenant, name, owner_id=owner_id, rule={"role_code": "manager"}
            )
            card = (await client.get(f"{URL}/{skill.id}", headers=reader_h)).json()
            assert card["my_access"] == "edit"
            assert (card["owner"] or {}).get("user_id") == (
                str(owner_id) if owner_id else None
            )
            assert _said(await _ask(client, reader_h, skill.id, "access")) == FORBIDDEN
            r = await _ask(client, auth_client.headers, skill.id, "access")
            assert r.status_code == 200
            assert r.json()["owner"] is None or r.json()["owner"]["active"] is False
            r = await auth_client.post(
                f"{URL}/{skill.id}/owner", json={"owner_id": str(heir.id)}
            )
            assert r.status_code == 200, r.text
            card = (await client.get(f"{URL}/{skill.id}", headers=heir_h)).json()
            assert card["my_access"] == "owner"

    async def test_only_someone_of_the_company_becomes_the_owner(
        self, auth_client, db, tenant
    ):
        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        foreign, _, _ = await _person(db, other, "employee")
        left, left_card, _ = await _person(db, tenant, "employee")
        left_card.status = "terminated"
        await db.commit()
        skill = await _skill(db, tenant, "pull")
        people = (await auth_client.get(f"{URL}/{skill.id}/people")).json()
        assert not {str(foreign.id), str(left.id)} & {p["user_id"] for p in people}
        for owner_id in (foreign.id, left.id, uuid.uuid4()):
            r = await auth_client.post(
                f"{URL}/{skill.id}/owner", json={"owner_id": str(owner_id)}
            )
            assert _said(r) == (422, "bot_skill_owner_invalid")
        assert (await auth_client.get(f"{URL}/{skill.id}")).json()["owner"] is None


PLACE = ("process_id", "process_title", "step_id", "step_title", "step_position")


class TestTheProcessBehindASkill:
    async def _place(self, client, headers, skill) -> tuple:
        """The same on the card and in the list."""
        card = (await client.get(f"{URL}/{skill.id}", headers=headers)).json()
        items = (await client.get(URL, headers=headers)).json()["items"]
        assert [i for i in items if i["id"] == str(skill.id)] == [card]
        return tuple(card[field] for field in PLACE)

    async def _in_process(self, db, tenant, process, step, **fields):
        return await _skill(
            db,
            tenant,
            "pull",
            title="Pull",
            source="coverage",
            process_id=process.id,
            step_id=step.id,
            **{"visibility": "company", **fields},
        )

    async def test_shown_to_who_opens_it_and_empty_to_the_rest(
        self, client, db, tenant
    ):
        _, _, hr = await _person(db, tenant, "hr")
        _, _, reader = await _person(db, tenant, "employee")
        process, step = await _process(db, tenant, visibility="restricted")
        skill = await self._in_process(db, tenant, process, step)
        assert await self._place(client, hr, skill) == (
            str(process.id),
            "Release",
            str(step.id),
            "Fetch requests",
            3,
        )
        assert await self._place(client, reader, skill) == (None,) * 5
        # Nor does the search or the filter tell of it.
        for params in (
            {"q": "Release"},
            {"q": "Fetch"},
            {"process_id": str(process.id)},
        ):
            assert await _names(client, hr, **params) == ["pull"]
            assert await _names(client, reader, **params) == []
        assert await _names(client, reader, q="pull") == ["pull"]

    @pytest.mark.parametrize("by", ["owner", "rule", "accountable", "executor"])
    async def test_shown_to_whom_coverage_lets_in(self, client, db, tenant, by):
        user, employee, reader = await _person(db, tenant, "employee")
        process, step = await _process(db, tenant, visibility="restricted")
        skill = await self._in_process(db, tenant, process, step)
        assert await self._place(client, reader, skill) == (None,) * 5
        if by == "owner":
            process.owner_id = user.id
        elif by == "rule":
            db.add(
                WorkContainerAccessRule(
                    tenant_id=tenant.id,
                    container_id=process.id,
                    employee_id=employee.id,
                )
            )
        elif by == "accountable":
            step.accountable_employee_id = employee.id
        else:
            db.add(
                WorkStepExecutor(
                    tenant_id=tenant.id, step_id=step.id, employee_id=employee.id
                )
            )
        await db.commit()
        place = await self._place(client, reader, skill)
        assert place[1::2] == ("Release", "Fetch requests")
        assert await _names(client, reader, q="Fetch") == ["pull"]

    async def test_coverage_closed_by_the_matrix_does_not_hide_the_process(
        self, client, auth_client, db, tenant
    ):
        await _save(auth_client, levels={"coverage": {"employee": "none"}})
        _, _, reader = await _person(db, tenant, "employee")
        process, step = await _process(db, tenant)
        skill = await self._in_process(db, tenant, process, step)
        assert (
            await client.get("/api/work/containers", headers=reader)
        ).status_code == 403
        assert (await self._place(client, reader, skill))[1] == "Release"

    async def test_a_narrowed_process_leaves_the_skill_as_open_as_it_was(
        self, client, db, tenant
    ):
        _, _, reader = await _person(db, tenant, "employee")
        process, step = await _process(db, tenant)
        skill = await service.record_generated(
            db,
            tenant_id=tenant.id,
            step_id=step.id,
            name="pull",
            body="Do it.",
            user_id=None,
        )
        process.visibility = "restricted"
        await db.commit()
        assert await self._place(client, reader, skill) == (None,) * 5

    async def test_a_deleted_step_and_a_deleted_process(self, auth_client, db, tenant):
        process, step = await _process(db, tenant)
        skill = await self._in_process(db, tenant, process, step)
        headers = dict(auth_client.headers)
        await db.execute(delete(WorkStep).where(WorkStep.id == step.id))
        await db.commit()
        db.expire_all()
        await db.refresh(tenant)
        await db.refresh(skill)
        await db.refresh(process)
        assert await self._place(auth_client, headers, skill) == (
            str(process.id),
            "Release",
            None,
            None,
            None,
        )
        await db.execute(delete(WorkContainer).where(WorkContainer.id == process.id))
        await db.commit()
        await db.refresh(skill)
        assert await self._place(auth_client, headers, skill) == (None,) * 5


class TestTheList:
    async def test_search_filters_and_pages(self, auth_client, db, tenant):
        headers = dict(auth_client.headers)
        process, step = await _process(db, tenant)
        await _skill(
            db,
            tenant,
            "pull",
            title="Collect 100%",
            source="coverage",
            process_id=process.id,
            step_id=step.id,
        )
        await _skill(db, tenant, "sum_up", title="Totals")
        for params, expected in (
            ({"q": "collect"}, ["pull"]),  # the title, in any case
            ({"q": "PULL"}, ["pull"]),  # the name
            ({"q": "relea"}, ["pull"]),  # the process
            ({"q": " fetch "}, ["pull"]),  # the step
            ({"q": "%"}, ["pull"]),  # not a wildcard
            ({"q": "_"}, ["sum_up"]),
            ({"q": "nothing"}, []),
            ({"q": " "}, ["sum_up", "pull"]),
            ({"source": "upload"}, ["sum_up"]),
            ({"source": "coverage"}, ["pull"]),
            ({"process_id": str(process.id)}, ["pull"]),
            ({"process_id": str(process.id), "source": "upload"}, []),
            ({"process_id": str(uuid.uuid4())}, []),
        ):
            assert await _names(auth_client, headers, **params) == expected, params
        page = (await auth_client.get(URL, params={"skip": 1, "limit": 1})).json()
        assert ([i["name"] for i in page["items"]], page["total"]) == (["pull"], 2)
        for bad in (
            {"limit": 201},
            {"limit": 0},
            {"skip": -1},
            {"skip": 10**20},
            {"source": "edit"},
            {"q": "a\x00"},
        ):
            assert (await auth_client.get(URL, params=bad)).status_code == 422, bad

    async def test_the_latest_version_first_then_the_id(self, auth_client, db, tenant):
        same = datetime.now(UTC) - timedelta(days=1)
        skills = [await _skill(db, tenant, name) for name in ("a", "b", "c")]
        await db.execute(
            update(BotSkillVersion)
            .where(BotSkillVersion.skill_id.in_([s.id for s in skills]))
            .values(created_at=same)
        )
        await db.commit()
        # A change of Access is not a new version: the order stays.
        await auth_client.put(
            f"{URL}/{skills[1].id}/access", json={"visibility": "company", "rules": []}
        )
        headers = dict(auth_client.headers)
        by_id = [s.name for s in sorted(skills, key=lambda s: s.id)]
        assert await _names(auth_client, headers) == by_id
        await service.append_version(
            db, skills[2], body="Two", source="edit", user_id=None
        )
        await db.commit()
        rest = [name for name in by_id if name != "c"]
        assert await _names(auth_client, headers) == ["c", *rest]

    async def test_the_fields_and_no_text(self, auth_client, db, tenant, user):
        skill = await _skill(db, tenant, "pull", owner_id=user.id)
        [item] = (await auth_client.get(URL)).json()["items"]
        assert item == (await auth_client.get(f"{URL}/{skill.id}")).json()
        assert set(item) == {
            "id",
            "name",
            "title",
            "source",
            *PLACE,
            "current_version",
            "current_version_at",
            "owner",
            "visibility",
            "my_access",
        }
        assert item["owner"]["user_id"] == str(user.id)


class TestVersions:
    async def test_the_history_and_any_text_of_it(self, client, db, tenant):
        author, _, _ = await _person(db, tenant, "manager")
        _, _, reader = await _person(db, tenant, "employee")
        skill = await _skill(
            db,
            tenant,
            "pull",
            owner_id=author.id,
            visibility="company",
            bodies=("One", "Two"),
        )
        await service.append_version(
            db, skill, body="Three", source="coverage", user_id=None
        )
        await db.commit()
        base = f"{URL}/{skill.id}"
        listed = (await client.get(f"{base}/versions", headers=reader)).json()
        assert [(v["version"], v["author_name"], v["source"]) for v in listed] == [
            (3, None, "coverage"),
            (2, "Manager User", "upload"),
            (1, "Manager User", "upload"),
        ]
        assert set(listed[0]) == {"version", "created_at", "author_name", "source"}
        first = (await client.get(f"{base}/versions/1", headers=reader)).json()
        assert first == {**listed[2], "body": "One", "handed_out": "One"}
        for path, text in (("skill.md", "Three"), ("versions/1/skill.md", "One")):
            r = await client.get(f"{base}/{path}", headers=reader)
            assert (r.status_code, r.text) == (200, text)
            assert r.headers["content-type"] == "text/markdown; charset=utf-8"
            assert r.headers["content-disposition"] == 'attachment; filename="SKILL.md"'
        for path in ("versions/4", "versions/4/skill.md"):
            assert (
                _said(await client.get(f"{base}/{path}", headers=reader)) == NOT_FOUND
            )
        for number in (0, 2**31):
            r = await client.get(f"{base}/versions/{number}", headers=reader)
            assert r.status_code == 422

    async def test_the_stored_text_and_the_one_that_leaves(
        self, auth_client, db, tenant, monkeypatch
    ):
        """The editor starts from the stored one; the preview, Copy and the
        file carry what ``handed_out`` adds."""
        _, step = await _process(db, tenant)
        skill = await _skill(db, tenant, "pull", step_id=step.id)

        async def handed_out(db, tenant_id, step_id, body):
            return f"{body}+{step_id}"

        monkeypatch.setattr(service, "handed_out", handed_out)
        out = f"Do it.+{step.id}"
        base = f"{URL}/{skill.id}"
        read = (await auth_client.get(f"{base}/versions/1")).json()
        assert (read["body"], read["handed_out"]) == ("Do it.", out)
        for path in ("skill.md", "versions/1/skill.md"):
            assert (await auth_client.get(f"{base}/{path}")).text == out


class TestTheMenuEntry:
    async def _entry(self, client, headers):
        me = await client.get("/api/auth/me", headers=headers)
        return me.json()["sections"].get("bot-skills")

    async def test_it_needs_a_skill_to_open_unless_admin(
        self, client, auth_client, db, tenant
    ):
        _, _, hr = await _person(db, tenant, "hr")
        assert await self._entry(client, dict(auth_client.headers)) == "manage"
        assert await self._entry(client, hr) is None
        # The gate does not follow the menu: the list is empty, not refused.
        assert await _names(client, hr) == []
        skill = await _skill(db, tenant, "pull")
        assert await self._entry(client, hr) is None
        skill.visibility = "company"
        await db.commit()
        assert await self._entry(client, hr) == "view"
        skill.deleted_at = datetime.now(UTC)
        await db.commit()
        assert await self._entry(client, hr) is None

    async def test_closed_by_the_matrix(self, client, auth_client, db, tenant):
        _, _, headers = await _person(db, tenant, "employee")
        skill = await _skill(db, tenant, "pull", visibility="company")
        await _save(auth_client, levels={"bot-skills": {"employee": "none"}})
        assert await self._entry(client, headers) is None
        for what in READS:
            assert _said(await _ask(client, headers, skill.id, what)) == ADMIN_ONLY
        assert _said(await client.get(URL, headers=headers)) == ADMIN_ONLY
        await _save(auth_client, hidden=["bot-skills"])
        assert _said(await auth_client.get(URL)) == ADMIN_ONLY

    async def test_nobody_but_the_admin_is_raised_above_view(self, auth_client):
        matrix = (await auth_client.get("/api/settings/section-access")).json()
        [row] = [s for s in matrix["sections"] if s["code"] == "bot-skills"]
        assert row["ceilings"] == dict.fromkeys(
            ("hr", "manager", "recruiter", "hiring_manager", "employee"), "view"
        )
