"""HRP-1291 (design part 6): a bot of the step's own AI role, put on one
step. The role, the instruction and the hours stay the role's; the step only
names which of the company's bots of that role does it."""

from __future__ import annotations

import os
import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from app.config import settings
from app.core.errors import AppError
from app.core.i18n import translate
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgent
from app.modules.ai_workforce.schemas import AgentCreate, PrimitiveOverride
from app.modules.public_check.schemas import ResultStep
from app.modules.work import bundle, coverage, service
from app.modules.work.models import WorkStep
from app.modules.work.schemas import CoverageAgent, CoverageRead, DecomposedStep
from sqlalchemy import delete, select

from tests.unit.test_coverage_matching import (
    _agent,
    _container,
    _pack_id,
    _row,
    _step,
)
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_coverage_overrides import _patch
from tests.unit.test_coverage_tenant_isolation import _other_tenant
from tests.unit.test_schema_drift import _alembic_config
from tests.unit.test_schema_drift import migrated_engine as _migrated

no_mapping_enqueue = _quiet
seeded = _seeded
migrated_engine = _migrated


async def _two_bots(db, tenant, user):
    """Two bots of the drafting role; Alpha is the role's by name."""
    alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
    beta = await _agent(db, tenant, user, "drafting", name="Beta")
    return alpha, beta


def _bot(agent) -> tuple[uuid.UUID | None, bool]:
    """The bot of a row and whether it was put on the step, as the wire
    reads them."""
    read = CoverageAgent.model_validate(agent)
    return read.agent_id, read.agent_manual


async def _manual_agent_id(db, step) -> uuid.UUID | None:
    return await db.scalar(
        select(WorkStep.manual_agent_id).where(WorkStep.id == step["id"])
    )


