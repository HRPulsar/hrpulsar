"""HRP-1359: the skill library's service - what a generation leaves in it,
who reads a skill, and the text as it leaves the platform."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
import yaml
from app.core import rbac_hooks
from app.core.errors import AppError
from app.modules.ai_workforce import service as agents_service
from app.modules.auth.models import User
from app.modules.bot_skills import access, service
from app.modules.bot_skills.models import (
    BotSkill,
    BotSkillAccessRule,
    BotSkillVersion,
)
from app.modules.company.models import Tenant
from app.modules.position.models import Position
from app.modules.work import runs_service
from app.modules.work.access import Actor
from app.modules.work.models import WorkContainer, WorkStep
from app.modules.work.skills import slugify
from sqlalchemy import delete, select, true, update

from tests.unit._work_factories import (
    _agent,
    _container,
    _employee,
    _put,
    _step,
    no_mapping_enqueue,
    seeded,
)

__all__ = ["no_mapping_enqueue", "seeded"]


def _file(name: str, text: str = "Do the work.") -> str:
    return (
        f'---\nname: {name}\ndescription: "x"\npack: drafting\n'
        f"construction: acceptance\n---\n\n# The step\n\n{text}\n"
    )


async def _record(db, tenant, step, name="pull", text="Do the work.", **more):
    """One generation of the step, committed as its task would."""
    skill = await service.record_generated(
        db,
        tenant_id=tenant.id,
        step_id=step["id"],
        name=name,
        body=_file(name, text),
        **{"user_id": None, **more},
    )
    await db.commit()
    return skill


async def _history(db, skill) -> list[tuple]:
    """``(number, body, source, author)``, the first version first."""
    rows = await db.execute(
        select(
            BotSkillVersion.version,
            BotSkillVersion.body,
            BotSkillVersion.source,
            BotSkillVersion.created_by_id,
        )
        .where(BotSkillVersion.skill_id == skill.id)
        .order_by(BotSkillVersion.version)
    )
    return [tuple(row) for row in rows]


async def _delete(db, skill) -> None:
    skill.deleted_at = datetime.now(UTC)
    await db.commit()


async def _drop(db, *steps) -> None:
    """The steps gone, as a new breakdown removes them."""
    await db.execute(delete(WorkStep).where(WorkStep.id.in_([s["id"] for s in steps])))
    await db.commit()


@pytest.fixture
async def process(db, tenant, user, seeded):
    return await _container(db, tenant, user)


@pytest.fixture
async def step(db, tenant, process):
    return await _step(db, tenant, process, ["P1"], title="Pull requests")


class TestRecordGenerated:
    async def test_the_first_generation_is_version_1(
        self, db, tenant, user, process, step
    ):
        skill = await _record(db, tenant, step, user_id=user.id)
        assert (skill.name, skill.title, skill.source) == (
            "pull",
            "Pull requests",
            "coverage",
        )
        assert (skill.process_id, skill.step_id) == (process.id, step["id"])
        assert (skill.current_version, skill.deleted_at) == (1, None)
        assert await _history(db, skill) == [(1, _file("pull"), "coverage", user.id)]

    async def test_the_owner_is_the_process_owner_or_who_generated(
        self, db, tenant, user, process, step
    ):
        other = await _employee(db, tenant)
        owned = await _record(db, tenant, step, user_id=other.user_id)
        assert owned.owner_id == user.id
        process.owner_id = None
        await db.commit()
        second = await _step(db, tenant, process, ["P1"], title="Second")
        ownerless = await _record(db, tenant, second, "second", user_id=other.user_id)
        assert ownerless.owner_id == other.user_id

    async def test_the_next_generation_is_the_next_version(
        self, db, tenant, user, step
    ):
        await _record(db, tenant, step, text="One")
        skill = await _record(
            db,
            tenant,
            step,
            text="Two",
            user_id=user.id,
            previous_body=_file("pull", "One"),
        )
        assert skill.current_version == 2
        assert await _history(db, skill) == [
            (1, _file("pull", "One"), "coverage", None),
            (2, _file("pull", "Two"), "coverage", user.id),
        ]

    async def test_the_skill_keeps_its_name_and_follows_the_step_title(
        self, db, tenant, step, session_factory
    ):
        first = await _record(db, tenant, step)
        # Renamed by a request of its own: the task's session still holds
        # the title it read before the model call.
        await db.get(WorkStep, step["id"])
        async with session_factory() as other:
            await other.execute(
                update(WorkStep)
                .where(WorkStep.id == step["id"])
                .values(title="Fetch requests")
            )
            await other.commit()
        skill = await _record(
            db, tenant, step, "fetch-requests", previous_body=_file("pull")
        )
        assert (skill.id, skill.name, skill.title) == (
            first.id,
            "pull",
            "Fetch requests",
        )
        assert [body for _, body, _, _ in await _history(db, skill)] == [
            _file("pull"),
            _file("pull"),
        ]

    async def test_after_a_deletion_a_new_skill_starts_without_the_old_text(
        self, db, tenant, step
    ):
        old = await _record(db, tenant, step, text="Deleted")
        await _delete(db, old)
        new = await _record(
            db, tenant, step, text="New", previous_body=_file("pull", "Deleted")
        )
        assert (new.id == old.id, new.name) == (False, "pull")
        assert await _history(db, new) == [(1, _file("pull", "New"), "coverage", None)]
        assert len(await _history(db, old)) == 1

    async def test_a_text_the_library_never_got_goes_in_first(
        self, db, tenant, user, step
    ):
        await _record(db, tenant, step, text="One", user_id=user.id)
        skill = await _record(
            db,
            tenant,
            step,
            text="Three",
            user_id=user.id,
            # Written by the previous release under a name of its own.
            previous_body=_file("another-name", "Two"),
        )
        assert skill.current_version == 3
        assert await _history(db, skill) == [
            (1, _file("pull", "One"), "coverage", user.id),
            (2, _file("pull", "Two"), "coverage", None),
            (3, _file("pull", "Three"), "coverage", user.id),
        ]

    async def test_a_text_with_no_skill_becomes_its_version_1(
        self, db, tenant, user, step
    ):
        skill = await _record(
            db,
            tenant,
            step,
            text="Two",
            user_id=user.id,
            previous_body=_file("pull", "One"),
        )
        assert await _history(db, skill) == [
            (1, _file("pull", "One"), "coverage", None),
            (2, _file("pull", "Two"), "coverage", user.id),
        ]

    @pytest.mark.parametrize("blank", [None, "", " \n"])
    async def test_a_blank_previous_text_is_none(self, db, tenant, step, blank):
        skill = await _record(db, tenant, step, previous_body=blank)
        assert skill.current_version == 1

    async def test_edits_between_two_generations_do_not_repeat_the_first(
        self, db, tenant, user, step
    ):
        skill = await _record(db, tenant, step, text="One")
        for source in ("edit", "upload"):
            await service.append_version(
                db,
                skill,
                body=_file("pull", source),
                source=source,
                user_id=user.id,
            )
        await db.commit()
        skill = await _record(
            db, tenant, step, text="Two", previous_body=_file("pull", "One")
        )
        assert [(n, source) for n, _, source, _ in await _history(db, skill)] == [
            (1, "coverage"),
            (2, "edit"),
            (3, "upload"),
            (4, "coverage"),
        ]

    async def test_a_step_made_anew_continues_its_skill(
        self, db, tenant, process, step
    ):
        old = await _record(db, tenant, step)
        await _drop(db, step)
        again = await _step(db, tenant, process, ["P1"], title="Pull requests")
        skill = await _record(db, tenant, again, text="Two")
        assert (skill.id, skill.step_id) == (old.id, again["id"])
        assert skill.current_version == 2

    async def test_two_steps_of_one_name_made_anew_get_their_own_skills_back(
        self, db, tenant, process, step
    ):
        """The model calls both files ``pull``; the title tells whose is
        whose, whichever step is generated first."""
        other = await _step(db, tenant, process, ["P1"], title="Pull invoices")
        requests = await _record(db, tenant, step)
        invoices = await _record(db, tenant, other)
        assert (requests.name, invoices.name) == ("pull", "pull-2")
        await _drop(db, step, other)
        for title, old in (("Pull invoices", invoices), ("Pull requests", requests)):
            again = await _step(db, tenant, process, ["P1"], title=title)
            skill = await _record(db, tenant, again, text="Two")
            assert (skill.id, skill.name) == (old.id, old.name)
            assert (await _history(db, skill))[-1][:2] == (
                2,
                _file(old.name, "Two"),
            )

    async def test_of_several_left_skills_the_latest_changed_is_continued(
        self, db, tenant, process, step
    ):
        twin = await _step(db, tenant, process, ["P1"], title="Pull requests")
        first = await _record(db, tenant, step)
        second = await _record(db, tenant, twin)
        assert second.name == "pull-2"
        await _record(db, tenant, step, text="Two", previous_body=_file("pull"))
        await _drop(db, step, twin)
        for expected in (first, second):
            again = await _step(db, tenant, process, ["P1"], title="Pull requests")
            assert (await _record(db, tenant, again)).id == expected.id

    async def test_a_left_skill_with_a_cut_name_is_continued(
        self, db, tenant, process, step
    ):
        long = "a" * 100
        await _record(db, tenant, step, long)
        other = await _step(db, tenant, process, ["P1"], title="Second")
        cut = await _record(db, tenant, other, long)
        await _drop(db, other)
        again = await _step(db, tenant, process, ["P1"], title="Second")
        assert (await _record(db, tenant, again, long)).id == cut.id

    async def test_a_step_that_lost_a_skill_brings_nothing_to_the_one_it_joins(
        self, db, tenant, process, step
    ):
        gone = await _record(db, tenant, step, "gone")
        await _delete(db, gone)
        left = await _step(db, tenant, process, ["P1"], title="Pull requests")
        orphan = await _record(db, tenant, left)
        await _drop(db, left)
        skill = await _record(db, tenant, step, text="New", previous_body=_file("gone"))
        assert skill.id == orphan.id
        assert [body for _, body, _, _ in await _history(db, skill)] == [
            _file("pull"),
            _file("pull", "New"),
        ]

    @pytest.mark.parametrize(
        ("other", "name"),
        [
            ("another process", "pull-2"),
            ("uploaded", "pull-2"),
            ("deleted", "pull"),
            ("on its step", "pull-2"),
            ("another title", "pull-2"),
            ("pull-1", "pull"),
            ("pull-request", "pull"),
            ("push", "pull"),
            ("push-2", "pull"),
        ],
    )
    async def test_only_what_the_old_step_left_in_the_process_is_continued(
        self, db, tenant, user, process, step, other, name
    ):
        old = await _record(db, tenant, step)
        if other != "on its step":
            await _drop(db, step)
        await db.refresh(old)
        if other == "another process":
            old.process_id = (await _container(db, tenant, user, title="B")).id
        elif other == "uploaded":
            old.source = "upload"
        elif other == "deleted":
            old.deleted_at = datetime.now(UTC)
        elif other == "another title":
            old.title = "Pull"
        elif other != "on its step":
            old.name = other
        await db.commit()
        again = await _step(db, tenant, process, ["P1"], title="Pull requests")
        skill = await _record(db, tenant, again)
        assert skill.id != old.id
        assert (skill.current_version, skill.name) == (1, name)

    @pytest.mark.parametrize("name", ["2024", "on", "null", "2024-13-45"])
    async def test_a_name_yaml_reads_as_something_else_stays_a_text(
        self, db, tenant, step, name
    ):
        await _record(db, tenant, step, name)
        skill = await _record(
            db, tenant, step, name, text="Two", previous_body=_file(name)
        )
        assert skill.name == name
        bodies = [body for _, body, _, _ in await _history(db, skill)]
        assert len(bodies) == 2
        for body in bodies:
            assert yaml.safe_load(body.split("---\n")[1])["name"] == name

    async def test_a_taken_name_is_numbered_in_the_file_too(
        self, db, tenant, process, step
    ):
        await _record(db, tenant, step)
        for number in (2, 3):
            more = await _step(db, tenant, process, ["P1"], title=f"Pull {number}")
            skill = await _record(db, tenant, more)
            assert skill.name == f"pull-{number}"
            assert await _history(db, skill) == [
                (1, _file(f"pull-{number}"), "coverage", None)
            ]

    @pytest.mark.parametrize(
        ("long", "numbered"),
        [
            ("a" * 64, "a" * 62 + "-2"),
            ("a" * 61 + "-bc", "a" * 61 + "-2"),
        ],
    )
    async def test_a_numbered_name_is_one_a_bot_takes(
        self, db, tenant, process, step, long, numbered
    ):
        """64 characters and no "--" (Agent Skills): the kit's folder is made
        of it unchanged. A step made anew still finds the skill by it."""
        await _record(db, tenant, step, long)
        more = await _step(db, tenant, process, ["P1"], title="Second")
        skill = await _record(db, tenant, more, long)
        assert skill.name == numbered == slugify(numbered)
        await _drop(db, more)
        again = await _step(db, tenant, process, ["P1"], title="Second")
        assert (await _record(db, tenant, again, long)).id == skill.id

    async def test_nothing_is_committed(self, db, tenant, step, session_factory):
        # The rollback expires the fixture's row.
        tenant_id = tenant.id
        await service.record_generated(
            db,
            tenant_id=tenant_id,
            step_id=step["id"],
            name="pull",
            body=_file("pull"),
            user_id=None,
        )
        await db.rollback()
        async with session_factory() as other:
            assert (
                await other.scalars(
                    select(BotSkill).where(BotSkill.tenant_id == tenant_id)
                )
            ).all() == []

    async def test_a_step_of_another_tenant_is_not_found(self, db, step):
        stranger = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(stranger)
        await db.commit()
        for step_id, tenant in ((step["id"], stranger), (uuid.uuid4(), stranger)):
            with pytest.raises(AppError) as refused:
                await _record(db, tenant, {"id": step_id})
            assert (refused.value.code, refused.value.status_code) == (
                "work_step_not_found",
                404,
            )


async def _blocked(task: asyncio.Task) -> None:
    """The other writer waits for the lock and has not failed."""
    await asyncio.sleep(0.3)
    assert not task.done(), task.exception() or task.result()


class TestTwoWritersAtOnce:
    async def test_two_versions_get_two_numbers(
        self, db, tenant, step, session_factory
    ):
        skill = await _record(db, tenant, step, text="One")

        async def edit(session, text):
            found = await session.get(BotSkill, skill.id)
            await service.append_version(
                session, found, body=text, source="edit", user_id=None
            )

        async with session_factory() as one, session_factory() as two:
            # Read by both before either writes: the number is the row's.
            await two.get(BotSkill, skill.id)
            await edit(one, "Two")
            waiting = asyncio.create_task(edit(two, "Three"))
            await _blocked(waiting)
            await one.commit()
            await waiting
            await two.commit()
        assert [(n, body) for n, body, _, _ in await _history(db, skill)] == [
            (1, _file("pull", "One")),
            (2, "Two"),
            (3, "Three"),
        ]
        await db.refresh(skill)
        assert skill.current_version == 3

    async def test_two_new_skills_of_one_name(
        self, db, tenant, process, step, session_factory
    ):
        more = await _step(db, tenant, process, ["P1"], title="Second")

        async def record(session, step_id):
            skill = await service.record_generated(
                session,
                tenant_id=tenant.id,
                step_id=step_id,
                name="pull",
                body=_file("pull"),
                user_id=None,
            )
            return skill.name

        async with session_factory() as one, session_factory() as two:
            assert await record(one, step["id"]) == "pull"
            waiting = asyncio.create_task(record(two, more["id"]))
            await _blocked(waiting)
            await one.commit()
            assert await waiting == "pull-2"
            await two.commit()

    async def test_a_version_of_a_skill_deleted_meanwhile_is_refused(
        self, db, tenant, step, session_factory
    ):
        skill = await _record(db, tenant, step)
        async with session_factory() as one, session_factory() as two:
            held = await two.get(BotSkill, skill.id)
            (await one.get(BotSkill, skill.id)).deleted_at = datetime.now(UTC)
            await one.flush()
            waiting = asyncio.create_task(
                service.append_version(
                    two, held, body="late", source="edit", user_id=None
                )
            )
            await _blocked(waiting)
            await one.commit()
            with pytest.raises(AppError) as refused:
                await waiting
            assert refused.value.code == "bot_skill_not_found"
        assert len(await _history(db, skill)) == 1


class TestWithName:
    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("---\nname: a\n---\nname: a\n", "---\nname: b\n---\nname: a\n"),
            ("---\nx: 1\nname:\n---", "---\nx: 1\nname: b\n---"),
            ("---\r\nname: a\r\n---\r\nz", "---\r\nname: b\r\n---\r\nz"),
            # No frontmatter, no line in it, not closed: as it was.
            ("name: a\n", "name: a\n"),
            ("---\n---\nname: a\n", "---\n---\nname: a\n"),
            ("---\nx: 1\n  name: a\n---\n", "---\nx: 1\n  name: a\n---\n"),
            ("---\nname: a\n", "---\nname: a\n"),
            ("", ""),
        ],
    )
    def test_only_the_line_of_the_frontmatter_changes(self, body, expected):
        assert service.with_name(body, "b") == expected

    @pytest.mark.parametrize(
        ("name", "line"),
        [
            ("pull-2", "pull-2"),
            ("2024-2", "2024-2"),
            ("2024", '"2024"'),
            ("yes", '"yes"'),
            ("2024-10-01", '"2024-10-01"'),
            # Not a date, and not a value YAML can build either.
            ("2024-13-45", '"2024-13-45"'),
            ("a: b", '"a: b"'),
            ("*x", '"*x"'),
        ],
    )
    def test_quotes_only_where_yaml_would_not_read_the_name(self, name, line):
        body = service.with_name("---\nname: a\n---\n", name)
        assert body == f"---\nname: {line}\n---\n"
        assert yaml.safe_load(body.split("---\n")[1]) == {"name": name}


def _actor(user_id, tenant, *roles, employee=None, position_id=None, manage=False):
    return Actor(
        user_id=user_id,
        tenant_id=tenant.id,
        manage=manage,
        role_codes=roles,
        employee_id=employee.id if employee else None,
        position_id=position_id,
    )


async def _listed(db, tenant, condition) -> list[str]:
    cards, total = await service.list_skills(
        db, tenant.id, visible_to=condition, process_visible_to=true()
    )
    assert total == len(cards)
    return [card.skill.name for card in cards]


async def _sees(db, tenant, condition) -> set[str]:
    return set(await _listed(db, tenant, condition))


class TestAccess:
    @pytest.fixture
    async def library(self, db, tenant, user):
        """A skill per way in, every one ``restricted`` but ``open``."""
        position = Position(tenant_id=tenant.id, title="Lead", source="manual")
        db.add(position)
        await db.commit()
        employee = await _employee(db, tenant, position=position)
        skills = {}
        for name, owner, visibility, rule in (
            ("open", user.id, "company", {"employee_id": employee.id}),
            ("mine", employee.user_id, "restricted", None),
            ("role", user.id, "restricted", {"role_code": "recruiter"}),
            ("hr", user.id, "restricted", {"role_code": "hr"}),
            ("position", user.id, "restricted", {"position_id": position.id}),
            ("person", user.id, "restricted", {"employee_id": employee.id}),
            ("closed", None, "restricted", None),
            ("deleted", employee.user_id, "company", None),
        ):
            skill = BotSkill(
                tenant_id=tenant.id,
                name=name,
                title=name,
                source="upload",
                owner_id=owner,
                visibility=visibility,
                current_version=0,
            )
            db.add(skill)
            await service.append_version(
                db, skill, body=name, source="upload", user_id=None
            )
            if rule:
                db.add(
                    BotSkillAccessRule(tenant_id=tenant.id, skill_id=skill.id, **rule)
                )
            skills[name] = skill
        skills["deleted"].deleted_at = datetime.now(UTC)
        await db.commit()
        return skills, employee, position

    async def test_who_sees_what(self, db, tenant, library):
        _, employee, position = library
        everything = {"open", "mine", "role", "hr", "position", "person", "closed"}
        nobody = uuid.uuid4()
        for actor, expected in (
            (_actor(nobody, tenant, "admin"), everything),
            (_actor(nobody, tenant, "employee"), {"open"}),
            (_actor(nobody, tenant), {"open"}),
            (_actor(employee.user_id, tenant, "employee"), {"open", "mine"}),
            (_actor(nobody, tenant, "recruiter"), {"open", "role"}),
            # Who reads every process of Coverage reads no more than this.
            (_actor(nobody, tenant, "hr", manage=True), {"open", "hr"}),
            (_actor(nobody, tenant, position_id=position.id), {"open", "position"}),
            (_actor(nobody, tenant, employee=employee), {"open", "person"}),
        ):
            assert await _sees(db, tenant, access.visible(actor)) == expected, actor
        assert await _sees(db, tenant, access.visible_to_key()) == {"open"}

    async def test_what_a_reader_may_do(self, db, tenant, library):
        skills, employee, _ = library
        reader = _actor(employee.user_id, tenant, "employee", employee=employee)
        assert await access.level(db, reader, skills["mine"]) == "owner"
        assert await access.level(db, reader, skills["person"]) == "edit"
        # A rule kept on a company-wide skill gives no right to edit it.
        assert await access.level(db, reader, skills["open"]) == "read"
        admin = _actor(employee.user_id, tenant, "employee", "admin")
        assert await access.level(db, admin, skills["mine"]) == "admin"

    async def test_the_admin_roles_are_the_editions(self, tenant, monkeypatch):
        """Asked through the hook on each call, the way EE rebinds it."""
        actor = _actor(uuid.uuid4(), tenant, "operator")
        assert not access.is_admin(actor)
        monkeypatch.setattr(
            rbac_hooks, "admin_equivalent_codes", lambda: frozenset({"operator"})
        )
        assert access.is_admin(actor)

    async def test_hidden_deleted_foreign_and_unknown_are_one_404(
        self, db, tenant, library
    ):
        skills, _, _ = library
        stranger = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(stranger)
        await db.commit()
        employee = access.visible(_actor(uuid.uuid4(), tenant, "employee"))
        for where, skill_id, condition in (
            (tenant.id, skills["closed"].id, employee),
            # Whatever the condition says, a deleted skill is gone.
            (tenant.id, skills["deleted"].id, true()),
            (stranger.id, skills["open"].id, true()),
            (tenant.id, uuid.uuid4(), true()),
        ):
            for read in (
                service.get_skill(db, where, skill_id, visible_to=condition),
                service.list_versions(db, where, skill_id, visible_to=condition),
                service.get_version(db, where, skill_id, 1, visible_to=condition),
            ):
                with pytest.raises(AppError) as refused:
                    await read
                assert (refused.value.code, refused.value.status_code) == (
                    "bot_skill_not_found",
                    404,
                )
        assert "deleted" not in await _sees(db, tenant, true())
        assert await _sees(db, stranger, true()) == set()


class TestReading:
    async def test_any_version_is_read_and_the_last_is_current(self, db, tenant, step):
        await _record(db, tenant, step, text="One")
        skill = await _record(
            db, tenant, step, text="Two", previous_body=_file("pull", "One")
        )
        args = {"visible_to": true()}
        assert (await service.get_skill(db, tenant.id, skill.id, **args)).id == skill.id
        versions = await service.list_versions(db, tenant.id, skill.id, **args)
        assert [v.version for v in versions] == [2, 1]
        first = await service.get_version(db, tenant.id, skill.id, 1, **args)
        assert first.body == _file("pull", "One")
        with pytest.raises(AppError) as refused:
            await service.get_version(db, tenant.id, skill.id, 3, **args)
        assert refused.value.code == "bot_skill_not_found"

    async def test_the_latest_changed_skill_comes_first(
        self, db, tenant, process, step
    ):
        await _record(db, tenant, step)
        more = await _step(db, tenant, process, ["P1"], title="Second")
        await _record(db, tenant, more, "second")
        await _record(db, tenant, step, text="Two", previous_body=_file("pull"))
        assert await _listed(db, tenant, true()) == ["pull", "second"]

    async def test_current_bodies_of_the_living_skills(self, db, tenant, process, step):
        bare, gone = [
            await _step(db, tenant, process, ["P1"], title=title)
            for title in ("Bare", "Gone")
        ]
        skill = await _record(db, tenant, step)
        await service.append_version(
            db, skill, body="edited", source="edit", user_id=None
        )
        await _delete(db, await _record(db, tenant, gone, "gone"))
        ids = [step["id"], bare["id"], gone["id"]]
        assert await service.current_bodies(db, tenant.id, ids) == {
            step["id"]: service.StepSkillText(skill.id, "pull", 2, "edited")
        }
        assert await service.current_bodies(db, uuid.uuid4(), ids) == {}
        assert await service.current_bodies(db, tenant.id, []) == {}


class TestHandedOut:
    async def test_the_report_section_is_added_once_and_only_with_a_key(
        self, db, tenant, user, step
    ):
        async def out(step_id, body=_file("pull"), tenant_id=tenant.id):
            return await service.handed_out(db, tenant_id, step_id, body)

        bot = await _agent(db, tenant, user, "extraction", name="Alpha")
        await _put(db, tenant, step, bot)
        assert await out(step["id"]) == _file("pull")
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        section = runs_service.report_section(step["id"], "pipeline", "en")
        handed = await out(step["id"])
        assert handed == _file("pull") + section
        assert await out(step["id"], handed) == handed
        # No step, another tenant's step, a step that is gone.
        assert await out(None) == _file("pull")
        assert await out(step["id"], tenant_id=uuid.uuid4()) == _file("pull")
        assert await out(uuid.uuid4()) == _file("pull")

    async def test_the_section_is_not_in_the_library(self, db, tenant, user, step):
        bot = await _agent(db, tenant, user, "extraction", name="Alpha")
        await _put(db, tenant, step, bot)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        skill = await _record(db, tenant, step)
        assert await _history(db, skill) == [(1, _file("pull"), "coverage", None)]


async def test_the_skill_outlives_its_step_process_and_people(
    db, tenant, user, process, step
):
    """The links go empty; a deleted position and employee take their rules."""
    skill = await _record(db, tenant, step, user_id=user.id)
    position = Position(tenant_id=tenant.id, title="Lead", source="manual")
    db.add(position)
    await db.flush()
    db.add(
        BotSkillAccessRule(
            tenant_id=tenant.id, skill_id=skill.id, position_id=position.id
        )
    )
    await db.commit()
    await db.delete(position)
    await db.execute(delete(WorkContainer).where(WorkContainer.id == process.id))
    await db.commit()
    await db.refresh(skill)
    assert (skill.process_id, skill.step_id) == (None, None)
    rules = select(BotSkillAccessRule).where(BotSkillAccessRule.skill_id == skill.id)
    assert (await db.scalars(rules)).all() == []
    assert (await db.get(User, user.id)).id == skill.owner_id
