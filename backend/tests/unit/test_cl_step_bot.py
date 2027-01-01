"""HRP-1291 (design part 6): a bot of the step's own AI role, put on one
step. The role, the instruction and the hours stay the role's; the step only
names which of the company's bots of that role does it. HRP-1325: and no bot
stands on a step until the company puts one there."""

from __future__ import annotations

import os
import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from app.config import settings
from app.core.errors import AppError
from app.core.i18n import translate, validation_key_for_message
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgent
from app.modules.ai_workforce.schemas import AgentCreate, PrimitiveOverride
from app.modules.public_check.schemas import ResultStep
from app.modules.work import bundle, coverage, service
from app.modules.work.models import WorkStep
from app.modules.work.schemas import (
    ContainerUpdate,
    CoverageAgent,
    CoverageRead,
    DecomposedStep,
    StepCreate,
)
from sqlalchemy import delete, select, update

from tests.unit.test_coverage_matching import (
    _agent,
    _container,
    _employee,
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
from tests.unit.test_work_access import _person

no_mapping_enqueue = _quiet
seeded = _seeded
migrated_engine = _migrated


async def _two_bots(db, tenant, user):
    """Two bots of the drafting role; Alpha is the first by name."""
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
    async def test_the_step_has_the_bot_the_company_put_on_it_and_no_other(
        self, db, tenant, user, seeded
    ):
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        row, _ = await _row(db, tenant, c, step["id"])
        # HRP-1325: not the first by name - both are only offered.
        assert _bot(row["agent"]) == (None, False)
        assert row["fitting_bot_ids"] == [alpha["id"], beta["id"]]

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
            "agent_category": "other",
            "reporting": False,
        }
        # The step is still the role's: same lane, same hours bucket.
        assert row["mode"] == "draft_then_review"
        assert row["verdict"] == "agent"

    async def test_a_deactivated_step_bot_leaves_the_step_without_a_bot(
        self, db, tenant, user, seeded
    ):
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        await agents_service.delete_agent(db, tenant.id, beta["id"], user_id=user.id)
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (None, False)
        assert row["fitting_bot_ids"] == [alpha["id"]]
        # Kept: switched back on, the bot is the step's again.
        assert await _manual_agent_id(db, step) == beta["id"]

    async def test_the_step_bot_counts_only_where_an_ai_does_the_work(
        self, db, tenant, user, seeded
    ):
        """Like the named role: on a step kept with people it would close
        nothing the hours leave open."""
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        await _patch(db, tenant, step, manual_mode="blocked_judgment")
        row, _ = await _row(db, tenant, c, step["id"])
        assert _bot(row["agent"]) == (None, False)
        assert row["fitting_bot_ids"] == []

    async def test_a_step_bot_closes_the_wait_for_a_bot(self, db, tenant, user, seeded):
        """A bot of the role whose own capabilities leave the step out is
        still a bot of the role: it is offered (a PATCH takes it), and put
        on the step by hand, it stands."""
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
        assert row["fitting_bot_ids"] == [bot["id"]]
        assert coverage.summary_of(result)["open"]["bots"] == 1

        await _patch(db, tenant, step, manual_agent_id=bot["id"])
        row, result = await _row(db, tenant, c, step["id"])
        assert row["agent"]["agent_id"] == bot["id"]
        assert coverage.summary_of(result)["open"]["bots"] == 0

    async def test_the_bots_category_travels_with_the_row(
        self, db, tenant, user, seeded, auth_client
    ):
        """HRP-1324: the screen does not call code AI - it reads what the
        bot is off the row, as the registry has it; nothing without a bot."""
        c = await _container(db, tenant, user)
        coded = await _step(db, tenant, c, ["P5"])
        chatted = await _step(db, tenant, c, ["P5"])
        await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="script.py", category="code"
        )
        chat = await agents_service.create_agent(
            db,
            tenant.id,
            AgentCreate(
                name="Claude", category="chat", pack_id=await _pack_id(db, "drafting")
            ),
            user_id=user.id,
        )
        await _patch(db, tenant, coded, manual_agent_id=script["id"])
        await _patch(db, tenant, chatted, manual_agent_id=chat["id"])
        res = await auth_client.get(f"/api/work/containers/{c.id}/coverage")
        assert res.status_code == 200, res.text
        assert [s["agent"]["agent_category"] for s in res.json()["steps"]] == [
            "code",
            "chat",
            None,
        ]

    async def test_step_agent_reads_the_row_compute_does(
        self, db, tenant, user, seeded
    ):
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        out_of_scope = await _step(db, tenant, c, ["B1"])
        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        row, _ = await _row(db, tenant, c, step["id"])
        stored = await db.get(WorkStep, step["id"])
        assert await coverage.step_agent(db, tenant.id, stored) == row["agent"]
        assert (
            await coverage.step_agent(
                db, tenant.id, await db.get(WorkStep, out_of_scope["id"])
            )
            is None
        )


