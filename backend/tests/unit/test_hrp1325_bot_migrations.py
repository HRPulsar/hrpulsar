"""HRP-1325: the data migrations that keep bots on their steps once a step's
AI role is read off the step alone (``coverage.step_role``). Each runs on a
database built by ``alembic upgrade heads``, over rows written the way the
previous release left them, inside a transaction that is rolled back - and
its statement runs once more over rows the application wrote, which the
application then reads and edits: what a migration leaves has to be a state
the step's PATCH could have stored."""

from __future__ import annotations

import importlib.util
import io
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.modules.ai_workforce import service as agents_service
from app.modules.work import bundle, service
from app.modules.work.models import WorkStepRun
from app.modules.work.schemas import StepUpdate

from tests.unit.test_coverage_matching import _agent, _container, _row, _step
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_schema_drift import migrated_engine as _migrated_engine
from tests.unit.test_work_agent_bundle import _ready_skill

migrated_engine = _migrated_engine
no_mapping_enqueue = _quiet
seeded = _seeded

VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"


def _migration(name: str):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Rows:
    """Rows of one tenant, written with plain SQL as a migration sees them."""

    def __init__(self, conn: sa.Connection) -> None:
        self.conn = conn
        self.tenant = self._tenant()
        self.container = conn.execute(
            sa.text(
                "INSERT INTO work_containers (tenant_id, type, title, "
                "catalog_version) VALUES (:t, 'process', 'Requests', 'v1.2') "
                "RETURNING id"
            ),
            {"t": self.tenant},
        ).scalar_one()
        self._position = 0

    def _tenant(self) -> uuid.UUID:
        slug = f"hrp1325-{uuid.uuid4().hex[:10]}"
        return self.conn.execute(
            sa.text("INSERT INTO tenants (name, slug) VALUES (:s, :s) RETURNING id"),
            {"s": slug},
        ).scalar_one()

    def pack(self, code: str) -> uuid.UUID:
        return self.conn.execute(
            sa.text(
                "SELECT id FROM ai_agent_packs WHERE code = :c AND tenant_id IS NULL"
            ),
            {"c": code},
        ).scalar_one()

    def own_pack(
        self, code: str, *, active: bool = True, tenant: uuid.UUID | None = None
    ) -> uuid.UUID:
        """A role a tenant made itself - this one's, or ``tenant``'s."""
        return self.conn.execute(
            sa.text(
                "INSERT INTO ai_agent_packs (tenant_id, code, title_en, i18n_key, "
                "is_active) VALUES (:t, :c, :c, :c, :a) RETURNING id"
            ),
            {"t": tenant or self.tenant, "c": code, "a": active},
        ).scalar_one()

    def bot(
        self,
        name: str,
        pack: str | uuid.UUID | None,
        *,
        active: bool = True,
        add: tuple[str, ...] = (),
        remove: tuple[str, ...] = (),
        tenant: uuid.UUID | None = None,
    ) -> uuid.UUID:
        bot = self.conn.execute(
            sa.text(
                "INSERT INTO ai_agents (tenant_id, name, category, cost_currency, "
                "pack_id, is_active) VALUES (:t, :n, 'other', 'USD', :p, :a) "
                "RETURNING id"
            ),
            {
                "t": tenant or self.tenant,
                "n": name,
                "p": self.pack(pack) if isinstance(pack, str) else pack,
                "a": active,
            },
        ).scalar_one()
        for mode, codes in (("add", add), ("remove", remove)):
            for code in codes:
                self.conn.execute(
                    sa.text(
                        "INSERT INTO ai_agent_primitives (agent_id, primitive_id, "
                        "mode) SELECT :a, id, :m FROM primitives WHERE code = :c"
                    ),
                    {"a": bot, "m": mode, "c": code},
                )
        return bot

    def step(
        self,
        codes: tuple[str, ...],
        *,
        bot: uuid.UUID | None = None,
        role: str | None = None,
    ) -> uuid.UUID:
        self._position += 1
        step = self.conn.execute(
            sa.text(
                "INSERT INTO work_steps (tenant_id, container_id, position, title, "
                "manual_agent_id, manual_pack_id) VALUES (:t, :c, :p, :title, "
                ":bot, :role) RETURNING id"
            ),
            {
                "t": self.tenant,
                "c": self.container,
                "p": self._position,
                "title": f"Step {self._position}",
                "bot": bot,
                "role": self.pack(role) if role else None,
            },
        ).scalar_one()
        for code in codes:
            self.conn.execute(
                sa.text(
                    "INSERT INTO work_step_primitives (tenant_id, step_id, "
                    "primitive_id, source) SELECT :t, :s, id, 'tenant_edited' "
                    "FROM primitives WHERE code = :c"
                ),
                {"t": self.tenant, "s": step, "c": code},
            )
        return step

    def run(
        self,
        step: uuid.UUID,
        bot: uuid.UUID | None,
        *,
        days_ago: int,
        sent_mins_ago: int = 0,
        run_id: str | None = None,
    ) -> None:
        """A run of the step the bot reported, finished ``days_ago`` and
        sent ``sent_mins_ago``. ``now()`` is the transaction's: runs given
        the same numbers tie, down to ``run_id`` if one is given."""
        self.conn.execute(
            sa.text(
                "INSERT INTO work_step_runs (id, tenant_id, container_id, step_id, "
                "agent_id, status, count, finished_at, created_at) VALUES "
                "(COALESCE(CAST(:id AS uuid), gen_random_uuid()), :t, :c, :s, :a, "
                "'done', 1, now() - make_interval(days => :d), "
                "now() - make_interval(mins => :m))"
            ),
            {
                "id": run_id,
                "t": self.tenant,
                "c": self.container,
                "s": step,
                "a": bot,
                "d": days_ago,
                "m": sent_mins_ago,
            },
        )

    def skill(self, step: uuid.UUID, pack: str | None) -> None:
        """A ready bot instruction of the step, written for ``pack``."""
        self.conn.execute(
            sa.text(
                "INSERT INTO work_step_skills (tenant_id, step_id, pack_id, content, "
                "skill_name, status, catalog_version) VALUES (:t, :s, :p, 'x', "
                "'skill', 'ready', 'v1.2')"
            ),
            {"t": self.tenant, "s": step, "p": self.pack(pack) if pack else None},
        )

    def written_for(self, step: uuid.UUID) -> uuid.UUID | None:
        """The role the step's instruction is filed under."""
        return self.conn.execute(
            sa.text("SELECT pack_id FROM work_step_skills WHERE step_id = :s"),
            {"s": step},
        ).scalar_one()

    def stored(self, step: uuid.UUID) -> tuple[uuid.UUID | None, uuid.UUID | None]:
        """The step's ``(manual_agent_id, manual_pack_id)``."""
        row = self.conn.execute(
            sa.text(
                "SELECT manual_agent_id, manual_pack_id FROM work_steps WHERE id = :s"
            ),
            {"s": step},
        ).one()
        return row[0], row[1]