class TestTheStepBot:
    async def test_a_bot_of_the_role_on_the_step_wins_over_the_roles(
        self, db, tenant, user, seeded
    ):
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (
            alpha["id"],
            False,
        )

        patched = await _patch(db, tenant, step, manual_agent_id=beta["id"])
        assert patched["manual_agent_id"] == beta["id"]
        row, result = await _row(db, tenant, c, step["id"])
        assert row["agent"] == {
            "pack_id": await _pack_id(db, "drafting"),
            "pack_code": "drafting",
            "pack_manual": False,
            "agent_id": beta["id"],
            "agent_name": "Beta",
            "agent_manual": True,
            "reporting": False,
        }
        # The step is still the role's: same lane, same hours bucket.
        assert row["mode"] == "draft_then_review"
        assert row["verdict"] == "agent"

    async def test_a_deactivated_step_bot_hands_the_step_back_to_the_roles(
        self, db, tenant, user, seeded
    ):
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        await agents_service.delete_agent(db, tenant.id, beta["id"], user_id=user.id)
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (
            alpha["id"],
            False,
        )
        # Kept: switched back on, the bot is the step's again.
        assert await _manual_agent_id(db, step) == beta["id"]

    async def test_the_step_bot_counts_only_where_an_ai_does_the_work(
        self, db, tenant, user, seeded
    ):
        """Like the named role: on a step kept with people it would close
        nothing the hours leave open."""
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        await _patch(db, tenant, step, manual_mode="blocked_judgment")
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (
            alpha["id"],
            False,
        )

    async def test_a_step_bot_closes_the_wait_for_a_bot(self, db, tenant, user, seeded):
        """A bot of the role whose own capabilities leave the step out is no
        bot of the step by the match - put on it by hand, it is."""
        bot = await agents_service.create_agent(
            db,
            tenant.id,
            AgentCreate(
                name="Narrow",
                category="code",
                pack_id=await _pack_id(db, "drafting"),
                primitives=[PrimitiveOverride(code="P5", mode="remove")],
            ),
            user_id=user.id,
        )
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        row, result = await _row(db, tenant, c, step["id"])
        assert (row["agent"]["pack_code"], row["agent"]["agent_id"]) == (
            "drafting",
            None,
        )
        assert coverage.summary_of(result)["open"]["bots"] == 1

        await _patch(db, tenant, step, manual_agent_id=bot["id"])
        row, result = await _row(db, tenant, c, step["id"])
        assert row["agent"]["agent_id"] == bot["id"]
        assert coverage.summary_of(result)["open"]["bots"] == 0

    async def test_step_agent_reads_the_row_compute_does(
        self, db, tenant, user, seeded
    ):
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        out_of_scope = await _step(db, tenant, c, ["B1"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        row, _ = await _row(db, tenant, c, step["id"])
        stored = await db.get(WorkStep, step["id"])
        assert await coverage.step_agent(db, tenant.id, stored) == row["agent"]
        default = await coverage.step_agent(db, tenant.id, stored, manual_agent=False)
        assert _bot(default) == (alpha["id"], False)
        assert (
            await coverage.step_agent(
                db, tenant.id, await db.get(WorkStep, out_of_scope["id"])
            )
            is None
        )


class TestThePatch:
    @pytest.mark.parametrize(
        ("which", "codes"),
        [
            ("other_role", ["P5"]),
            ("stranger", ["P5"]),
            ("no_role", ["P5"]),
            ("inactive", ["P5"]),
            ("missing", ["P5"]),
            # A step no AI role takes: P13 has none over it, B1 is out of scope.
            ("of_the_role", ["P13"]),
            ("of_the_role", ["B1"]),
        ],
    )
    async def test_only_an_active_bot_of_the_steps_role_goes_on_it(
        self, db, tenant, user, seeded, which, codes
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, codes)
        if which == "of_the_role":
            bot = await _agent(db, tenant, user, "drafting", name="Drafter")
        elif which == "missing":
            bot = {"id": uuid.uuid4()}
        elif which == "other_role":
            bot = await _agent(db, tenant, user, "extraction", name="Extractor")
        elif which == "stranger":
            other = await _other_tenant(db)
            bot = await agents_service.create_agent(
                db,
                other.id,
                AgentCreate(
                    name="Theirs",
                    category="code",
                    pack_id=await _pack_id(db, "drafting"),
                ),
                user_id=user.id,
            )
        elif which == "no_role":
            bot = await agents_service.create_agent(
                db,
                tenant.id,
                AgentCreate(name="Roleless", category="code"),
                user_id=user.id,
            )
        else:
            bot = await _agent(db, tenant, user, "drafting", name="Retired")
            await agents_service.delete_agent(db, tenant.id, bot["id"], user_id=user.id)
        with pytest.raises(AppError) as exc:
            await _patch(db, tenant, step, manual_agent_id=bot["id"])
        assert (exc.value.code, exc.value.status_code) == (
            "work_step_agent_invalid",
            422,
        )
        assert await _manual_agent_id(db, step) is None

    async def test_naming_another_role_by_hand_drops_the_step_bot(
        self, db, tenant, user, seeded
    ):
        _alpha, beta = await _two_bots(db, tenant, user)
        extractor = await _agent(db, tenant, user, "extraction", name="Extractor")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        patched = await _patch(
            db, tenant, step, manual_pack_id=await _pack_id(db, "extraction")
        )
        assert patched["manual_agent_id"] is None

        # A reset to the computed role is a change of role too.
        await _patch(db, tenant, step, manual_agent_id=extractor["id"])
        patched = await _patch(db, tenant, step, manual_pack_id=None)
        assert patched["manual_agent_id"] is None

    async def test_naming_the_role_the_step_has_keeps_the_step_bot(
        self, db, tenant, user, seeded
    ):
        """Design part 6: the bot goes with a change of role, not with any
        word on the role - naming the one the step has, or a reset that
        lands on it, keeps the bot."""
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        patched = await _patch(
            db, tenant, step, manual_pack_id=await _pack_id(db, "drafting")
        )
        assert patched["manual_agent_id"] == beta["id"]
        patched = await _patch(db, tenant, step, manual_pack_id=None)
        assert patched["manual_agent_id"] == beta["id"]
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (beta["id"], True)

    async def test_a_bot_in_the_same_patch_is_checked_against_the_new_role(
        self, db, tenant, user, seeded
    ):
        _alpha, beta = await _two_bots(db, tenant, user)
        extractor = await _agent(db, tenant, user, "extraction", name="Extractor")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        extraction = await _pack_id(db, "extraction")
        with pytest.raises(AppError) as exc:
            await _patch(
                db, tenant, step, manual_pack_id=extraction, manual_agent_id=beta["id"]
            )
        assert exc.value.code == "work_step_agent_invalid"
        patched = await _patch(
            db, tenant, step, manual_pack_id=extraction, manual_agent_id=extractor["id"]
        )
        assert (patched["manual_pack_id"], patched["manual_agent_id"]) == (
            extraction,
            extractor["id"],
        )
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (
            extractor["id"],
            True,
        )

    async def test_a_new_role_from_the_codes_keeps_the_field_and_drops_the_bot(
        self, db, tenant, user, seeded
    ):
        """The step was reclassified and another role took it: nobody named
        that role, so the field stays - and the bot is not of the role."""
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        await service.set_step_primitives(db, tenant.id, step["id"], ["P9"])
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["agent"]["pack_code"] == "artifact_builder"
        assert _bot(row["agent"]) == (
            None,
            False,
        )
        assert await _manual_agent_id(db, step) == beta["id"]

    async def test_naming_back_the_role_the_bot_belongs_to_keeps_it(
        self, db, tenant, user, seeded
    ):
        """Reclassified away from the bot's role, then the company names that
        role by hand: the bot is of the role again, nothing to drop."""
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        await service.set_step_primitives(db, tenant.id, step["id"], ["P9"])
        patched = await _patch(
            db, tenant, step, manual_pack_id=await _pack_id(db, "drafting")
        )
        assert patched["manual_agent_id"] == beta["id"]
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["agent"]["pack_code"] == "drafting"
        assert _bot(row["agent"]) == (beta["id"], True)

    async def test_the_step_bot_is_not_content(self, db, tenant, user, seeded):
        """Like the role named by hand, it does not reopen an accepted
        breakdown."""
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await service.accept_container(
            db, tenant.id, c.id, user_id=user.id, can_manage=True
        )
        patched = await _patch(db, tenant, step, manual_agent_id=beta["id"])
        assert (patched["state"], patched["manual_agent_id"]) == (
            "accepted",
            beta["id"],
        )

    async def test_a_deleted_bot_leaves_the_step(self, db, tenant, user, seeded):
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        # A tenant purge deletes the rows; the service only deactivates.
        await db.execute(delete(AIAgent).where(AIAgent.id == beta["id"]))
        await db.commit()
        assert await _manual_agent_id(db, step) is None


class TestTheBotList:
    async def test_coverage_lists_the_active_bots_with_a_role_by_name(
        self, db, tenant, user, seeded
    ):
        """The panel's menu: every reader of the process gets it with the
        coverage, as the registry is for managers of the section only."""
        await _agent(db, tenant, user, "extraction", name="Zed")
        await _agent(db, tenant, user, "drafting", name="Beta")
        await agents_service.create_agent(
            db,
            tenant.id,
            AgentCreate(name="Roleless", category="code"),
            user_id=user.id,
        )
        retired = await _agent(db, tenant, user, "drafting", name="Alpha")
        await agents_service.delete_agent(db, tenant.id, retired["id"], user_id=user.id)
        c = await _container(db, tenant, user)
        await _step(db, tenant, c, ["P5"])
        result = await coverage.compute(db, tenant.id, c.id)
        read = CoverageRead.model_validate(result)
        assert [(b.name, b.pack_id) for b in read.bots] == [
            ("Beta", await _pack_id(db, "drafting")),
            ("Zed", await _pack_id(db, "extraction")),
        ]


class TestTheReadme:
    @staticmethod
    def _lines(*bots):
        """Drafting steps with these bots (None - no bot); the last step's
        bot was put on it by hand."""
        from tests.unit.test_work_agent_bundle import _row as _bundle_row

        rows = [
            _bundle_row(position, "drafting", name=name)
            for position, name in enumerate(bots, start=1)
        ]
        for row in rows:
            row["agent"]["agent_id"] = (
                uuid.uuid4() if row["agent"]["agent_name"] else None
            )
        rows[-1]["agent"]["agent_manual"] = True
        text = bundle.build_readme("Close", bundle.agent_groups(rows), {}, {}, "en")
        return text.splitlines()

    def test_a_role_whose_every_step_has_its_own_bot_has_no_role_line(self):
        """The main case: the one Drafting step got Beta by hand. "Not named
        yet" above "Bot for this step: Beta" would contradict it."""
        lines = self._lines("Beta")
        assert not any(line.startswith("- Your bot") for line in lines)
        step = lines.index("  - 1. Step 1 (AI does it) - no bot instruction yet")
        assert lines[step + 1] == "    - Bot for this step: Beta"

    def test_a_step_bot_the_role_line_names_gets_no_line_of_its_own(self):
        lines = self._lines("Alpha", "Alpha")
        assert "- Your bot: Alpha" in lines
        assert not any("Bot for this step" in line for line in lines)

    def test_a_step_bot_of_its_own_is_named_under_the_step_only(self):
        lines = self._lines(None, "Beta")
        # The role's line does not claim the bot of one step.
        assert "- Your bot: not named yet" in lines
        second = lines.index("  - 2. Step 2 (AI does it) - no bot instruction yet")
        assert lines[second + 1] == "    - Bot for this step: Beta"
        assert sum("Bot for this step" in line for line in lines) == 1

    def test_the_line_reads_in_every_catalog(self):
        for locale in ("en", "de", "ru"):
            line = translate("work_bundle.step_bot", locale, name="Beta")
            assert line != "work_bundle.step_bot" and "Beta" in line, locale
        assert translate("work_bundle.step_bot", "de", name="B") != translate(
            "work_bundle.step_bot", "en", name="B"
        )


class TestNoCopy:
    def test_no_draft_or_public_check_step_carries_a_bot(self):
        """``apply_session`` copies every ``STEP_FIELDS`` key a draft step
        has, and a public check moves into a workspace by its own step
        schema - neither has a field to bring a bot in with."""
        assert "manual_agent_id" not in DecomposedStep.model_fields
        assert "manual_agent_id" not in ResultStep.model_fields


@pytest.mark.migrations
def test_the_migration_goes_down_and_up(migrated_engine):
    url = migrated_engine.url.render_as_string(hide_password=False)
    async_url = url.replace("+psycopg2", "+asyncpg")
    cfg = _alembic_config(url)

    def columns() -> set[str]:
        return {
            c["name"] for c in sa.inspect(migrated_engine).get_columns("work_steps")
        }

    previous_url, previous_env = settings.database_url, os.environ.get("DATABASE_URL")
    settings.database_url = async_url
    os.environ["DATABASE_URL"] = async_url
    try:
        assert "manual_agent_id" in columns()
        command.downgrade(cfg, "hrp1281area")
        assert "manual_agent_id" not in columns()
        command.upgrade(cfg, "heads")
        assert "manual_agent_id" in columns()
    finally:
        settings.database_url = previous_url
        if previous_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_env
