"""HRP-1359: every bot instruction becomes a skill of the library
(``hrp1359skills``), and ``api_keys`` learn a scope (``hrp1364scope``). On a
database built by ``alembic upgrade heads``, over rows written the way the
previous release left them, inside a transaction that is rolled back."""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
import yaml
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.core.sections import LEVELS, SECTIONS_BY_CODE
from app.modules.bot_skills import service
from app.modules.bot_skills.models import (
    SKILL_RULE_ROLE_CODES,
    BotSkill,
    BotSkillAccessRule,
)
from app.modules.position.models import Position
from app.modules.work.models import WorkContainerAccessRule
from sqlalchemy import select

from tests.unit._work_factories import _container, _employee, _step, seeded
from tests.unit.test_hrp1325_bot_migrations import _migration
from tests.unit.test_schema_drift import migrated_engine as _migrated_engine
from tests.unit.test_work_agent_bundle import _ready_skill

__all__ = ["seeded"]
migrated_engine = _migrated_engine

SKILLS = "hrp1359skills_bot_skill_library"
SCOPE = "hrp1364scope_api_key_scope"
MADE = datetime.now(UTC) - timedelta(days=30)


def _file(name: str, text: str = "Do the work.") -> str:
    return (
        f'---\nname: {name}\ndescription: "name: x"\npack: drafting\n'
        f"construction: acceptance\n---\n\n# The step\n\nname: {name}\n{text}\n"
    )


