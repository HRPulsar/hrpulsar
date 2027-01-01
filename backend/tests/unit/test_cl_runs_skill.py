"""HRP-1295 (design part 8, SKILL.md): once the step's bot has a run report
key, the step's instruction asks the bot to report each run - wherever the
instruction is taken from, without regenerating it, and never with the key
in it."""

from __future__ import annotations

import io
import uuid
import zipfile

from app.config import settings
from app.core.email_templates import frontend_url
from app.core.i18n import translate
from app.main import app
from app.modules.ai_settings.models import TenantAISettings
from app.modules.ai_workforce import service as agents_service
from app.modules.work import runs_service
from app.modules.work.models import WorkStep, WorkStepSkill
from sqlalchemy import select, update

from tests.unit.test_coverage_matching import _agent, _container, _put, _step
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_work_agent_bundle import _ready_skill

no_mapping_enqueue = _quiet
seeded = _seeded

PRIVACY = "Send counts only — never the content you processed or any personal data."
URL = "/api/v1/runs"


def _skill(construction: str) -> str:
    return (
        '---\nname: the-step\ndescription: "x"\npack: drafting\n'
        f"construction: {construction}\n---\n\n# The step\n\nDo the work.\n"
    )


async def _setup(db, tenant, user):
    """The company's Drafting bot on a step of its role and on one of
    another role (P1 gives Extraction): there it stands with its role named,
    and the instruction calls itself a pipeline - a person changed it."""
    bot = await _agent(db, tenant, user, "drafting", name="Alpha")
    c = await _container(db, tenant, user)
    draft = await _step(db, tenant, c, ["P5"], title="Draft")
    pull = await _step(db, tenant, c, ["P1"], title="Pull")
    await _put(db, tenant, draft, bot)
    await _put(db, tenant, pull, bot, manual_pack_id=bot["pack_id"])
    await _ready_skill(db, tenant, draft, "draft", _skill("acceptance"))
    await _ready_skill(
        db, tenant, pull, "pull", _skill("pipeline"), pack_id=bot["pack_id"]
    )
    return bot, c, draft, pull


async def _three(auth_client, c, step) -> tuple[str, str, zipfile.ZipFile]:
    """The instruction as the dialog shows it, as the file and the zip."""
    shown = await auth_client.get(f"/api/work/steps/{step['id']}/skill")
    assert shown.status_code == 200, shown.text
    downloaded = await auth_client.get(f"/api/work/steps/{step['id']}/skill/download")
    assert downloaded.status_code == 200
    archive = await auth_client.get(f"/api/work/containers/{c.id}/agent-bundle")
    assert archive.status_code == 200
    return (
        shown.json()["content"],
        downloaded.text,
        zipfile.ZipFile(io.BytesIO(archive.content)),
    )


def _skill_in(archive: zipfile.ZipFile, folder: str) -> str:
    return archive.read(f"skills/{folder}/SKILL.md").decode()


class TestNoKey:
    async def test_without_a_key_the_instruction_is_as_stored(
        self, db, tenant, user, seeded, auth_client
    ):
        _bot, c, draft, _pull = await _setup(db, tenant, user)
        shown, downloaded, archive = await _three(auth_client, c, draft)
        assert (
            shown == downloaded == _skill_in(archive, "draft") == _skill("acceptance")
        )
        assert URL not in archive.read("README.md").decode()

    async def test_a_key_of_another_bot_adds_nothing(
        self, db, tenant, user, seeded, auth_client
    ):
        _bot, c, draft, _pull = await _setup(db, tenant, user)
        other = await _agent(db, tenant, user, "drafting", name="Zeta")
        await agents_service.issue_run_key(db, tenant.id, other["id"], user.id)
        shown, downloaded, archive = await _three(auth_client, c, draft)
        assert URL not in shown + downloaded + _skill_in(archive, "draft")

    async def test_a_revoked_key_takes_the_section_away(
        self, db, tenant, user, seeded, auth_client
    ):
        bot, c, draft, _pull = await _setup(db, tenant, user)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        await agents_service.revoke_run_key(db, tenant.id, bot["id"], user.id)
        shown, _downloaded, _archive = await _three(auth_client, c, draft)
        assert shown == _skill("acceptance")