@pytest.mark.migrations
def test_a_bot_of_another_role_keeps_its_step_by_a_named_role(migrated_engine):
    """``hrp1325role``: until HRP-1325 the first bot by name gave a step its
    role, and HRP-1291 put a bot of that role on the step with no role
    named. Read off the step alone, the role is another one - the migration
    names the bot's, which is what the screen's PATCH stores."""
    mig = _migration("hrp1325role_step_bot_role")
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            rows = _Rows(conn)
            investigation = rows.pack("investigation")
            ada = rows.bot("Ada", "investigation")
            # P1 gives Extraction; Investigation holds P1 too, and Ada is of it.
            moved = rows.step(("P1",), bot=ada)
            # No pack holds P1+P4+P5: the step had the role of a bot taught P5.
            sherlock = rows.bot("Sherlock", "investigation", add=("P5",))
            taught = rows.step(("P1", "P4", "P5"), bot=sherlock)
            # Its own role already: the bot stands, nothing to name.
            parser = rows.bot("Parser", "extraction")
            own = rows.step(("P1",), bot=parser)
            # The company named a role: its word stays.
            named = rows.step(("P1",), bot=ada, role="drafting")
            # Left behind by a reclassification: no Drafting bot covers P9.
            writer = rows.bot("Writer", "drafting")
            stale = rows.step(("P9",), bot=writer)
            # A bot switched off, a bot with no role, a step with no code.
            retired = rows.bot("Retired", "investigation", active=False)
            off = rows.step(("P1",), bot=retired)
            roleless = rows.bot("Roleless", None, add=("P1",))
            no_role = rows.step(("P1",), bot=roleless)
            bare = rows.step((), bot=ada)
            # Only a bot of the role that lost the code "covers" nothing.
            narrow = rows.bot("Narrow", "scripted_dialogue", remove=("P1",))
            lost = rows.step(("P1",), bot=narrow)
            # A role switched off, a role another tenant made: their bots
            # cover the step and stand on no step all the same.
            dormant = rows.bot(
                "Dormant", rows.own_pack("night_shift", active=False), add=("P1",)
            )
            asleep = rows.step(("P1",), bot=dormant)
            borrower = rows.bot(
                "Borrower",
                rows.own_pack("borrowed", tenant=rows._tenant()),
                add=("P1",),
            )
            borrowed = rows.step(("P1",), bot=borrower)
            # The instruction of a step given a role follows the role,
            # whatever role it was filed under: with no role named, the
            # previous release read every one of them as ready.
            rows.skill(moved, "extraction")
            filed_right = rows.step(("P1",), bot=ada)
            rows.skill(filed_right, "investigation")
            filed_third = rows.step(("P1",), bot=ada)
            rows.skill(filed_third, "drafting")
            filed_none = rows.step(("P1",), bot=ada)
            rows.skill(filed_none, None)
            # A step not given a role keeps its file as it was.
            rows.skill(own, "extraction")
            rows.skill(named, "extraction")
            rows.skill(asleep, "extraction")

            with Operations.context(MigrationContext.configure(conn)):
                mig.upgrade()
                assert rows.stored(moved) == (ada, investigation)
                assert rows.stored(taught) == (sherlock, investigation)
                assert rows.stored(own) == (parser, None)
                assert rows.stored(named) == (ada, rows.pack("drafting"))
                assert rows.stored(stale) == (writer, None)
                assert rows.stored(off) == (retired, None)
                assert rows.stored(no_role) == (roleless, None)
                assert rows.stored(bare) == (ada, None)
                assert rows.stored(lost) == (narrow, None)
                assert rows.stored(asleep) == (dormant, None)
                assert rows.stored(borrowed) == (borrower, None)
                for step in (moved, filed_right, filed_third, filed_none):
                    assert rows.stored(step) == (ada, investigation)
                    assert rows.written_for(step) == investigation
                for step in (own, named, asleep):
                    assert rows.written_for(step) == rows.pack("extraction")
                # Once is enough: a second run writes nothing new.
                mig.upgrade()
                assert rows.stored(moved) == (ada, investigation)
                assert rows.stored(own) == (parser, None)
                for step in (moved, filed_third, filed_none):
                    assert rows.written_for(step) == investigation
                for step in (own, named, asleep):
                    assert rows.written_for(step) == rows.pack("extraction")
                # Not recorded, so nothing to take back.
                mig.downgrade()
                assert rows.stored(moved) == (ada, investigation)
        finally:
            tx.rollback()