class _Db:
    """Rows of the previous release in plain SQL, and what became of them."""

    def __init__(self, conn: sa.Connection) -> None:
        self.conn = conn
        self.migration = _migration(SKILLS)
        self.tenant = self.new_tenant()
        self.user = self.new_user()
        self.process = self.new_process(owner_id=self.user)

    def add(self, table: str, **values) -> uuid.UUID:
        names = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        return self.conn.execute(
            sa.text(f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING id"),
            values,
        ).scalar_one()

    def new_tenant(self, **values) -> uuid.UUID:
        slug = f"hrp1359-{uuid.uuid4().hex[:10]}"
        return self.add("tenants", name=slug, slug=slug, **values)

    def new_user(self) -> uuid.UUID:
        return self.add(
            "users",
            tenant_id=self.tenant,
            email=f"{uuid.uuid4().hex}@test.com",
            password_hash="x",
            first_name="A",
            last_name="B",
        )

    def new_process(self, **values) -> uuid.UUID:
        return self.add(
            "work_containers",
            **{
                "tenant_id": self.tenant,
                "type": "process",
                "title": "Requests",
                "catalog_version": "v1.2",
                **values,
            },
        )

    def instruction(
        self, content: str | None, *, process=None, tenant=None, title="Pull", **values
    ) -> uuid.UUID:
        """A step with its ``work_step_skills`` row; the step's id."""
        tenant = tenant or self.tenant
        step = self.add(
            "work_steps",
            tenant_id=tenant,
            container_id=process or self.process,
            position=1,
            title=title,
        )
        self.add(
            "work_step_skills",
            **{
                "tenant_id": tenant,
                "step_id": step,
                "content": content,
                "skill_name": "pull",
                "status": "ready",
                "catalog_version": "v1.2",
                "generated_at": MADE,
                **values,
            },
        )
        return step

    def copy(self) -> None:
        with Operations.context(MigrationContext.configure(self.conn)):
            self.migration.copy_instructions()

    def skills(self, step: uuid.UUID) -> list[sa.RowMapping]:
        return list(
            self.conn.execute(
                sa.text(
                    "SELECT b.*, v.version, v.body, v.source AS version_source, "
                    "v.created_at AS version_at, v.created_by_id "
                    "FROM bot_skills b JOIN bot_skill_versions v ON v.skill_id = b.id "
                    "WHERE b.step_id = :s"
                ),
                {"s": step},
            ).mappings()
        )

    def skill(self, step: uuid.UUID) -> sa.RowMapping:
        (row,) = self.skills(step)
        return row

    def rules(self, step: uuid.UUID) -> set[tuple]:
        return {
            tuple(row)
            for row in self.conn.execute(
                sa.text(
                    "SELECT r.tenant_id, r.role_code, r.position_id, r.employee_id "
                    "FROM bot_skill_access_rules r JOIN bot_skills b "
                    "ON b.id = r.skill_id WHERE b.step_id = :s"
                ),
                {"s": step},
            )
        }


@pytest.fixture
def old(migrated_engine):
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            yield _Db(conn)
        finally:
            tx.rollback()


@pytest.mark.migrations
class TestInstructionsBecomeSkills:
    def test_a_ready_instruction_is_version_1(self, old):
        body = _file("pull")
        step = old.instruction(body, title="Pull requests", generated_by_id=old.user)
        old.copy()
        row = old.skill(step)
        assert (row["name"], row["title"], row["source"]) == (
            "pull",
            "Pull requests",
            "coverage",
        )
        assert (row["tenant_id"], row["process_id"]) == (old.tenant, old.process)
        assert (row["current_version"], row["version"]) == (1, 1)
        assert (row["body"], row["version_source"]) == (body, "coverage")
        assert (row["version_at"], row["created_by_id"]) == (MADE, old.user)
        assert row["deleted_at"] is None

    @pytest.mark.parametrize("status", ["failed", "generating"])
    def test_the_last_working_file_of_an_unfinished_run_is_kept(self, old, status):
        """With no author: the row names whoever started the run that did
        not finish, not the one the text was made for."""
        step = old.instruction(_file("pull"), status=status, generated_by_id=old.user)
        old.copy()
        row = old.skill(step)
        assert (row["body"], row["created_by_id"]) == (_file("pull"), None)

    @pytest.mark.parametrize("status", ["ready", "failed", "generating"])
    @pytest.mark.parametrize("content", [None, "", " \n\t"])
    def test_an_instruction_with_no_text_is_not_copied(self, old, status, content):
        step = old.instruction(content, status=status)
        old.copy()
        assert old.skills(step) == []

    def test_a_file_written_for_another_role_is_copied(self, old):
        packs = old.conn.execute(
            sa.text("SELECT id FROM ai_agent_packs WHERE tenant_id IS NULL LIMIT 2")
        ).scalars()
        named, filed = packs
        step = old.instruction(_file("pull"), pack_id=filed)
        old.conn.execute(
            sa.text("UPDATE work_steps SET manual_pack_id = :p WHERE id = :s"),
            {"p": named, "s": step},
        )
        old.copy()
        assert old.skill(step)["body"] == _file("pull")

    def test_an_archived_process_is_copied(self, old):
        process = old.new_process(status="archived")
        step = old.instruction(_file("pull"), process=process)
        old.copy()
        assert old.skill(step)["process_id"] == process

    def test_a_deleted_step_or_process_left_nothing_to_copy(self, old):
        process = old.new_process()
        gone = [
            old.instruction(_file("one")),
            old.instruction(_file("two"), process=process),
        ]
        old.conn.execute(
            sa.text("DELETE FROM work_steps WHERE id = :i"), {"i": gone[0]}
        )
        old.conn.execute(
            sa.text("DELETE FROM work_containers WHERE id = :i"), {"i": process}
        )
        old.copy()
        count = "SELECT count(*) FROM bot_skills WHERE tenant_id = :t"
        assert old.conn.execute(sa.text(count), {"t": old.tenant}).scalar_one() == 0

    def test_the_owner_is_the_process_owner_or_nobody(self, old):
        mine = old.instruction(_file("mine"), skill_name="mine")
        nobody = old.instruction(
            _file("nobody"),
            skill_name="nobody",
            process=old.new_process(owner_id=None),
            generated_by_id=old.user,
        )
        old.copy()
        assert old.skill(mine)["owner_id"] == old.user
        assert old.skill(nobody)["owner_id"] is None

    @pytest.mark.parametrize("visibility", ["company", "restricted"])
    def test_access_is_copied_and_the_people_of_the_steps_are_not(
        self, old, visibility
    ):
        process = old.new_process(visibility=visibility)
        position = old.add(
            "positions", tenant_id=old.tenant, title="Lead", source="manual"
        )
        named, doer = (
            old.add(
                "employees",
                tenant_id=old.tenant,
                user_id=old.new_user(),
                hire_date=MADE.date(),
                status="active",
            )
            for _ in range(2)
        )
        for target in (
            {"role_code": "manager"},
            {"position_id": position},
            {"employee_id": named},
        ):
            old.add(
                "work_container_access_rules",
                tenant_id=old.tenant,
                container_id=process,
                **target,
            )
        step = old.instruction(_file("pull"), process=process)
        old.conn.execute(
            sa.text("UPDATE work_steps SET accountable_employee_id = :e WHERE id = :s"),
            {"e": doer, "s": step},
        )
        old.copy()
        assert old.skill(step)["visibility"] == visibility
        assert old.rules(step) == {
            (old.tenant, "manager", None, None),
            (old.tenant, None, position, None),
            (old.tenant, None, None, named),
        }

    @pytest.mark.parametrize("name", [None, "", "  "])
    def test_an_instruction_with_no_name_gets_one_in_the_file_too(self, old, name):
        step = old.instruction(_file("from-the-file"), skill_name=name)
        old.copy()
        row = old.skill(step)
        assert row["name"] == "step-skill"
        # The line of the frontmatter only: the text below it says the same.
        assert row["body"] == _file("from-the-file").replace(
            "---\nname: from-the-file", "---\nname: step-skill"
        )

    def test_the_file_follows_the_name_of_the_row(self, old):
        step = old.instruction(_file("other"), skill_name="pull")
        old.copy()
        assert old.skill(step)["body"] == _file("other").replace(
            "---\nname: other", "---\nname: pull"
        )

    @pytest.mark.parametrize("name", ["2024", "on", "null", "2024-10-01"])
    def test_a_name_yaml_reads_as_something_else_is_quoted(self, old, name):
        step = old.instruction(_file(name), skill_name=name)
        old.copy()
        row = old.skill(step)
        assert row["name"] == name
        assert row["body"] == _file(name).replace(
            f"---\nname: {name}\n", f'---\nname: "{name}"\n'
        )
        assert yaml.safe_load(row["body"].split("---\n")[1])["name"] == name

    @pytest.mark.parametrize(
        "text",
        [
            "# The step\n\nname: other\n",
            "---\ndescription: x\n---\n\nname: other\n",
            "---\nname: other\nno closing fence\n",
        ],
    )
    def test_a_text_with_no_name_line_is_copied_as_it_is(self, old, text):
        step = old.instruction(text)
        old.copy()
        row = old.skill(step)
        assert (row["name"], row["body"]) == ("pull", text)

    def test_a_repeated_name_is_numbered_in_the_order_of_generation(self, old):
        undated = old.instruction(_file("pull"), generated_at=None)
        later = old.instruction(_file("pull"), generated_at=MADE + timedelta(days=1))
        first = old.instruction(_file("pull"))
        # Holds ``pull-2`` by itself and keeps it, though it is made last.
        own = old.instruction(
            _file("pull-2"), skill_name="pull-2", generated_at=datetime.now(UTC)
        )
        old.copy()
        names = {s: old.skill(s)["name"] for s in (first, later, undated, own)}
        assert names == {
            first: "pull",
            later: "pull-3",
            undated: "pull-4",
            own: "pull-2",
        }
        assert old.skill(first)["body"] == _file("pull")
        assert old.skill(later)["body"] == _file("pull").replace(
            "---\nname: pull", "---\nname: pull-3"
        )

    def test_two_made_at_one_moment_are_ordered_by_id(self, old):
        high = old.instruction(_file("pull"), id=uuid.UUID(int=2))
        low = old.instruction(_file("pull"), id=uuid.UUID(int=1))
        old.copy()
        assert (old.skill(low)["name"], old.skill(high)["name"]) == ("pull", "pull-2")

    @pytest.mark.parametrize(
        ("name", "numbered"),
        [
            ("a" * 62, "a" * 62 + "-2"),
            ("a" * 63, "a" * 62 + "-2"),
            ("a" * 64, "a" * 62 + "-2"),
            # Cut at a hyphen: the format takes no "--".
            ("a" * 61 + "-bc", "a" * 61 + "-2"),
            # A name as long as the column stays with its first holder.
            ("a" * 100, "a" * 62 + "-2"),
        ],
    )
    def test_a_numbered_name_keeps_the_limit_of_the_format(self, old, name, numbered):
        first, second = (
            old.instruction(_file(name), skill_name=name, id=uuid.UUID(int=n))
            for n in (1, 2)
        )
        old.copy()
        assert old.skill(first)["name"] == name
        row = old.skill(second)
        assert row["name"] == numbered
        assert yaml.safe_load(row["body"].split("---\n")[1])["name"] == numbered

    def test_tenants_do_not_share_names_and_a_demo_is_one_of_them(self, old):
        mine = old.instruction(_file("pull"))
        demo = old.new_tenant(is_demo=True)
        process = old.new_process(tenant_id=demo)
        theirs = old.instruction(_file("pull"), tenant=demo, process=process)
        old.copy()
        assert old.skill(mine)["name"] == old.skill(theirs)["name"] == "pull"
        assert old.skill(theirs)["tenant_id"] == demo

    def test_made_at_falls_back_to_the_last_change(self, old):
        changed = MADE - timedelta(days=5)
        step = old.instruction(_file("pull"), generated_at=None, updated_at=changed)
        old.copy()
        assert old.skill(step)["version_at"] == changed

    def test_a_second_run_adds_nothing(self, old):
        old.add(
            "work_container_access_rules",
            tenant_id=old.tenant,
            container_id=old.process,
            role_code="manager",
        )
        alive = old.instruction(_file("pull"))
        deleted = old.instruction(_file("gone"), skill_name="gone")
        old.copy()
        old.conn.execute(
            sa.text("UPDATE bot_skills SET deleted_at = now() WHERE step_id = :s"),
            {"s": deleted},
        )
        # Closed by the owner since: a second run does not open it again.
        old.conn.execute(sa.text("DELETE FROM bot_skill_access_rules"))
        before = [old.skill(alive), old.skill(deleted)]
        # And one that is new to it takes a free name beside the living.
        fresh = old.instruction(_file("pull"))
        old.copy()
        assert [old.skill(alive), old.skill(deleted)] == before
        assert old.rules(alive) == set()
        assert old.skill(fresh)["name"] == "pull-2"
        assert old.rules(fresh) == {(old.tenant, "manager", None, None)}

    def test_downgrade_drops_the_library_and_upgrade_starts_from_the_steps(self, old):
        step = old.instruction(_file("pull"))
        old.copy()
        skill = old.skill(step)
        old.add(
            "bot_skill_versions",
            tenant_id=old.tenant,
            skill_id=skill["id"],
            version=2,
            body="later",
            source="edit",
        )
        with Operations.context(MigrationContext.configure(old.conn)):
            old.migration.downgrade()
            left = sa.inspect(old.conn).get_table_names()
            assert not [name for name in left if name.startswith("bot_skill")]
            old.migration.upgrade()
        row = old.skill(step)
        assert row["id"] != skill["id"]
        assert (row["version"], row["body"]) == (1, _file("pull"))

    def test_an_empty_database_upgrades(self, old):
        old.conn.execute(sa.text("DELETE FROM work_step_skills"))
        old.copy()


@pytest.mark.migrations
class TestWhoCoverageIsClosedTo:
    """A role the tenant's matrix keeps out of Coverage does not get its
    instructions through the new section."""

    def _cell(self, old, tenant, role, level, section="coverage"):
        old.conn.execute(
            sa.text("INSERT INTO tenant_section_access VALUES (:t, :s, :r, :l)"),
            {"t": tenant, "s": section, "r": role, "l": level},
        )

    def _hide(self, old, tenant, section="coverage", hidden=True):
        old.conn.execute(
            sa.text("INSERT INTO tenant_section_settings VALUES (:t, :s, :h)"),
            {"t": tenant, "s": section, "h": hidden},
        )

    def _close(self, old):
        with Operations.context(MigrationContext.configure(old.conn)):
            old.migration.close_where_coverage_is_closed()

    def _matrix(self, old, tenant, section="bot-skills") -> tuple[dict, list]:
        where = "WHERE tenant_id = :t AND section = :s"
        at = {"t": tenant, "s": section}
        cells = old.conn.execute(
            sa.text(f"SELECT role_code, level FROM tenant_section_access {where}"), at
        )
        hidden = old.conn.execute(
            sa.text(f"SELECT hidden FROM tenant_section_settings {where}"), at
        )
        return {row.role_code: row.level for row in cells}, list(hidden.scalars())

    def test_the_codes_are_those_of_the_registry(self):
        assert {"coverage", "bot-skills"} <= set(SECTIONS_BY_CODE)
        assert "none" in LEVELS
        assert not SECTIONS_BY_CODE["bot-skills"].never_hidden

    def test_none_is_copied_and_the_other_levels_are_not(self, old):
        levels = {
            "employee": "none",
            "recruiter": "none",
            "manager": "manage",
            "hr": "view",
        }
        for role, level in levels.items():
            self._cell(old, old.tenant, role, level)
        self._cell(old, old.tenant, "manager", "none", section="company")
        self._close(old)
        closed = {"employee": "none", "recruiter": "none"}
        assert self._matrix(old, old.tenant) == (closed, [])
        assert self._matrix(old, old.tenant, "coverage") == (levels, [])

    @pytest.mark.parametrize("hidden", [True, False])
    def test_a_hidden_section_is_hidden(self, old, hidden):
        self._hide(old, old.tenant, hidden=hidden)
        self._close(old)
        assert self._matrix(old, old.tenant) == ({}, [True] if hidden else [])

    def test_another_tenant_keeps_its_own(self, old):
        closed, opened = old.new_tenant(), old.new_tenant()
        self._cell(old, closed, "employee", "none")
        self._hide(old, closed)
        self._cell(old, opened, "employee", "manage")
        self._close(old)
        assert self._matrix(old, closed) == ({"employee": "none"}, [True])
        assert self._matrix(old, opened) == ({}, [])
        assert self._matrix(old, old.tenant) == ({}, [])

    def test_a_second_run_changes_nothing(self, old):
        self._cell(old, old.tenant, "employee", "none")
        self._cell(old, old.tenant, "hr", "none")
        self._hide(old, old.tenant)
        # What the section has already is not written over.
        self._cell(old, old.tenant, "hr", "view", section="bot-skills")
        self._hide(old, old.tenant, "bot-skills", hidden=False)
        for _ in range(2):
            self._close(old)
            assert self._matrix(old, old.tenant) == (
                {"employee": "none", "hr": "view"},
                [False],
            )

    def test_downgrade_takes_the_rows_away_and_upgrade_brings_them(self, old):
        self._cell(old, old.tenant, "employee", "none")
        self._hide(old, old.tenant)
        self._close(old)
        with Operations.context(MigrationContext.configure(old.conn)):
            old.migration.downgrade()
            assert self._matrix(old, old.tenant) == ({}, [])
            coverage = self._matrix(old, old.tenant, "coverage")
            assert coverage == ({"employee": "none"}, [True])
            old.migration.upgrade()
        assert self._matrix(old, old.tenant) == ({"employee": "none"}, [True])


@pytest.mark.migrations
class TestConstraints:
    """What the tables refuse - ``test_schema_drift`` compares no CHECKs."""

    @pytest.mark.parametrize(
        "change",
        [
            "UPDATE bot_skills SET source = 'edit'",
            "UPDATE bot_skills SET visibility = 'public'",
            "UPDATE bot_skill_versions SET version = 0",
            "UPDATE bot_skill_versions SET source = 'model'",
            "UPDATE bot_skill_access_rules SET role_code = 'admin'",
            "UPDATE bot_skill_access_rules SET role_code = NULL",
        ],
    )
    def test_a_value_outside_the_set_is_refused(self, old, change):
        step = old.instruction(_file("pull"))
        old.copy()
        rule = {"tenant_id": old.tenant, "skill_id": old.skill(step)["id"]}
        old.add("bot_skill_access_rules", role_code="hr", **rule)
        with pytest.raises(sa.exc.IntegrityError, match="violates check constraint"):
            old.conn.execute(sa.text(change))

    @pytest.mark.parametrize("role", SKILL_RULE_ROLE_CODES)
    def test_every_role_of_the_model_is_one_the_table_takes(self, old, role):
        """The model's list grows with Coverage's, the CHECK does not: a role
        added there needs a migration here, or copying the access of a
        process fails a paid generation."""
        step = old.instruction(_file("pull"))
        old.copy()
        old.add(
            "bot_skill_access_rules",
            tenant_id=old.tenant,
            skill_id=old.skill(step)["id"],
            role_code=role,
        )


@pytest.mark.migrations
class TestKeyScope:
    def _key(self, old, **values) -> uuid.UUID:
        return old.add(
            "api_keys",
            tenant_id=old.tenant,
            name="k",
            key_hash=uuid.uuid4().hex,
            prefix="hrp_",
            created_by=old.user,
            **values,
        )

    def test_an_old_key_is_full_and_downgrade_deletes_the_library_ones(self, old):
        mig = _migration(SCOPE)
        full, library = self._key(old), self._key(old, scope="skills:read")
        keys = sa.text("SELECT id FROM api_keys WHERE tenant_id = :t")
        with Operations.context(MigrationContext.configure(old.conn)):
            mig.downgrade()
            left = old.conn.execute(keys, {"t": old.tenant}).scalars().all()
            assert (left, library in left) == ([full], False)
            mig.upgrade()
        scope = sa.text("SELECT scope FROM api_keys WHERE id = :i")
        assert old.conn.execute(scope, {"i": full}).scalar_one() == "full"

    def test_an_unknown_scope_is_refused(self, old):
        with pytest.raises(sa.exc.IntegrityError, match="ck_api_keys_scope"):
            self._key(old, scope="skills:write")


async def _access_of(db, step_id) -> tuple:
    skill = (
        await db.execute(select(BotSkill).where(BotSkill.step_id == step_id))
    ).scalar_one()
    rules = await db.scalars(
        select(BotSkillAccessRule).where(BotSkillAccessRule.skill_id == skill.id)
    )
    return (
        skill.owner_id,
        skill.visibility,
        {(r.tenant_id, r.role_code, r.position_id, r.employee_id) for r in rules},
    )


@pytest.mark.parametrize("visibility", ["company", "restricted"])
async def test_a_copied_and_a_generated_skill_of_a_process_open_to_the_same_people(
    db, tenant, user, seeded, visibility
):
    """The rule is written twice - in the migration and in ``_copy_access`` -
    so the two answers are held to each other."""
    c = await _container(db, tenant, user)
    c.visibility = visibility
    position = Position(tenant_id=tenant.id, title="Lead", source="manual")
    db.add(position)
    employee = await _employee(db, tenant)
    for target in (
        {"role_code": "manager"},
        {"position_id": position.id},
        {"employee_id": employee.id},
    ):
        db.add(
            WorkContainerAccessRule(tenant_id=tenant.id, container_id=c.id, **target)
        )
    await db.commit()
    copied = await _step(db, tenant, c, ["P1"], title="Copied")
    generated = await _step(db, tenant, c, ["P1"], title="Generated")
    await _ready_skill(db, tenant, copied, "copied", _file("copied"))

    def copy(conn: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            _migration(SKILLS).copy_instructions()

    await (await db.connection()).run_sync(copy)
    await service.record_generated(
        db,
        tenant_id=tenant.id,
        step_id=generated["id"],
        name="generated",
        body=_file("generated"),
        user_id=user.id,
    )
    await db.commit()
    access = await _access_of(db, copied["id"])
    assert access == await _access_of(db, generated["id"])
    assert access[:2] == (user.id, visibility)
    assert len(access[2]) == 3


@pytest.mark.parametrize("length", [63, 64])
async def test_the_folder_of_a_kit_is_the_name_in_the_file(
    db, tenant, user, seeded, auth_client, length
):
    """Two steps of one long name: the numbered copy is a folder and a
    ``name:`` a bot takes, one and the same."""
    c = await _container(db, tenant, user)
    name = "a" * length
    for title in ("One", "Two"):
        step = await _step(db, tenant, c, ["P1"], title=title)
        await _ready_skill(db, tenant, step, name, _file(name))

    def copy(conn: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            _migration(SKILLS).copy_instructions()

    await (await db.connection()).run_sync(copy)
    await db.commit()
    kit = await auth_client.get(f"/api/work/containers/{c.id}/agent-bundle")
    archive = zipfile.ZipFile(io.BytesIO(kit.content))
    names = {
        path.split("/")[1]: yaml.safe_load(
            archive.read(path).decode().split("---\n")[1]
        )["name"]
        for path in archive.namelist()
        if path.endswith("/SKILL.md")
    }
    assert names == {name: name, "a" * 62 + "-2": "a" * 62 + "-2"}


async def test_a_generation_after_the_copy_does_not_repeat_the_copied_text(
    db, tenant, user, seeded
):
    """The quotes around a name like ``2024`` are put in by the migration and
    by ``with_name``: one text, or the history would hold it twice."""
    c = await _container(db, tenant, user)
    step = await _step(db, tenant, c, ["P1"], title="2024")
    await _ready_skill(db, tenant, step, "2024", _file("2024"))

    def copy(conn: sa.Connection) -> None:
        with Operations.context(MigrationContext.configure(conn)):
            _migration(SKILLS).copy_instructions()

    await (await db.connection()).run_sync(copy)
    skill = await service.record_generated(
        db,
        tenant_id=tenant.id,
        step_id=step["id"],
        name="2024",
        body=_file("2024", "Again."),
        user_id=user.id,
        previous_body=_file("2024"),
    )
    assert (skill.name, skill.current_version) == ("2024", 2)


@pytest.mark.parametrize(
    "name", ["pull", "pull-2", "2024", "2024-10-01", "2024-13-45", "on", "null", "a: b"]
)
def test_the_migration_and_the_service_write_one_name_line(name):
    body = _file("old")
    assert _migration(SKILLS)._with_name(body, name) == service.with_name(body, name)
