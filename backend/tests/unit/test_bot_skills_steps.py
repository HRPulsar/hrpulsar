"""HRP-1363: the instruction of a step and its skill in the library are one
text - a generation writes the version it is charged for, and the step, the
download and the bot kit hand out the library's current one."""

from __future__ import annotations

import asyncio
import io
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.core import billing_hooks
from app.core.i18n import translate
from app.modules.ai import llm_client
from app.modules.ai_workforce import service as agents_service
from app.modules.bot_skills import service as library
from app.modules.bot_skills.models import BotSkill, BotSkillVersion
from app.modules.work import coverage, service, tasks
from app.modules.work.models import WorkContainer, WorkStep, WorkStepSkill
from app.modules.work.schemas import ContainerUpdate
from sqlalchemy import delete, select, update

from tests.unit._work_factories import (
    _agent,
    _container,
    _pack_id,
    _put,
    _step,
    no_mapping_enqueue,
    seeded,
)
from tests.unit.test_section_gate import _save
from tests.unit.test_skill_generation import _ANSWER, _Fake
from tests.unit.test_work_access import _person

__all__ = ["no_mapping_enqueue", "seeded"]

NAME = "month-end-close-bank-reconciliation"
# A text a worker of the release before left on the step.
OLD = f'---\nname: {NAME}\ndescription: "x"\n---\n\n# Before the library\n'


def _answer(text: str):
    return _ANSWER.model_copy(update={"body": f"# {text}\n"})


def _edited(text: str) -> str:
    return f"---\nname: {NAME}\ndescription: An edit\n---\n\n# {text}\n"


@pytest.fixture
async def process(db, tenant, user, seeded):
    return await _container(db, tenant, user)


@pytest.fixture
async def step(db, tenant, process):
    return await _step(db, tenant, process, ["P1"], title="Bank reconciliation")


@pytest.fixture
def generate(db, tenant, user, session_factory):
    """One generation as the route and the worker run it; the task's answer."""

    async def run(step, answer=None):
        row = await service.start_step_skill(db, tenant.id, step["id"], user_id=user.id)
        fake = answer if callable(answer) else _Fake(answer or _ANSWER)
        with patch.object(llm_client, "generate_json", new=fake):
            done = await tasks.execute_skill(
                session_factory, row.id, row.updated_at, tenant_id=tenant.id
            )
        db.expunge(row)  # the worker wrote it in a session of its own
        return done

    return run


async def _row(db, step) -> WorkStepSkill | None:
    return await db.scalar(
        select(WorkStepSkill).where(WorkStepSkill.step_id == step["id"])
    )


async def _library(db, tenant) -> list[BotSkill]:
    return list(
        await db.scalars(
            select(BotSkill)
            .where(BotSkill.tenant_id == tenant.id)
            .order_by(BotSkill.created_at)
            .execution_options(populate_existing=True)
        )
    )


async def _history(db, tenant) -> list[tuple]:
    """``(the text's heading, its author)`` of every version, oldest first."""
    rows = await db.execute(
        select(BotSkillVersion.body, BotSkillVersion.created_by_id)
        .where(BotSkillVersion.tenant_id == tenant.id)
        .order_by(BotSkillVersion.skill_id, BotSkillVersion.version)
    )
    return [(body.split("\n# ")[1].split("\n")[0], author) for body, author in rows]


async def _edit(db, skill, text) -> None:
    await library.append_version(
        db, skill, body=_edited(text), source="edit", user_id=None
    )
    await db.commit()


async def _link(client, process, step, headers=None) -> str | None:
    r = await client.get(f"/api/work/containers/{process.id}/coverage", headers=headers)
    assert r.status_code == 200, r.text
    [row] = [s for s in r.json()["steps"] if s["step_id"] == str(step["id"])]
    return row["bot_skill_id"]


async def _kit(client, process) -> dict[str, str]:
    """The files of the bot kit; nothing when there is none to make."""
    r = await client.get(f"/api/work/containers/{process.id}/agent-bundle")
    if r.status_code == 404:
        return {}
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    return {name: archive.read(name).decode() for name in archive.namelist()}


async def _places(client, process, step) -> set[str]:
    """The text in the window, in the file and in the kit."""
    url = f"/api/work/steps/{step['id']}/skill"
    kit = await _kit(client, process)
    return {
        (await client.get(url)).json()["content"],
        (await client.get(f"{url}/download")).text,
        kit[f"skills/{NAME}/SKILL.md"],
    }