class TestOneRoleRule:
    """HRP-1325 (review): the coverage row, the step's PATCH and the
    instruction read one role (``coverage.step_role``) - there is no bot the
    row shows and the PATCH refuses, and none the PATCH takes and the row
    hides. Through the API, as the screen goes."""

    @staticmethod
    async def _send(auth_client, step, **body):
        ids = {k: None if v is None else str(v) for k, v in body.items()}
        return await auth_client.patch(f"/api/work/steps/{step['id']}", json=ids)

    @staticmethod
    async def _shown(auth_client, c, step):
        res = await auth_client.get(f"/api/work/containers/{c.id}/coverage")
        assert res.status_code == 200, res.text
        row = next(s for s in res.json()["steps"] if s["step_id"] == str(step["id"]))
        agent = row["agent"]
        return agent["pack_code"], agent["pack_manual"], agent["agent_name"], row

    async def test_a_bot_of_another_role_stands_with_its_role_and_is_changed(
        self, db, tenant, user, seeded, auth_client
    ):
        """The demo's case: P1 gives Extraction, the company's chatbot is of
        Scripted dialogue. It goes on the step with its role, and from then
        on the role's bots are changed like any other - the same bot sent
        again included."""
        chat = await _agent(db, tenant, user, "scripted_dialogue", name="Chatbot")
        voice = await _agent(db, tenant, user, "scripted_dialogue", name="Voice bot")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P1"])

        refused = await self._send(auth_client, step, manual_agent_id=chat["id"])
        assert refused.status_code == 422, refused.text
        assert (await self._shown(auth_client, c, step))[:3] == (
            "extraction",
            False,
            None,
        )

        put = await self._send(
            auth_client,
            step,
            manual_agent_id=chat["id"],
            manual_pack_id=chat["pack_id"],
        )
        assert put.status_code == 200, put.text
        shown = await self._shown(auth_client, c, step)
        assert shown[:3] == ("scripted_dialogue", True, "Chatbot")

        for bot, name in (
            (voice, "Voice bot"),
            (voice, "Voice bot"),
            (chat, "Chatbot"),
        ):
            res = await self._send(auth_client, step, manual_agent_id=bot["id"])
            assert res.status_code == 200, res.text
            assert (await self._shown(auth_client, c, step))[2] == name

    async def test_a_bot_of_the_steps_role_is_changed_and_taken_off(
        self, db, tenant, user, seeded, auth_client
    ):
        """HRP-1291's step - a bot of the role the step's codes give, no
        role named - and the named one alike: taking the bot off leaves the
        role where it was."""
        alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        own = await _step(db, tenant, c, ["P5"])
        named = await _step(db, tenant, c, ["P1"])
        for bot in (alpha, beta, beta):
            res = await self._send(auth_client, own, manual_agent_id=bot["id"])
            assert res.status_code == 200, res.text
        assert (await self._shown(auth_client, c, own))[:3] == (
            "drafting",
            False,
            "Beta",
        )
        res = await self._send(
            auth_client,
            named,
            manual_agent_id=beta["id"],
            manual_pack_id=beta["pack_id"],
        )
        assert res.status_code == 200, res.text

        for step, manual in ((own, False), (named, True)):
            off = await self._send(auth_client, step, manual_agent_id=None)
            assert off.status_code == 200, off.text
            code, pack_manual, bot, row = await self._shown(auth_client, c, step)
            assert (code, pack_manual, bot) == ("drafting", manual, None)
            # Off the step, the role's bots are offered again.
            assert row["fitting_bot_ids"] == [str(alpha["id"]), str(beta["id"])]

    async def test_a_bot_that_lost_a_code_of_the_step_stays_on_it(
        self, db, tenant, user, seeded, auth_client
    ):
        """A bot stands by its role, not by what it can do itself: taking a
        capability from it in the registry moves neither the step's role nor
        the bot, the PATCH still takes it, and other steps of the role still
        offer it."""
        _alpha, beta = await _two_bots(db, tenant, user)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        other = await _step(db, tenant, c, ["P5"])
        assert (
            await self._send(auth_client, step, manual_agent_id=beta["id"])
        ).status_code == 200
        await agents_service.set_agent_primitives(
            db,
            tenant.id,
            beta["id"],
            [PrimitiveOverride(code="P5", mode="remove")],
            user_id=user.id,
        )
        assert (await self._shown(auth_client, c, step))[:3] == (
            "drafting",
            False,
            "Beta",
        )
        again = await self._send(auth_client, step, manual_agent_id=beta["id"])
        assert again.status_code == 200, again.text
        row = (await self._shown(auth_client, c, other))[3]
        assert str(beta["id"]) in row["fitting_bot_ids"]

    async def test_the_instruction_is_written_for_the_role_the_row_shows(
        self, db, tenant, user, seeded
    ):
        chat = await _agent(db, tenant, user, "scripted_dialogue", name="Chatbot")
        c = await _container(db, tenant, user)
        computed = await _step(db, tenant, c, ["P1"])
        named = await _step(db, tenant, c, ["P1"])
        await _patch(
            db,
            tenant,
            named,
            manual_agent_id=chat["id"],
            manual_pack_id=chat["pack_id"],
        )
        for step in (computed, named):
            row, _ = await _row(db, tenant, c, step["id"])
            skill = await service.start_step_skill(
                db, tenant.id, step["id"], user_id=user.id
            )
            assert skill.pack_id == row["agent"]["pack_id"]
        assert row["agent"]["pack_code"] == "scripted_dialogue"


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
    def _lines(*bots, category=None, locale="en"):
        """Drafting steps with these bots (None - no bot), each put on its
        step by the company (HRP-1325: no other bot stands on a step)."""
        from tests.unit.test_work_agent_bundle import _row as _bundle_row

        rows = [
            _bundle_row(position, "drafting", name=name, category=category)
            for position, name in enumerate(bots, start=1)
        ]
        text = bundle.build_readme("Close", bundle.agent_groups(rows), {}, {}, locale)
        return text.splitlines()

    def test_a_role_whose_every_step_has_its_own_bot_has_no_role_line(self):
        """The main case: the one Drafting step got Beta by hand. "Not named
        yet" above "Bot for this step: Beta" would contradict it."""
        lines = self._lines("Beta")
        assert not any(line.startswith("- Your bot") for line in lines)
        step = lines.index("  - 1. Step 1 (AI does it) - no bot instruction yet")
        assert lines[step + 1] == "    - Bot for this step: Beta"

    def test_one_bot_on_two_steps_is_named_under_each(self):
        lines = self._lines("Alpha", "Alpha")
        assert not any(line.startswith("- Your bot") for line in lines)
        assert lines.count("    - Bot for this step: Alpha") == 2

    def test_a_step_code_does_is_no_roles(self):
        """HRP-1324: the README lists what the AI roles block shows - a step
        code does is in neither, its role is counted for the others only."""
        from tests.unit.test_work_agent_bundle import _row as _bundle_row

        rows = [
            _bundle_row(1, "drafting", name="Script", category="code"),
            _bundle_row(2, "drafting", name="Beta", category="chat"),
            _bundle_row(3, "extraction", name="Parser", category="code"),
        ]
        groups = bundle.agent_groups(rows)
        assert [[r["position"] for r in g["steps"]] for g in groups] == [[2]]
        assert "Script" not in bundle.build_readme("Close", groups, {}, {}, "en")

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