@pytest.mark.migrations
def test_a_bot_that_reported_runs_of_a_step_keeps_it(migrated_engine):
    """``hrp1325runs``: a step that names no bot gets the bot of its last
    run - of the runs whose bot the step's PATCH would take - with the bot's
    role named where the codes give another. Nothing else is written."""
    mig = _migration("hrp1325runs_step_bot_runs")
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            rows = _Rows(conn)
            investigation = rows.pack("investigation")
            parser = rows.bot("Parser", "extraction")
            quill = rows.bot("Quill", "extraction")
            ada = rows.bot("Ada", "investigation")
            # The codes' own role: the bot alone.
            own = rows.step(("P1",))
            rows.run(own, parser, days_ago=3)
            # Two reporters: the last run's, not the first by name.
            latest = rows.step(("P1",))
            rows.run(latest, quill, days_ago=1)
            rows.run(latest, parser, days_ago=2)
            # Another role than the codes give: named with the bot.
            other = rows.step(("P1",))
            rows.run(other, ada, days_ago=1)
            # No pack holds P1+P4+P5: the bot's role is named.
            sherlock = rows.bot("Sherlock", "investigation", add=("P5",))
            uncovered = rows.step(("P1", "P4", "P5"))
            rows.run(uncovered, sherlock, days_ago=1)
            # The company named the role: a bot of it stands, another does not.
            named_same = rows.step(("P1",), role="investigation")
            rows.run(named_same, ada, days_ago=1)
            named_other = rows.step(("P1",), role="drafting")
            rows.run(named_other, ada, days_ago=1)
            # A bot named already stays, whoever reported.
            kept = rows.step(("P1",), bot=parser)
            rows.run(kept, ada, days_ago=1)
            # No runs, no change.
            silent = rows.step(("P1",))
            # The last reporter switched off: the last one that can stand.
            retired = rows.bot("Retired", "extraction", active=False)
            fallback = rows.step(("P1",))
            rows.run(fallback, retired, days_ago=1)
            rows.run(fallback, ada, days_ago=5)
            # Bots that cannot stand on a step, a step with no code, a run
            # whose bot was deleted.
            stranger = rows.bot("Stranger", "extraction", tenant=rows._tenant())
            foreign = rows.step(("P1",))
            rows.run(foreign, stranger, days_ago=1)
            roleless = rows.bot("Roleless", None, add=("P1",))
            no_role = rows.step(("P1",))
            rows.run(no_role, roleless, days_ago=1)
            bare = rows.step(())
            rows.run(bare, parser, days_ago=1)
            orphan = rows.step(("P1",))
            rows.run(orphan, None, days_ago=1)
            # Runs that finished at the same moment: the one sent last, then
            # the larger id - and not the first bot by name either time. The
            # ids go against the send times, so only the send time decides.
            tied = rows.step(("P1",))
            rows.run(tied, parser, days_ago=1, sent_mins_ago=10, run_id=f"{'0' * 31}4")
            rows.run(tied, quill, days_ago=1, sent_mins_ago=1, run_id=f"{'0' * 31}3")
            tied_twice = rows.step(("P1",))
            rows.run(tied_twice, quill, days_ago=1, run_id=f"{'0' * 31}2")
            rows.run(tied_twice, parser, days_ago=1, run_id=f"{'0' * 31}1")
            # A role switched off, a role another tenant made.
            dormant = rows.bot(
                "Dormant", rows.own_pack("night_shift", active=False), add=("P1",)
            )
            asleep = rows.step(("P1",))
            rows.run(asleep, dormant, days_ago=1)
            borrower = rows.bot(
                "Borrower",
                rows.own_pack("borrowed", tenant=rows._tenant()),
                add=("P1",),
            )
            borrowed = rows.step(("P1",))
            rows.run(borrowed, borrower, days_ago=1)
            # The instruction of a step given a role here follows the role,
            # whatever role it was filed under; one of a step whose role
            # stays as it was is not touched.
            rows.skill(other, "extraction")
            rows.skill(uncovered, "drafting")
            rows.skill(fallback, "investigation")
            rows.skill(own, "extraction")
            rows.skill(named_same, "extraction")
            # A file whose role was deleted is filed under none.
            filed_none = rows.step(("P1",))
            rows.run(filed_none, ada, days_ago=1)
            rows.skill(filed_none, None)

            with Operations.context(MigrationContext.configure(conn)):
                mig.upgrade()
                assert rows.stored(own) == (parser, None)
                assert rows.stored(latest) == (quill, None)
                assert rows.stored(other) == (ada, investigation)
                assert rows.stored(uncovered) == (sherlock, investigation)
                assert rows.stored(named_same) == (ada, investigation)
                assert rows.stored(named_other) == (None, rows.pack("drafting"))
                assert rows.stored(kept) == (parser, None)
                assert rows.stored(silent) == (None, None)
                assert rows.stored(fallback) == (ada, investigation)
                assert rows.stored(foreign) == (None, None)
                assert rows.stored(no_role) == (None, None)
                assert rows.stored(bare) == (None, None)
                assert rows.stored(orphan) == (None, None)
                assert rows.stored(tied) == (quill, None)
                assert rows.stored(tied_twice) == (quill, None)
                assert rows.stored(asleep) == (None, None)
                assert rows.stored(borrowed) == (None, None)
                assert rows.stored(filed_none) == (ada, investigation)
                for step in (other, uncovered, fallback, filed_none):
                    assert rows.written_for(step) == investigation
                assert rows.written_for(own) == rows.pack("extraction")
                # The company named the role: the file was read against it
                # before the upgrade too.
                assert rows.written_for(named_same) == rows.pack("extraction")
                # Once is enough: a step with a bot is not read again.
                rows.run(latest, parser, days_ago=0)
                mig.upgrade()
                assert rows.stored(latest) == (quill, None)
                for step in (other, uncovered, fallback, filed_none):
                    assert rows.written_for(step) == investigation
                assert rows.written_for(own) == rows.pack("extraction")
                assert rows.written_for(named_same) == rows.pack("extraction")
                # Not recorded, so nothing to take back.
                mig.downgrade()
                assert rows.stored(other) == (ada, investigation)
        finally:
            tx.rollback()