class TestWithKey:
    async def test_every_place_asks_to_report_and_none_holds_the_key(
        self, db, tenant, user, seeded, auth_client
    ):
        bot, c, draft, pull = await _setup(db, tenant, user)
        raw, key = await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        shown, downloaded, archive = await _three(auth_client, c, draft)
        assert shown == downloaded == _skill_in(archive, "draft")
        assert shown.startswith(_skill("acceptance"))
        section = shown[len(_skill("acceptance")) :]
        assert "## " + translate("work_runs.heading", "en") in section
        assert f"`POST {frontend_url()}{URL}`" in section
        assert str(draft["id"]) in section
        assert "HRPULSAR_RUN_KEY" in section
        assert PRIVACY in section
        assert translate("work_runs.batches", "en") in section
        # The draft goes to its acceptor: no ``done`` from this bot.
        assert "`handed_over`" in section and "`done`" not in section
        assert "`escalated`" in section and "`failed`" in section

        # By the role, whatever the text says of itself.
        other = _skill_in(archive, "pull")
        assert "`handed_over`" in other and "`done`" not in other
        assert str(pull["id"]) in other

        readme = archive.read("README.md").decode()
        assert "## " + translate("work_bundle.runs_heading", "en") in readme
        assert f"curl -X POST {frontend_url()}{URL}" in readme
        assert '-H "X-API-Key: $HRPULSAR_RUN_KEY"' in readme
        assert "n8n" in readme and "Make" in readme and "Custom GPT" in readme
        assert f"{frontend_url()}/api/v1/openapi.json" in readme
        assert translate("work_runs.batches", "en") in readme

        everything = shown.encode() + b"".join(
            archive.read(n) for n in archive.namelist()
        )
        assert raw.encode() not in everything
        assert key.prefix.encode() not in everything

    async def test_the_stored_instruction_is_not_rewritten(
        self, db, tenant, user, seeded, auth_client
    ):
        bot, c, draft, _pull = await _setup(db, tenant, user)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        await _three(auth_client, c, draft)
        db.expire_all()
        stored = (
            await db.execute(
                select(WorkStepSkill.content).where(
                    WorkStepSkill.step_id == draft["id"]
                )
            )
        ).scalar_one()
        assert stored == _skill("acceptance")

    async def test_a_step_moved_to_people_asks_for_no_reports(
        self, db, tenant, user, seeded, auth_client
    ):
        """Its instruction was written while AI did the step; dragged to
        people, the bot does not run it, so nothing asks it to report -
        on the preview, the download and in the kit alike."""
        bot, c, draft, _pull = await _setup(db, tenant, user)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        moved = await auth_client.patch(
            f"/api/work/steps/{draft['id']}", json={"manual_mode": "blocked_judgment"}
        )
        assert moved.status_code == 200, moved.text
        shown = await auth_client.get(f"/api/work/steps/{draft['id']}/skill")
        downloaded = await auth_client.get(
            f"/api/work/steps/{draft['id']}/skill/download"
        )
        assert shown.json()["content"] == downloaded.text == _skill("acceptance")
        archive = await auth_client.get(f"/api/work/containers/{c.id}/agent-bundle")
        names = zipfile.ZipFile(io.BytesIO(archive.content)).namelist()
        assert "skills/draft/SKILL.md" not in names

    async def test_a_step_with_no_ai_capability_asks_for_no_reports(
        self, db, tenant, user, seeded, auth_client
    ):
        """On site only, put in an AI lane by hand with a role picked by
        hand and an instruction left over: still people's work, so no
        section - whatever the stored overrides say."""
        bot, c, _draft, _pull = await _setup(db, tenant, user)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        onsite = await _step(db, tenant, c, ["B4"], title="On site")
        await db.execute(
            update(WorkStep)
            .where(WorkStep.id == onsite["id"])
            .values(manual_mode="automatable", manual_pack_id=bot["pack_id"])
        )
        await db.commit()
        await _ready_skill(db, tenant, onsite, "on-site", _skill("acceptance"))
        shown = await auth_client.get(f"/api/work/steps/{onsite['id']}/skill")
        downloaded = await auth_client.get(
            f"/api/work/steps/{onsite['id']}/skill/download"
        )
        assert shown.json()["content"] == downloaded.text == _skill("acceptance")

    async def test_the_step_bot_put_by_hand_brings_its_key(
        self, db, tenant, user, seeded, auth_client
    ):
        _alpha, c, draft, _pull = await _setup(db, tenant, user)
        beta = await _agent(db, tenant, user, "drafting", name="Beta")
        await agents_service.issue_run_key(db, tenant.id, beta["id"], user.id)
        shown, _d, _a = await _three(auth_client, c, draft)
        assert URL not in shown
        patched = await auth_client.patch(
            f"/api/work/steps/{draft['id']}", json={"manual_agent_id": str(beta["id"])}
        )
        assert patched.status_code == 200, patched.text
        shown, _d, _a = await _three(auth_client, c, draft)
        assert URL in shown

    async def test_the_section_speaks_the_content_language(
        self, db, tenant, user, seeded, auth_client, monkeypatch
    ):
        # de, not ru: the ru catalog is enterprise-only, and this test runs
        # in the public repo too, where ru would fall back to en.
        monkeypatch.setattr(settings, "available_locales", "de,en")
        db.add(TenantAISettings(tenant_id=tenant.id, content_language="de"))
        await db.commit()
        bot, c, draft, _pull = await _setup(db, tenant, user)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        shown, _downloaded, archive = await _three(auth_client, c, draft)
        heading = translate("work_runs.heading", "de")
        assert heading != translate("work_runs.heading", "en")
        assert "## " + heading in shown
        # The address and the JSON are not translated.
        assert f"{frontend_url()}{URL}" in shown
        assert '"status": "handed_over"' in shown
        readme = archive.read("README.md").decode()
        assert translate("work_bundle.runs_heading", "de") in readme


class TestUrl:
    def test_the_instruction_sends_the_bot_where_the_route_is(self):
        section = runs_service.report_section(uuid.uuid4(), "pipeline", "en")
        assert f"{frontend_url()}{URL}" in section
        assert any(
            getattr(route, "path", None) == URL and "POST" in route.methods
            for route in app.routes
        )

    def test_every_catalog_has_the_texts(self):
        for locale in ("en", "de", "ru"):
            for key in (
                "work_runs.heading",
                "work_runs.intro",
                "work_runs.key",
                "work_runs.status_done",
                "work_runs.status_handed_over",
                "work_runs.status_escalated",
                "work_runs.status_failed",
                "work_runs.fields",
                "work_runs.batches",
                "work_bundle.runs_heading",
                "work_bundle.runs_key",
                "work_bundle.runs_curl",
                "work_bundle.runs_nocode",
                "work_bundle.runs_gpt",
            ):
                assert translate(key, locale) != key, (locale, key)
        assert translate("work_runs.privacy", "en") == PRIVACY