class TestTheCodeStep:
    """HRP-1324 (QA 21.12): code does a step its code bot stands on, or one
    marked so (``by_code``) - no bot instruction, no bot to wait for or to
    put on it, and out of the AI roles; the role stays. The code's name is a
    label only."""

    async def test_the_flag_and_the_name_are_fields_of_the_step(
        self, db, tenant, user, seeded, auth_client
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        accepted = await auth_client.post(f"/api/work/containers/{c.id}/accept")
        assert accepted.status_code == 200, accepted.text
        url = f"/api/work/steps/{step['id']}"
        cov_url = f"/api/work/containers/{c.id}/coverage"

        res = await auth_client.patch(url, json={"code_name": "  Python  "})
        assert res.status_code == 200, res.text
        assert (res.json()["code_name"], res.json()["by_code"]) == ("Python", False)
        # A name alone is a label: the step is still a model's.
        row = (await auth_client.get(cov_url)).json()["steps"][0]
        assert (row["code_name"], row["by_code"], row["code_does"]) == (
            "Python",
            False,
            False,
        )
        res = await auth_client.patch(url, json={"by_code": True})
        assert res.json()["by_code"] is True
        listed = await auth_client.get(f"/api/work/containers/{c.id}/steps")
        assert [(s["by_code"], s["code_name"]) for s in listed.json()] == [
            (True, "Python")
        ]
        row = (await auth_client.get(cov_url)).json()["steps"][0]
        assert (row["by_code"], row["code_does"]) == (True, True)
        # Neither is content: the accepted breakdown stays accepted.
        assert (row["state"], res.json()["state"]) == ("accepted", "accepted")
        # A blank name is none; one longer than a bot's name is refused; the
        # flag is never null.
        res = await auth_client.patch(url, json={"code_name": "   "})
        assert res.json()["code_name"] is None
        for bad in ({"code_name": "x" * 201}, {"by_code": None}):
            res = await auth_client.patch(url, json=bad)
            assert res.status_code == 422, bad

    async def test_the_code_name_is_one_line(self, auth_client, db, tenant, user):
        """A line break or a control character inside the name is refused
        with the catalog's message."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        url = f"/api/work/steps/{step['id']}"
        for bad in ("Py\nthon", "Py\tthon", "Py\u2028thon", "Py\x00thon"):
            res = await auth_client.patch(url, json={"code_name": bad})
            assert res.status_code == 422, bad
            assert res.json()["detail"][0]["msg"].endswith(
                translate("errors.validation.single_line", "en")
            ), bad
        # The message resolves to its catalog key, so a de or ru reader
        # gets it in their language (``main._validation_error_handler``).
        assert (
            validation_key_for_message(translate("errors.validation.single_line", "en"))
            == "errors.validation.single_line"
        )
        res = await auth_client.patch(url, json={"code_name": "Python 3.14 (cron)"})
        assert res.json()["code_name"] == "Python 3.14 (cron)"

    async def test_code_needs_no_bot_and_no_instruction(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        marked = await _step(db, tenant, c, ["P5"])
        coded = await _step(db, tenant, c, ["P5"])
        modelled = await _step(db, tenant, c, ["P5"])
        await _agent(db, tenant, user, "drafting", name="Claude")
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        # The marked step, no name, in a role of its own: were it waiting for
        # a bot, the open bots would count two roles.
        await _patch(
            db,
            tenant,
            marked,
            by_code=True,
            manual_pack_id=await _pack_id(db, "coordinator"),
        )
        await _patch(db, tenant, coded, manual_agent_id=script["id"])
        result = await coverage.compute(db, tenant.id, c.id)
        rows = {r["step_id"]: r for r in result["steps"]}
        for step, role in ((marked, "coordinator"), (coded, "drafting")):
            row = rows[step["id"]]
            assert row["code_does"], step
            assert row["agent"]["pack_code"] == role
            assert (row["needs_instruction"], row["todo"]) == (False, None)
            assert row["fitting_bot_ids"] == []
        # Nothing on the code steps' account is open; the model's step waits.
        assert not rows[modelled["id"]]["code_does"]
        assert rows[modelled["id"]]["todo"] == "not_automated_yet"
        assert coverage.summary_of(result)["open"]["bots"] == 1
        assert coverage.summary_of(result)["open"]["instructions"] == 1
        # The AI roles of the bot kit: the model's step alone.
        groups = bundle.agent_groups(result["steps"])
        assert [[r["step_id"] for r in g["steps"]] for g in groups] == [
            [modelled["id"]]
        ]

    async def test_code_with_or_without_a_bot_is_already_automated(
        self, db, tenant, user, seeded
    ):
        """Code does the step today: its hours are automated whether a code
        bot stands on it or it is only marked - else they would be in
        neither the automated hours nor an open item."""
        c = await _container(db, tenant, user)
        hours = {"hours_per_run": 1, "runs_per_year": 100}
        marked = await _step(db, tenant, c, ["P5"], **hours)
        coded = await _step(db, tenant, c, ["P5"], **hours)
        # Two steps a model would do, none on them: the shares need four.
        await _step(db, tenant, c, ["P5"], **hours)
        await _step(db, tenant, c, ["P5"], **hours)
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        await _patch(db, tenant, marked, by_code=True)
        await _patch(db, tenant, coded, manual_agent_id=script["id"])
        result = await coverage.compute(db, tenant.id, c.id)
        assert (result["hours"]["automated"], result["hours"]["total"]) == (200, 400)
        assert coverage.summary_of(result)["automated_share"] == 50

    async def test_clearing_the_name_does_not_change_what_does_the_step(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        marked = await _step(db, tenant, c, ["P5"])
        coded = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        await _patch(db, tenant, marked, by_code=True, code_name="Python")
        await _patch(
            db, tenant, coded, manual_agent_id=script["id"], code_name="Python"
        )
        for step in (marked, coded):
            await _patch(db, tenant, step, code_name=None)
        rows = {
            r["step_id"]: r
            for r in (await coverage.compute(db, tenant.id, c.id))["steps"]
        }
        assert [
            (rows[s["id"]]["code_name"], rows[s["id"]]["code_does"])
            for s in (marked, coded)
        ] == [(None, True), (None, True)]

    async def test_not_done_by_code_makes_it_an_ai_step_again(
        self, db, tenant, user, seeded
    ):
        """The panel's "Not done by code": the flag off, and the code bot
        off the step where one stands - the step asks for a bot and its
        instruction as any AI step does, the bot is offered again."""
        c = await _container(db, tenant, user)
        marked = await _step(db, tenant, c, ["P5"])
        coded = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        await _patch(db, tenant, marked, by_code=True, code_name="Python")
        await _patch(db, tenant, coded, manual_agent_id=script["id"])
        await _patch(db, tenant, marked, by_code=False)
        await _patch(db, tenant, coded, by_code=False, manual_agent_id=None)
        rows = {
            r["step_id"]: r
            for r in (await coverage.compute(db, tenant.id, c.id))["steps"]
        }
        for step in (marked, coded):
            row = rows[step["id"]]
            assert not row["code_does"], step
            assert row["agent"]["agent_id"] is None
            assert (row["needs_instruction"], row["todo"]) == (
                True,
                "not_automated_yet",
            )
            assert row["fitting_bot_ids"] == [script["id"]]

    async def test_a_step_moved_to_people_is_not_codes_and_comes_back(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        await _patch(db, tenant, step, manual_agent_id=script["id"])
        await _patch(db, tenant, step, manual_mode="blocked_judgment")
        row, _ = await _row(db, tenant, c, step["id"])
        assert not row["code_does"]
        await _patch(db, tenant, step, manual_mode="automatable")
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["code_does"] and row["agent"]["agent_id"] == script["id"]

    async def test_a_new_role_marks_the_step_codes_and_keeps_a_name(
        self, db, tenant, user, seeded
    ):
        """The role of a code step can be changed (QA 21.12): the code bot
        is not of the new role and leaves the step, the step is marked as
        code's and named as the screen named it, unless a name is typed or
        cleared in the same request."""
        c = await _container(db, tenant, user)
        bare = await _step(db, tenant, c, ["P5"])
        typed = await _step(db, tenant, c, ["P5"])
        cleared = await _step(db, tenant, c, ["P5"])
        unmarked = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        chat = await _agent(db, tenant, user, "drafting", name="Claude")
        modelled = await _step(db, tenant, c, ["P5"])
        for step in (bare, unmarked):
            await _patch(db, tenant, step, manual_agent_id=script["id"])
        for step in (typed, cleared):
            await _patch(
                db, tenant, step, manual_agent_id=script["id"], code_name="Python"
            )
        await _patch(db, tenant, modelled, manual_agent_id=chat["id"])
        other = await _pack_id(db, "coordinator")
        for step in (bare, typed, modelled):
            await _patch(db, tenant, step, manual_pack_id=other)
        await _patch(db, tenant, cleared, manual_pack_id=other, code_name=None)
        # The same request makes it an AI step: nothing is kept.
        await _patch(db, tenant, unmarked, manual_pack_id=other, by_code=False)
        rows = {
            r["step_id"]: r
            for r in (await coverage.compute(db, tenant.id, c.id))["steps"]
        }
        got = [
            (
                rows[s["id"]]["agent"]["pack_code"],
                rows[s["id"]]["agent"]["agent_id"],
                rows[s["id"]]["by_code"],
                rows[s["id"]]["code_name"],
                rows[s["id"]]["code_does"],
            )
            for s in (bare, typed, cleared, unmarked, modelled)
        ]
        assert got == [
            ("coordinator", None, True, "sync.py", True),
            ("coordinator", None, True, "Python", True),
            ("coordinator", None, True, None, True),
            ("coordinator", None, False, None, False),
            # A model's bot leaves as before, and the step is a model's.
            ("coordinator", None, False, None, False),
        ]

    async def test_a_code_bot_that_stood_on_no_step_marks_none(
        self, db, tenant, user, seeded
    ):
        """A new role marks a step as code's only where its code bot stood
        on it: one moved to another role in the registry stands nowhere."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        await _patch(db, tenant, step, manual_agent_id=script["id"])
        await db.execute(
            update(AIAgent)
            .where(AIAgent.id == script["id"])
            .values(pack_id=await _pack_id(db, "coordinator"))
        )
        await db.commit()
        await _patch(db, tenant, step, manual_pack_id=await _pack_id(db, "extraction"))
        row, _ = await _row(db, tenant, c, step["id"])
        assert (row["by_code"], row["code_name"], row["code_does"]) == (
            False,
            None,
            False,
        )

    async def test_a_reclassification_that_moves_the_role_keeps_the_step_codes(
        self, db, tenant, user, seeded
    ):
        """New codes give the step another role and its code bot stands on
        it no more: code still does it, as after a role named by hand. A
        model's bot leaves as before."""
        from unittest.mock import patch

        from app.modules.ai import llm_client
        from app.modules.work.schemas import ReclassifyRequest

        c = await _container(db, tenant, user)
        coded = await _step(db, tenant, c, ["P5"])
        modelled = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        chat = await _agent(db, tenant, user, "drafting", name="Claude")
        await _patch(db, tenant, coded, manual_agent_id=script["id"])
        await _patch(db, tenant, modelled, manual_agent_id=chat["id"])

        def _answer(_prompt, *_a, schema=None, **_k):
            return schema.model_validate(
                {
                    "steps": [
                        {
                            "primitives": ["P1"],
                            "responsibility": "none",
                            "output_type": "draft",
                            "evidence": [],
                        }
                    ]
                }
            )

        with patch.object(llm_client, "generate_json", side_effect=_answer):
            for step in (coded, modelled):
                await service.reclassify_step(
                    db, tenant.id, step["id"], ReclassifyRequest(comment="a script")
                )
        rows = {
            r["step_id"]: r
            for r in (await coverage.compute(db, tenant.id, c.id))["steps"]
        }
        got = [
            (
                rows[s["id"]]["agent"]["pack_code"],
                rows[s["id"]]["agent"]["agent_id"],
                rows[s["id"]]["by_code"],
                rows[s["id"]]["code_name"],
                rows[s["id"]]["code_does"],
            )
            for s in (coded, modelled)
        ]
        assert got == [
            ("extraction", None, True, "sync.py", True),
            ("extraction", None, False, None, False),
        ]

    async def test_no_mark_without_a_role_or_where_the_bot_stood_nowhere(
        self, db, tenant, user, seeded
    ):
        """A new role marks nothing where no role takes the step after it -
        it waits for one as any AI step - nor where the code bot did not
        stand: a step its mode keeps with people."""
        c = await _container(db, tenant, user)
        # No role covers P6: the step is put in an AI lane and given one.
        roleless = await _step(db, tenant, c, ["P6"])
        kept = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        drafting = await _pack_id(db, "drafting")
        await _patch(
            db,
            tenant,
            roleless,
            manual_mode="automatable",
            manual_pack_id=drafting,
            manual_agent_id=script["id"],
        )
        await _patch(db, tenant, kept, manual_agent_id=script["id"])
        await _patch(db, tenant, kept, manual_mode="blocked_judgment")
        row, _ = await _row(db, tenant, c, roleless["id"])
        assert row["code_does"]
        # The role back to computed: none.
        await _patch(db, tenant, roleless, manual_pack_id=None)
        # Back in an AI lane under another role, in one request: the role
        # after differs from the bot's, but the bot did not stand on the step
        # kept with people - its row has no bot (``_code_bot_on``).
        await _patch(
            db,
            tenant,
            kept,
            manual_mode="automatable",
            manual_pack_id=await _pack_id(db, "extraction"),
        )
        rows = {
            r["step_id"]: r
            for r in (await coverage.compute(db, tenant.id, c.id))["steps"]
        }
        assert [
            (rows[s["id"]]["by_code"], rows[s["id"]]["code_name"])
            for s in (roleless, kept)
        ] == [(False, None), (False, None)]

    async def test_a_reclassification_marks_only_a_step_its_code_bot_leaves(
        self, db, tenant, user, seeded
    ):
        """No mark where the role stays, where the code bot did not stand
        before (the step's mode kept it with people), or where the new codes
        leave the step to no role."""
        from unittest.mock import patch

        from app.modules.ai import llm_client
        from app.modules.work.schemas import ReclassifyRequest

        c = await _container(db, tenant, user)
        same = await _step(db, tenant, c, ["P5"])
        kept = await _step(db, tenant, c, ["P5"])
        roleless = await _step(db, tenant, c, ["P5"])
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        for step in (same, kept, roleless):
            await _patch(db, tenant, step, manual_agent_id=script["id"])
        await _patch(db, tenant, kept, manual_mode="blocked_judgment")
        answers = {same["id"]: ["P5"], kept["id"]: ["P1"], roleless["id"]: ["P6"]}

        for step in (same, kept, roleless):

            def _answer(_prompt, *_a, schema=None, codes=answers[step["id"]], **_k):
                return schema.model_validate(
                    {
                        "steps": [
                            {
                                "primitives": codes,
                                "responsibility": "none",
                                "output_type": "draft",
                                "evidence": [],
                            }
                        ]
                    }
                )

            with patch.object(llm_client, "generate_json", side_effect=_answer):
                await service.reclassify_step(
                    db, tenant.id, step["id"], ReclassifyRequest(comment="again")
                )
        rows = {
            r["step_id"]: r
            for r in (await coverage.compute(db, tenant.id, c.id))["steps"]
        }
        assert [rows[s["id"]]["by_code"] for s in (same, kept, roleless)] == [
            False,
            False,
            False,
        ]
        # The role stayed: the code bot still stands, code does the step.
        assert rows[same["id"]]["code_does"]

    async def test_no_ai_bot_on_a_step_marked_as_codes(
        self, db, tenant, user, seeded, auth_client
    ):
        """Code does a marked step: an AI bot is refused on it, and a step an
        AI bot stands on is not marked - through the API, as the screen
        offers neither."""
        c = await _container(db, tenant, user)
        modelled = await _step(db, tenant, c, ["P5"])
        marked = await _step(db, tenant, c, ["P5"])
        chat = await _agent(db, tenant, user, "drafting", name="Claude")
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        await _patch(db, tenant, modelled, manual_agent_id=chat["id"])
        await _patch(db, tenant, marked, by_code=True)

        async def send(step, **body):
            return await auth_client.patch(f"/api/work/steps/{step['id']}", json=body)

        extraction = await _pack_id(db, "extraction")
        parser = await _agent(db, tenant, user, "extraction", name="Parser")
        for step, body in (
            (modelled, {"by_code": True}),
            (marked, {"manual_agent_id": str(chat["id"])}),
            # The AI bot comes with its role in the same request.
            (
                marked,
                {
                    "manual_agent_id": str(parser["id"]),
                    "manual_pack_id": str(extraction),
                },
            ),
        ):
            res = await send(step, **body)
            assert res.status_code == 422, body
            assert res.json()["code"] == "work_step_code_ai_bot", body
        # A code bot, and an AI bot taken off in the same request, are fine.
        assert (await send(marked, manual_agent_id=str(script["id"]))).is_success
        res = await send(modelled, by_code=True, manual_agent_id=None)
        assert res.is_success and res.json()["by_code"] is True

    async def test_code_is_marked_only_under_an_ai_role(
        self, db, tenant, user, seeded, auth_client
    ):
        """HRP-1416: "code does it" works only under an AI role, so a step
        that has none once the request lands is refused, with nothing written;
        whatever else is on the step does not matter."""
        c = await _container(db, tenant, user)
        person = await _employee(db, tenant)
        drafting = str(await _pack_id(db, "drafting"))

        async def send(step, **body):
            res = await auth_client.patch(f"/api/work/steps/{step['id']}", json=body)
            return res.status_code, res.json().get("code")

        async def marked(step):
            row = await db.get(WorkStep, step["id"], populate_existing=True)
            return row.by_code, row.code_name, row.manual_pack_id

        refused = (422, "work_step_code_no_role")
        # No one role takes P5+P9; B2 is out of the match, and a step nobody
        # classified has no codes at all.
        step = await _step(db, tenant, c, ["P5", "P9"])
        typed = await service.create_step(
            db, tenant.id, c.id, StepCreate(title="Typed in")
        )
        for bare in (step, await _step(db, tenant, c, ["B2"]), typed):
            assert await send(bare, by_code=True, code_name="Python") == refused
            assert await marked(bare) == (False, None, None)
            # Taking the mark off needs no role.
            assert await send(bare, by_code=False) == (200, None)

        # The role in the same request, then the role that is there already.
        assert await send(step, by_code=True, manual_pack_id=drafting) == (200, None)
        assert (await marked(step))[0] is True
        fits = await _step(db, tenant, c, ["P5"])
        await _patch(db, tenant, fits, executor_employee_ids=[person.id])
        assert await send(fits, by_code=True) == (200, None)

        # The role goes and the mark stays, silently: neither that nor sending
        # the stored mark again is refused.
        assert await send(step, manual_pack_id=None) == (200, None)
        assert await send(step, by_code=True) == (200, None)
        assert await send(step, title="Renamed", by_code=True) == (200, None)
        assert await marked(step) == (True, None, None)
        row, _ = await _row(db, tenant, c, step["id"])
        assert (row["by_code"], row["code_does"]) == (True, False)
        # The role taken off and the mark put on in one request.
        other = await _step(db, tenant, c, ["P5", "P9"])
        await _patch(db, tenant, other, manual_pack_id=uuid.UUID(drafting))
        assert await send(other, by_code=True, manual_pack_id=None) == refused
        assert (await marked(other))[2] == uuid.UUID(drafting)

    async def test_a_stored_mark_is_not_asked_about_when_its_role_goes(
        self, db, tenant, user, seeded, auth_client
    ):
        """HRP-1416: the mark sent along with the role taken off turns on
        nothing - the step is marked already: the role goes, the mark stays."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5", "P9"])
        drafting = await _pack_id(db, "drafting")
        await _patch(db, tenant, step, manual_pack_id=drafting, by_code=True)

        res = await auth_client.patch(
            f"/api/work/steps/{step['id']}",
            json={"by_code": True, "manual_pack_id": None},
        )

        assert res.status_code == 200, res.text
        row = await db.get(WorkStep, step["id"], populate_existing=True)
        assert (row.by_code, row.manual_pack_id) == (True, None)

    async def test_a_named_role_that_does_not_fit_is_no_role_in_a_mode_of_people(
        self, db, tenant, user, seeded, auth_client
    ):
        """HRP-1416: with people doing the step the role named by hand is not
        read, only the one its codes match - and P5+P9 matches none. Back in
        an AI lane the named role counts again."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5", "P9"])
        drafting = await _pack_id(db, "drafting")
        await _patch(db, tenant, step, manual_pack_id=drafting)
        await _patch(db, tenant, step, manual_mode="blocked_judgment")
        url = f"/api/work/steps/{step['id']}"

        res = await auth_client.patch(url, json={"by_code": True})

        assert (res.status_code, res.json()["code"]) == (422, "work_step_code_no_role")
        row = await db.get(WorkStep, step["id"], populate_existing=True)
        assert (row.by_code, row.manual_pack_id) == (False, drafting)
        res = await auth_client.patch(
            url, json={"by_code": True, "manual_mode": "automatable"}
        )
        assert res.status_code == 200, res.text
        assert res.json()["by_code"] is True

    async def test_the_mark_answers_as_any_edit_where_the_step_is_closed(
        self, db, tenant, user, seeded, auth_client, client
    ):
        """HRP-1416: the access and the archive are asked before the role."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5", "P9"])
        url = f"/api/work/steps/{step['id']}"
        body = {"by_code": True}

        missing = f"/api/work/steps/{uuid.uuid4()}"
        assert (await auth_client.patch(missing, json=body)).status_code == 404
        other = await _other_tenant(db)
        _, _, stranger = await _person(db, other, "admin")
        assert (await client.patch(url, json=body, headers=stranger)).status_code == 404
        # Reads the process as the checker of a step, and may not edit it.
        _, checker, reader = await _person(db, tenant, "employee")
        await _patch(db, tenant, step, accountable_employee_id=checker.id)
        assert (await client.patch(url, json=body, headers=reader)).status_code == 403

        await service.update_container(
            db, tenant.id, c.id, ContainerUpdate(status="archived")
        )
        assert (await auth_client.patch(url, json=body)).status_code == 409

    async def test_runs_are_shown_where_a_bot_stands_to_send_them(
        self, db, tenant, user, seeded
    ):
        """A code step with its code bot shows the bot's runs and counts
        among the steps that report; one with no bot - after a new role took
        the bot off - shows the runs of nobody and is not counted."""
        from tests.unit.test_cl_runs_fact import _runs

        c = await _container(db, tenant, user)
        coded = await _step(db, tenant, c, ["P5"], runs_per_year=365)
        left = await _step(db, tenant, c, ["P5"], runs_per_year=365)
        script = await _agent(
            db, tenant, user, "drafting", name="sync.py", category="code"
        )
        for step in (coded, left):
            await _patch(db, tenant, step, manual_agent_id=script["id"])
            await _runs(db, tenant, step, script, ("done", 3, 1))
        await _patch(db, tenant, left, manual_pack_id=await _pack_id(db, "coordinator"))
        result = await coverage.compute(db, tenant.id, c.id)
        rows = {r["step_id"]: r for r in result["steps"]}
        assert rows[coded["id"]]["runs"]["count_30d"] == 3
        assert rows[left["id"]]["code_does"] and rows[left["id"]]["runs"] is None
        fact = result["hours"]["fact_30d"]
        assert (fact["steps_reporting"], fact["ai_steps"]) == (1, 1)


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