def _released(release: AsyncMock, tenant, skill_id) -> None:
    """The hold of this instruction was dropped, once."""
    release.assert_awaited_once()
    assert release.await_args.args[1] == tenant.id
    assert str(release.await_args.kwargs["entity_id"]) == str(skill_id)
    assert release.await_args.kwargs["action"] == "work_skill.generate"


class TestGeneration:
    @pytest.mark.parametrize("demo", [False, True], ids=["company", "demo"])
    async def test_the_first_one_is_version_1_and_brings_the_link(
        self, db, tenant, user, auth_client, process, step, generate, demo
    ):
        tenant.is_demo = demo
        await db.commit()
        assert await _link(auth_client, process, step) is None
        assert (await generate(step))["status"] == "ready"
        [skill] = await _library(db, tenant)
        assert (skill.name, skill.step_id) == (NAME, step["id"])
        assert (skill.current_version, skill.source) == (1, "coverage")
        assert await _history(db, tenant) == [("Bank reconciliation", user.id)]
        assert await _link(auth_client, process, step) == str(skill.id)

    async def test_the_next_one_is_the_next_version_and_the_first_still_opens(
        self, db, tenant, auth_client, process, step, generate
    ):
        await generate(step, _answer("One"))
        await generate(step, _answer("Two"))
        [skill] = await _library(db, tenant)
        assert skill.current_version == 2
        first = await auth_client.get(f"/api/bot-skills/{skill.id}/versions/1")
        assert "# One" in first.json()["body"]
        [text] = await _places(auth_client, process, step)
        assert "# Two" in text

    async def test_a_text_from_before_the_library_is_version_1(
        self, db, tenant, user, step, generate
    ):
        db.add(
            WorkStepSkill(
                tenant_id=tenant.id,
                step_id=step["id"],
                status="ready",
                catalog_version="v1.1",
                skill_name=NAME,
                content=OLD,
            )
        )
        await db.commit()
        await generate(step, _answer("One"))
        assert await _history(db, tenant) == [
            ("Before the library", None),
            ("One", user.id),
        ]

    async def test_a_text_an_old_worker_put_beside_the_skill_waits_for_the_next(
        self, db, tenant, user, auth_client, process, step, generate
    ):
        await generate(step, _answer("One"))
        (await _row(db, step)).content = OLD
        await db.commit()
        [text] = await _places(auth_client, process, step)
        assert "# One" in text
        await generate(step, _answer("Two"))
        assert await _history(db, tenant) == [
            ("One", user.id),
            ("Before the library", None),
            ("Two", user.id),
        ]

    async def test_a_failed_one_leaves_the_library_as_it_was(
        self, db, tenant, user, step, generate
    ):
        await generate(step, _answer("One"))
        done = await generate(step, RuntimeError("down"))
        assert done["status"] == "failed"
        assert await _history(db, tenant) == [("One", user.id)]

    async def test_a_superseded_one_leaves_the_library_as_it_was(
        self, db, tenant, user, step, generate, session_factory
    ):
        await generate(step, _answer("One"))

        async def overtaken(*_args, **_kwargs):
            async with session_factory() as other:
                await other.execute(
                    update(WorkStepSkill)
                    .where(WorkStepSkill.step_id == step["id"])
                    .values(updated_at=WorkStepSkill.updated_at + timedelta(seconds=1))
                )
                await other.commit()
            return _answer("Late")

        assert (await generate(step, overtaken))["status"] == "superseded"
        assert await _history(db, tenant) == [("One", user.id)]

    async def test_a_library_that_cannot_be_written_undoes_it_all(
        self, db, tenant, user, step, generate
    ):
        await generate(step, _answer("One"))
        consume, release = AsyncMock(), AsyncMock()
        write = library.record_generated

        async def breaks(*args, **kwargs):
            await write(*args, **kwargs)
            raise RuntimeError("no library")

        with (
            patch.object(library, "record_generated", new=breaks),
            patch.object(billing_hooks, "consume_action", consume),
            patch.object(billing_hooks, "release_action", release),
        ):
            done = await generate(step, _answer("Two"))
        assert done["status"] == "failed"
        consume.assert_not_awaited()
        release.assert_awaited_once()
        row = await _row(db, step)
        assert (row.status, row.error_code) == ("failed", "service_error")
        assert "# One" in row.content
        assert await _history(db, tenant) == [("One", user.id)]

    async def test_a_new_breakdown_meanwhile_is_waited_for_not_deadlocked(
        self, db, tenant, step, process, generate, session_factory, monkeypatch
    ):
        """The breakdown holds the process, then removes the steps and their
        instructions with them; the worker takes the same rows in that order
        and finds its step gone. Nothing is charged, and the credits held
        for it are free at once."""
        consume, release = AsyncMock(), AsyncMock()
        monkeypatch.setattr(billing_hooks, "consume_action", consume)
        monkeypatch.setattr(billing_hooks, "release_action", release)
        async with session_factory() as other:

            async def replaced(*_args, **_kwargs):
                await other.execute(
                    select(WorkContainer.id)
                    .where(WorkContainer.id == process.id)
                    .with_for_update()
                )
                return _ANSWER

            running = asyncio.create_task(generate(step, replaced))
            finished, _ = await asyncio.wait({running}, timeout=1.5)
            assert not finished
            await other.execute(delete(WorkStep).where(WorkStep.id == step["id"]))
            await other.commit()
        done = await running
        assert done["status"] == "missing"
        assert await _library(db, tenant) == []
        consume.assert_not_awaited()
        _released(release, tenant, done["skill_id"])

    @pytest.mark.parametrize("when", ["queued", "failing", "crashing"])
    async def test_credits_held_for_a_step_that_is_gone_are_free_at_once(
        self, db, tenant, user, step, session_factory, when
    ):
        """The rest of a batch: gone before a worker took it, under a call that
        failed, or under a run that fell before its call."""
        row = await service.start_step_skill(db, tenant.id, step["id"], user_id=user.id)
        skill_id, stamp = row.id, row.updated_at

        async def gone(*_args, **_kwargs):
            async with session_factory() as other:
                await other.execute(delete(WorkStep).where(WorkStep.id == step["id"]))
                await other.commit()
            raise RuntimeError("down")

        if when == "queued":
            with pytest.raises(RuntimeError):
                await gone()
        release = AsyncMock()
        breaks = (
            patch.object(tasks.ai_runtime, "resolve_credentials", new=gone)
            if when == "crashing"
            else patch.object(llm_client, "generate_json", new=gone)
        )
        with breaks, patch.object(billing_hooks, "release_action", release):
            done = await tasks.execute_skill(
                session_factory, skill_id, stamp, tenant_id=tenant.id
            )
        assert done["status"] == ("failed" if when == "crashing" else "missing")
        _released(release, tenant, skill_id)

    def test_the_worker_learns_whose_credits_are_held_from_the_message(self):
        tenant_id, ran = uuid.uuid4(), MagicMock(return_value={})
        args = [str(uuid.uuid4()), datetime.now(UTC).isoformat()]
        with (
            patch.object(tasks, "execute_skill", ran),
            patch.object(tasks, "_run_with_async_session", lambda run: run(None)),
        ):
            for headers in ({"tenant_id": str(tenant_id)}, None):
                tasks.generate_step_skill.apply(args=args, headers=headers).get()
        assert [c.kwargs["tenant_id"] for c in ran.call_args_list] == [tenant_id, None]