async def _left_by_the_previous_release(db, step, **columns) -> None:
    """Columns of the step as no PATCH of this release would store them."""
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    await db.execute(
        sa.text(f"UPDATE work_steps SET {assignments} WHERE id = :step"),
        {**columns, "step": step["id"]},
    )
    await db.commit()


async def _reported(db, tenant, c, step, bot) -> None:
    """A run of the step the bot sent yesterday."""
    db.add(
        WorkStepRun(
            tenant_id=tenant.id,
            container_id=c.id,
            step_id=step["id"],
            agent_id=bot["id"],
            status="done",
            count=1,
            finished_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    await db.commit()


async def _filed_steps(db, tenant, c, roles, before) -> list[dict]:
    """A step per role, each with a ready instruction filed under that role
    and with ``before`` done to it the way the previous release left it."""
    packs = {p["code"]: p["id"] for p in await agents_service.list_packs(db, tenant.id)}
    steps = []
    for role in roles:
        step = await _step(db, tenant, c, ["P1"], title=f"filed-under-{role}")
        await before(step)
        await _ready_skill(
            db, tenant, step, step["title"], f"# {role}\n", pack_id=packs[role]
        )
        steps.append(step)
    return steps


async def _ready_and_handed_out(db, tenant, c, steps) -> None:
    """Each step reads its instruction as ready, and the bot kit carries it."""
    for step in steps:
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["skill_status"] == "ready", step["title"]
    archive = zipfile.ZipFile(io.BytesIO(await bundle.build(db, tenant.id, c.id)))
    assert sorted(archive.namelist()) == sorted(
        ["README.md", *(f"skills/{s['title']}/SKILL.md" for s in steps)]
    )


async def _the_screen_goes_on(db, tenant, c, step, bot, peer) -> None:
    """The row shows ``bot`` on the step, and the PATCHes the panel sends
    next are taken: the same bot, the role's other bot, the bot off - with
    the role where it was."""
    row, _ = await _row(db, tenant, c, step["id"])
    assert row["agent"]["agent_id"] == bot["id"]
    role = row["agent"]["pack_id"]
    assert role == bot["pack_id"]
    for put in (bot, peer, bot, None):
        patched = await service.update_step(
            db,
            tenant.id,
            step["id"],
            StepUpdate(manual_agent_id=put["id"] if put else None),
        )
        assert patched["manual_agent_id"] == (put["id"] if put else None)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["agent"]["pack_id"] == role
        assert row["agent"]["agent_id"] == (put["id"] if put else None)


async def test_the_named_role_is_a_state_the_application_reads_and_edits(
    db, tenant, user, seeded
):
    """``hrp1325role`` end to end: a bot of a role the step's codes do not
    give first, stored with no role named, reads off the step - and after
    the statement stands on it like one the screen put there."""
    mig = _migration("hrp1325role_step_bot_role")
    ada = await _agent(db, tenant, user, "investigation", name="Ada")
    zed = await _agent(db, tenant, user, "investigation", name="Zed")
    c = await _container(db, tenant, user)
    step = await _step(db, tenant, c, ["P1"])
    await _left_by_the_previous_release(db, step, manual_agent_id=ada["id"])
    row, _ = await _row(db, tenant, c, step["id"])
    assert (row["agent"]["pack_code"], row["agent"]["agent_id"]) == ("extraction", None)

    await db.execute(sa.text(mig.UPGRADE))
    await db.commit()
    row, _ = await _row(db, tenant, c, step["id"])
    assert (row["agent"]["pack_code"], row["agent"]["pack_manual"]) == (
        "investigation",
        True,
    )
    await _the_screen_goes_on(db, tenant, c, step, ada, zed)


async def test_a_reporting_bot_kept_by_the_migration_is_read_and_edited(
    db, tenant, user, seeded
):
    """``hrp1325runs`` end to end: a step whose only bot was the one sending
    its runs reads without it after HRP-1325 and asks for an instruction;
    after the statement the bot stands, its runs make the instruction
    optional (HRP-1323), and the screen edits the step as one it put there."""
    mig = _migration("hrp1325runs_step_bot_runs")
    ada = await _agent(db, tenant, user, "investigation", name="Ada")
    zed = await _agent(db, tenant, user, "investigation", name="Zed")
    c = await _container(db, tenant, user)
    step = await _step(db, tenant, c, ["P1"])
    await _reported(db, tenant, c, step, ada)
    row, _ = await _row(db, tenant, c, step["id"])
    assert (row["agent"]["agent_id"], row["needs_instruction"]) == (None, True)

    await db.execute(sa.text(mig.UPGRADE))
    await db.commit()
    row, _ = await _row(db, tenant, c, step["id"])
    assert (row["agent"]["pack_code"], row["agent"]["pack_manual"]) == (
        "investigation",
        True,
    )
    assert row["needs_instruction"] is False
    await _the_screen_goes_on(db, tenant, c, step, ada, zed)


async def test_hrp1325role_keeps_a_ready_instruction_ready(db, tenant, user, seeded):
    """``hrp1325role``: a step the bot's role is named on keeps its ready
    instruction ready, and in the bot kit - filed under the role the codes
    gave, the bot's role or a third one, as the previous release read all
    three with no role named."""
    mig = _migration("hrp1325role_step_bot_role")
    ada = await _agent(db, tenant, user, "investigation", name="Ada")
    c = await _container(db, tenant, user)

    async def put_ada(step):
        await _left_by_the_previous_release(db, step, manual_agent_id=ada["id"])

    steps = await _filed_steps(
        db, tenant, c, ("extraction", "investigation", "drafting"), put_ada
    )
    await _ready_and_handed_out(db, tenant, c, steps)

    await db.execute(sa.text(mig.UPGRADE))
    await db.commit()
    for step in steps:
        row, _ = await _row(db, tenant, c, step["id"])
        assert (row["agent"]["agent_id"], row["agent"]["pack_manual"]) == (
            ada["id"],
            True,
        )
    await _ready_and_handed_out(db, tenant, c, steps)


async def test_hrp1325runs_keeps_a_ready_instruction_ready(db, tenant, user, seeded):
    """``hrp1325runs``: a step its reporting bot is put on, with the bot's
    role named, keeps its ready instruction ready and in the bot kit."""
    mig = _migration("hrp1325runs_step_bot_runs")
    ada = await _agent(db, tenant, user, "investigation", name="Ada")
    c = await _container(db, tenant, user)

    async def ada_reports(step):
        await _reported(db, tenant, c, step, ada)

    steps = await _filed_steps(db, tenant, c, ("extraction", "drafting"), ada_reports)
    await _ready_and_handed_out(db, tenant, c, steps)

    await db.execute(sa.text(mig.UPGRADE))
    await db.commit()
    for step in steps:
        row, _ = await _row(db, tenant, c, step["id"])
        assert (row["agent"]["agent_id"], row["agent"]["pack_manual"]) == (
            ada["id"],
            True,
        )
    await _ready_and_handed_out(db, tenant, c, steps)