class TestOneText:
    async def test_the_link_stays_while_the_next_one_is_written(
        self, db, tenant, user, auth_client, process, step, generate
    ):
        await generate(step)
        [skill] = await _library(db, tenant)
        await service.start_step_skill(db, tenant.id, step["id"], user_id=user.id)
        assert await _link(auth_client, process, step) == str(skill.id)

    async def test_an_edit_in_the_library_is_what_every_place_gives(
        self, db, tenant, auth_client, process, step, generate
    ):
        await generate(step)
        [skill] = await _library(db, tenant)
        await _edit(db, skill, "Edited")
        assert await _places(auth_client, process, step) == {_edited("Edited")}

    async def test_the_name_is_the_librarys(
        self, db, tenant, auth_client, process, step, generate
    ):
        """Two steps whose files the model called the same: the library
        numbers the later one, and the window and the kit's folder say it."""
        twin = await _step(db, tenant, process, ["P1"], title="Bank reconciliation II")
        await generate(twin)
        await generate(step)
        shown = await auth_client.get(f"/api/work/steps/{step['id']}/skill")
        assert shown.json()["skill_name"] == f"{NAME}-2"
        kit = await _kit(auth_client, process)
        for name in (NAME, f"{NAME}-2"):
            assert f"\nname: {name}\n" in kit[f"skills/{name}/SKILL.md"]

    async def test_a_deleted_skill_leaves_the_last_generated_text(
        self, db, tenant, auth_client, process, step, generate
    ):
        await generate(step, _answer("One"))
        [skill] = await _library(db, tenant)
        await _edit(db, skill, "Edited")
        gone = await auth_client.delete(f"/api/bot-skills/{skill.id}")
        assert gone.status_code == 204, gone.text
        [text] = await _places(auth_client, process, step)
        assert "# One" in text
        shown = await auth_client.get(f"/api/work/steps/{step['id']}/skill")
        assert shown.json()["in_library"] is False
        assert await _link(auth_client, process, step) is None

        await generate(step, _answer("Two"))
        _old, new = await _library(db, tenant)
        assert (new.id != skill.id, new.current_version) == (True, 1)
        assert await _link(auth_client, process, step) == str(new.id)

    async def test_a_process_closed_later_does_not_close_the_skill(
        self, db, tenant, auth_client, process, step, generate
    ):
        await self._access(auth_client, process, "company")
        await generate(step)
        await self._access(auth_client, process, "restricted")
        [skill] = await _library(db, tenant)
        assert skill.visibility == "company"

    async def test_a_reader_of_a_closed_process_edits_the_text_in_the_library(
        self, db, tenant, client, auth_client, process, step, generate
    ):
        _, reader, headers = await _person(db, tenant, "employee")
        await self._access(auth_client, process, "restricted", reader)
        await generate(step)
        [skill] = await _library(db, tenant)
        assert await _link(client, process, step, headers) == str(skill.id)
        refused = await client.post(
            f"/api/work/steps/{step['id']}/skill", headers=headers
        )
        assert refused.status_code == 403
        saved = await client.post(
            f"/api/bot-skills/{skill.id}/versions",
            json={"body": _edited("By the reader")},
            headers=headers,
        )
        assert saved.status_code == 200, saved.text
        assert await _places(auth_client, process, step) == {_edited("By the reader")}

    async def test_a_reader_without_the_skill_reads_the_step_and_has_no_link(
        self, db, tenant, client, auth_client, process, step, generate
    ):
        _, reader, headers = await _person(db, tenant, "employee")
        await generate(step)
        await self._access(auth_client, process, "restricted", reader)
        [skill] = await _library(db, tenant)
        await auth_client.put(
            f"/api/bot-skills/{skill.id}/access",
            json={"visibility": "restricted", "rules": []},
        )
        shown = await client.get(f"/api/work/steps/{step['id']}/skill", headers=headers)
        assert "# Bank reconciliation" in shown.json()["content"]
        # The window still says that the next version keeps this one.
        assert shown.json()["in_library"] is True
        assert await _link(client, process, step, headers) is None

    @pytest.mark.parametrize("closed", ["none for the role", "hidden from everyone"])
    async def test_a_reader_the_matrix_closes_bot_skills_to_has_no_link(
        self, db, tenant, client, auth_client, process, step, generate, closed
    ):
        """A link would send the screen to read the account again, on every
        page of every process: the section is not there to open."""
        _, reader, headers = await _person(db, tenant, "employee")
        await self._access(auth_client, process, "restricted", reader)
        await generate(step)
        assert await _link(client, process, step, headers) is not None
        if closed == "none for the role":
            await _save(auth_client, levels={"bot-skills": {"employee": "none"}})
        else:
            await _save(auth_client, hidden={"bot-skills"})
        assert await _link(client, process, step, headers) is None
        shown = await client.get(f"/api/work/steps/{step['id']}/skill", headers=headers)
        assert "# Bank reconciliation" in shown.json()["content"]

    async def test_the_answer_to_generate_is_the_answer_to_read(
        self, db, tenant, auth_client, process, step, generate
    ):
        """The name and the text are the library's while the next version is
        written, not the ones the worker left on the step."""
        await generate(await _step(db, tenant, process, ["P1"], title="First"))
        await generate(step)
        skill = (await _library(db, tenant))[-1]
        await _edit(db, skill, "Edited")
        url = f"/api/work/steps/{step['id']}/skill"
        with patch("app.core.task_enqueue.enqueue_task"):
            started = await auth_client.post(url)
        assert started.status_code == 202, started.text
        got = started.json()
        assert (got["status"], got["in_library"]) == ("generating", True)
        assert got["skill_name"] == f"{NAME}-2"
        assert got["content"] == _edited("Edited")
        assert got == (await auth_client.get(url)).json()

    async def test_run_reports_are_asked_for_once_in_every_place(
        self, db, tenant, user, auth_client, process, step, generate
    ):
        bot = await _agent(db, tenant, user, "extraction", name="Alpha")
        await _put(db, tenant, step, bot)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        await generate(step)
        [skill] = await _library(db, tenant)
        [text] = await _places(auth_client, process, step)
        assert text.count("## " + translate("work_runs.heading", "en")) == 1
        card = await auth_client.get(f"/api/bot-skills/{skill.id}/skill.md")
        assert card.text == text

        # A file taken from here and saved back carries the section already.
        await library.append_version(db, skill, body=text, source="edit", user_id=None)
        await db.commit()
        assert await _places(auth_client, process, step) == {text}

        # An edit that no longer says ``construction: pipeline``: Extraction's
        # results still go out, and the statuses are its own.
        await _edit(db, skill, "Edited")
        [text] = await _places(auth_client, process, step)
        assert "`done`" in text and "`handed_over`" not in text
        assert '"status": "done"' in (await _kit(auth_client, process))["README.md"]

    async def test_a_kit_takes_the_bots_from_the_coverage_it_has_read(
        self, db, tenant, user, auth_client, process, step, generate, monkeypatch
    ):
        bot = await _agent(db, tenant, user, "extraction", name="Alpha")
        await _put(db, tenant, step, bot)
        await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
        await generate(step)
        silent = await _step(db, tenant, process, ["P1"], title="No bot")
        await generate(silent)
        again = AsyncMock(side_effect=coverage.ai_step_bot)
        monkeypatch.setattr(coverage, "ai_step_bot", again)
        kit = await _kit(auth_client, process)
        again.assert_not_awaited()
        heading = "## " + translate("work_runs.heading", "en")
        asked = {str(step["id"]) in text for text in kit.values() if heading in text}
        assert asked == {True}
        files = [text for path, text in kit.items() if path != "README.md"]
        assert sorted(heading in text for text in files) == [False, True]

    async def test_a_changed_role_keeps_the_link_and_nothing_else(
        self, db, tenant, auth_client, process, step, generate
    ):
        await generate(step)
        [skill] = await _library(db, tenant)
        moved = await auth_client.patch(
            f"/api/work/steps/{step['id']}",
            json={"manual_pack_id": str(await _pack_id(db, "drafting"))},
        )
        assert moved.status_code == 200, moved.text
        r = await auth_client.get(f"/api/work/containers/{process.id}/coverage")
        assert r.json()["steps"][0]["skill_status"] == "none"
        assert await _kit(auth_client, process) == {}
        assert await _link(auth_client, process, step) == str(skill.id)

    async def test_an_archived_process_reads_and_generates_nothing(
        self, db, tenant, auth_client, process, step, generate
    ):
        await generate(step)
        [skill] = await _library(db, tenant)
        await service.update_container(
            db, tenant.id, process.id, ContainerUpdate(status="archived")
        )
        [text] = await _places(auth_client, process, step)
        assert "# Bank reconciliation" in text
        assert await _link(auth_client, process, step) == str(skill.id)
        refused = await auth_client.post(f"/api/work/steps/{step['id']}/skill")
        assert refused.status_code == 409

    async def test_a_step_of_a_new_breakdown_goes_on_with_the_history(
        self, db, tenant, auth_client, process, step, generate
    ):
        await generate(step, _answer("One"))
        await db.execute(delete(WorkStep).where(WorkStep.id == step["id"]))
        await db.commit()
        again = await _step(db, tenant, process, ["P1"], title="Bank reconciliation")
        [skill] = await _library(db, tenant)
        assert (skill.step_id, skill.deleted_at) == (None, None)
        assert await _kit(auth_client, process) == {}
        assert await _link(auth_client, process, again) is None

        await generate(again, _answer("Two"))
        [skill] = await _library(db, tenant)
        assert (skill.step_id, skill.current_version) == (again["id"], 2)

    async def _access(self, client, process, visibility, *people):
        r = await client.put(
            f"/api/work/containers/{process.id}/access",
            json={
                "visibility": visibility,
                "rules": [{"employee_id": str(p.id)} for p in people],
            },
        )
        assert r.status_code == 200, r.text


def test_a_row_served_without_the_skills_has_no_link():
    """``GET .../gaps`` answers with its own rows; only the coverage names
    the skill, and it asks for the reader's."""
    row = {"candidates": [], "executors": [], "human": None, "human_backup": False}
    served = coverage.redact_people(
        {"steps": [{**row, "step_id": uuid.uuid4()}]}, visible=None
    )
    assert served["steps"][0]["bot_skill_id"] is None
