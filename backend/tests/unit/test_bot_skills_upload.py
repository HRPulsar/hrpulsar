"""HRP-1362: a person's own ``SKILL.md`` in the library - the upload, the
edit and Make current: what a file has to be, whose skill it becomes and
what the history keeps."""

from __future__ import annotations

import asyncio
import io
import time
import tracemalloc
import uuid
import zipfile
from datetime import UTC, datetime

import pytest
from app.config import settings
from app.core.errors import AppError
from app.core.i18n import catalog_locales
from app.modules.bot_skills import access, router, service, upload
from app.modules.bot_skills.models import BotSkill, BotSkillVersion
from app.modules.work import runs_service
from app.modules.work.access import Actor
from sqlalchemy import func, select

from tests.unit.test_bot_skills_router import (
    FORBIDDEN,
    NOT_FOUND,
    URL,
    _process,
    _said,
    _skill,
)
from tests.unit.test_bot_skills_service import _blocked, _history
from tests.unit.test_work_access import _person

INVALID = (422, "bot_skill_yaml_invalid")
NO_NAME = (422, "bot_skill_name_missing")
BAD_NAME = (422, "bot_skill_name_invalid")
NOT_TEXT = (422, "bot_skill_not_text")
TOO_LARGE = (413, "bot_skill_too_large")
BAD_ZIP = (422, "bot_skill_zip_invalid")


def _md(name="pull", text="Do the work.", more="") -> str:
    return f"---\nname: {name}\n{more}---\n\n# The title\n\n{text}\n"


def _zip(files: dict[str, str | bytes], method=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return out.getvalue()


async def _upload(client, content, *, filename="SKILL.md", headers=None, skill=None):
    if isinstance(content, str):
        content = content.encode()
    return await client.post(
        f"{URL}/upload",
        # What the client says about the type is not looked at.
        files={"file": (filename, content, "image/png")},
        data={"skill_id": str(skill.id)} if skill else {},
        headers=headers,
    )


async def _edit(client, skill, body, headers=None):
    return await client.post(
        f"{URL}/{skill.id}/versions", json={"body": body}, headers=headers
    )


async def _restore(client, skill, number, headers=None):
    return await client.post(
        f"{URL}/{skill.id}/versions/{number}/restore", headers=headers
    )


async def _bodies(db, skill_id) -> list[tuple[int, str, str]]:
    rows = await db.execute(
        select(BotSkillVersion.version, BotSkillVersion.body, BotSkillVersion.source)
        .where(BotSkillVersion.skill_id == skill_id)
        .order_by(BotSkillVersion.version)
    )
    return [tuple(row) for row in rows]


async def _count(db, tenant) -> int:
    """The versions of the tenant: the tests share one database."""
    return await db.scalar(
        select(func.count(BotSkillVersion.id)).where(
            BotSkillVersion.tenant_id == tenant.id
        )
    )


def _refusal(call, *args) -> tuple[int, str]:
    with pytest.raises(AppError) as refused:
        call(*args)
    return refused.value.status_code, refused.value.code


def _actor(user, tenant, *roles) -> Actor:
    return Actor(
        user_id=user.id,
        tenant_id=tenant.id,
        manage=False,
        role_codes=roles or ("employee",),
        employee_id=None,
        position_id=None,
    )


class TestWhoseSkillAFileBecomes:
    async def test_a_new_name_is_a_new_skill_of_the_person(self, client, db, tenant):
        user, _, headers = await _person(db, tenant, "employee")
        r = await _upload(client, _md(), headers=headers)
        assert r.status_code == 200, r.text
        got = r.json()
        assert (got["created"], got["version"], got["ignored_files"]) == (True, 1, 0)
        card = (await client.get(f"{URL}/{got['id']}", headers=headers)).json()
        assert {key: got[key] for key in card} == card
        assert (card["name"], card["title"], card["source"]) == (
            "pull",
            "The title",
            "upload",
        )
        assert (card["visibility"], card["my_access"]) == ("restricted", "owner")
        assert card["owner"]["user_id"] == str(user.id)
        assert (card["process_id"], card["step_id"]) == (None, None)
        skill = await db.get(BotSkill, uuid.UUID(got["id"]))
        assert await _history(db, skill) == [(1, _md(), "upload", user.id)]

    @pytest.mark.parametrize("by", ["name", "id"])
    @pytest.mark.parametrize("who", ["admin", "owner", "rule"])
    async def test_who_edits_the_skill_adds_a_version(
        self, client, db, tenant, by, who
    ):
        user, _, headers = await _person(
            db, tenant, {"admin": "admin", "owner": "employee"}.get(who, "recruiter")
        )
        skill = await _skill(
            db,
            tenant,
            "pull",
            title="A step",
            source="coverage",
            owner_id=user.id if who == "owner" else None,
            rule={"role_code": "recruiter"} if who == "rule" else None,
        )
        r = await _upload(
            client, _md(), headers=headers, skill=skill if by == "id" else None
        )
        assert r.status_code == 200, r.text
        got = r.json()
        assert (got["id"], got["created"], got["version"]) == (str(skill.id), False, 2)
        assert got["current_version"] == 2
        # The skill is still Coverage's, and called after its step.
        assert (got["source"], got["title"]) == ("coverage", "A step")
        assert (await _history(db, skill))[1:] == [(2, _md(), "upload", user.id)]

    async def test_a_reader_writes_nothing(self, client, db, tenant):
        _, _, headers = await _person(db, tenant, "employee")
        skill = await _skill(
            db, tenant, "pull", visibility="company", bodies=("One", "Two")
        )
        for r in (
            await _upload(client, _md(), headers=headers),
            await _upload(client, _md(), headers=headers, skill=skill),
            # The right comes before the file.
            await _upload(client, "x", headers=headers, skill=skill),
            await _edit(client, skill, _md(), headers),
            await _restore(client, skill, 1, headers),
        ):
            assert _said(r) == FORBIDDEN
        assert await _count(db, tenant) == 2

    async def test_a_hidden_name_is_taken_and_nothing_more_is_said(
        self, client, db, tenant
    ):
        owner, _, _ = await _person(db, tenant, "manager")
        _, _, headers = await _person(db, tenant, "employee")
        hidden = await _skill(db, tenant, "pull", owner_id=owner.id)
        r = await _upload(client, _md(), headers=headers)
        assert _said(r) == (409, "bot_skill_name_taken")
        assert set(r.json()) == {"detail", "code"}
        assert str(hidden.id) not in r.text and "Manager" not in r.text
        r = await _upload(client, _md(), headers=headers, skill=hidden)
        assert _said(r) == NOT_FOUND
        assert await _count(db, tenant) == 1

    async def test_the_name_of_a_deleted_skill_is_free(self, auth_client, db, tenant):
        deleted = await _skill(db, tenant, "pull")
        deleted.deleted_at = datetime.now(UTC)
        await db.commit()
        got = (await _upload(auth_client, _md())).json()
        assert (got["created"], got["version"]) == (True, 1)
        assert got["id"] != str(deleted.id)

    async def test_another_name_is_another_skill(self, auth_client, db, tenant):
        skill = await _skill(db, tenant, "pull")
        for r in (
            await _upload(auth_client, _md("push"), skill=skill),
            await _edit(auth_client, skill, _md("push")),
        ):
            assert _said(r) == (422, "bot_skill_name_mismatch")
            assert '"push"' in r.json()["detail"] and '"pull"' in r.json()["detail"]
        assert await _count(db, tenant) == 1


class TestTheText:
    @pytest.mark.parametrize(
        ("text", "refusal"),
        [
            ("", NO_NAME),
            ("# Only text\n", NO_NAME),
            ("---\nname: pull\n", NO_NAME),  # the block never ends
            ("---\n---\n", NO_NAME),
            ("---\ndescription: x\n---\n", NO_NAME),
            ("---\nmeta:\n  name: pull\n---\n", NO_NAME),
            ("---\n- name\n---\n", NO_NAME),
            ("---\nname:\n---\n", NO_NAME),
            ('---\nname: "  "\n---\n', NO_NAME),
            ("---\nname: 2024\n---\n", BAD_NAME),
            ("---\nname: on\n---\n", BAD_NAME),
            ("---\nname: [pull]\n---\n", BAD_NAME),
            ("---\nname: {a: b}\n---\n", BAD_NAME),
            ("---\nname: !!str [pull]\n---\n", BAD_NAME),
            ("---\nname: !!str {a: b}\n---\n", BAD_NAME),
            (_md("a" * 101), BAD_NAME),
            # On the screen each is ``pull``.
            (_md('"pull "'), BAD_NAME),
            (_md('" pull"'), BAD_NAME),
            (_md("pu\u200bll"), BAD_NAME),
            ('---\nname: "a\\nb"\n---\n', BAD_NAME),
            ("---\nname: |\n  a\n  b\n---\n", BAD_NAME),
            # Spelled by an escape: the file has neither, the column would.
            ('---\nname: "a\\0b"\n---\n', BAD_NAME),
            ('---\nname: "a\\ud800b"\n---\n', BAD_NAME),
            ("---\nname: [pull\n---\n", INVALID),
            ("---\nname: a: b\n---\n", INVALID),
            (f"---\nname: pull\nx: {'[' * 8000}\n---\n", INVALID),
            (_md(more=f"x: {'y' * upload.FRONTMATTER_MAX}\n"), INVALID),
            (_md(text="a\0b"), NOT_TEXT),
        ],
    )
    async def test_refused_the_same_in_a_file_and_in_an_edit(
        self, auth_client, db, tenant, text, refusal
    ):
        skill = await _skill(db, tenant, "pull")
        assert _said(await _upload(auth_client, text)) == refusal
        assert _said(await _edit(auth_client, skill, text)) == refusal
        assert await _count(db, tenant) == 1

    async def test_the_reason_a_file_has_no_name(self, auth_client):
        r = await _upload(auth_client, "# Only text\n")
        assert r.json()["detail"] == "File has no YAML field name"

    async def test_not_utf_8(self, auth_client, db, tenant):
        for content in (_md().encode("utf-16"), _md(text="Prüfen").encode("latin-1")):
            assert _said(await _upload(auth_client, content)) == NOT_TEXT
        # JSON spells half of a surrogate pair, UTF-8 cannot.
        assert _refusal(upload.parse, _md(text="\ud800")) == NOT_TEXT
        skill = await _skill(db, tenant, "pull")
        r = await auth_client.post(
            f"{URL}/{skill.id}/versions",
            content=rb'{"body": "---\nname: pull\n---\n\ud800"}',
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 422, r.text

    @pytest.mark.parametrize(
        "name", ["a" * 100, "Pull requests", "Prüfung", '"2024"', "a#b"]
    )
    def test_any_line_of_text_is_a_name(self, name):
        assert upload.parse(_md(name)).name == name.strip('"')

    async def test_the_mark_goes_and_the_line_ends_stay(self, auth_client, db):
        text = _md(text="Prüfen").replace("\n", "\r\n")
        got = (await _upload(auth_client, "\ufeff" + text)).json()
        assert (got["name"], got["title"]) == ("pull", "The title")
        assert await _bodies(db, uuid.UUID(got["id"])) == [(1, text, "upload")]

    def test_the_block_is_never_built(self):
        """Nested merge keys: each level is nine times the last, 9^12 in all."""
        levels = "".join(
            f"a{i}: &a{i} {{<<: [{', '.join([f'*a{i - 1}'] * 9)}]}}\n"
            for i in range(1, 13)
        )
        started = time.monotonic()
        assert upload.parse(_md(more="a0: &a0 {x: 1}\n" + levels)).name == "pull"
        assert time.monotonic() - started < 5
        # A field nobody asks about does not have to be built either.
        assert upload.parse(_md(more="due: 2024-13-45\n")).name == "pull"

    @pytest.mark.parametrize("bracket", ["[", "{", "- ", "? "])
    def test_deep_nesting_is_refused_at_once(self, bracket):
        room = upload.FRONTMATTER_MAX - 100
        text = f"---\nname: pull\nx:\n  {bracket * (room // len(bracket))}\n---\n"
        started = time.monotonic()
        assert _refusal(upload.parse, text) == INVALID
        assert time.monotonic() - started < 1

    def test_the_depth_a_field_may_have(self):
        def nested(depth: int) -> str:
            return _md(more=f"x: {'[' * depth}{']' * depth}\n")

        assert upload.parse(nested(upload.FLOW_MAX)).name == "pull"
        assert _refusal(upload.parse, nested(upload.FLOW_MAX + 1)) == INVALID

    @pytest.mark.parametrize("ends", ["\n", "\r\n"])
    @pytest.mark.parametrize(
        ("before", "first", "last"),
        [("", "---  ", "---"), ("", "---\t", "--- \t"), ("\n \t\n\n", "--- ", "--- ")],
    )
    def test_blanks_around_the_marks(self, before, first, last, ends):
        text = f"{before}{first}\nname: pull\n{last}\n# Real\n".replace("\n", ends)
        file = upload.parse(text)
        assert (file.name, file.body) == ("pull", text)
        assert upload.title_of(text, file.name) == "Real"

    @pytest.mark.parametrize(
        ("text", "title"),
        [
            ("# One\n# Two\n", "One"),
            ("text\n\n  #  Spaced  ##  \n", "Spaced"),
            ("# C#\n", "C#"),
            ("## Second level\n#hashtag\n#\n", "pull"),
            ("```sh\n# a comment\n```\n# Real\n", "Real"),
            ("~~~~\n```\n~~~\n# a comment\n~~~~\n# Real\n", "Real"),
            ("```inline``` code\n# Real\n", "Real"),
            ("```\n# never closed\n", "pull"),
            ("", "pull"),
            ("# " + "a" * 400 + "\n", "a" * 300),
        ],
    )
    def test_the_title(self, text, title):
        body = f"---\n# a YAML comment\nname: pull\n---\n{text}"
        assert upload.title_of(body, "pull") == title
        assert upload.title_of(body.replace("\n", "\r\n"), "pull") == title


class TestSizes:
    def _of(self, size: int) -> str:
        return _md(text="ü" * 10).ljust(size - 10, "x")

    async def test_the_text_up_to_256_kb(self, auth_client, db, tenant):
        fits = self._of(upload.BODY_MAX)
        assert len(fits.encode()) == upload.BODY_MAX
        r = await _upload(auth_client, fits)
        assert r.status_code == 200, r.text
        skill = await db.get(BotSkill, uuid.UUID(r.json()["id"]))
        for r in (
            await _upload(auth_client, fits + "x"),
            await _upload(auth_client, fits * 4),
            await _upload(
                auth_client, _zip({"SKILL.md": fits + "x"}), filename="a.zip"
            ),
            await _edit(auth_client, skill, fits + "x"),
        ):
            assert _said(r) == TOO_LARGE
        assert await _count(db, tenant) == 1

    async def test_the_archive_up_to_5_mb(self, auth_client):
        r = await _upload(auth_client, b"x" * (upload.ZIP_MAX + 1), filename="a.zip")
        assert _said(r) == (413, "upload_file_too_large")
        assert "5 MB" in r.json()["detail"]

    async def test_the_request_up_to_the_common_limit(
        self, auth_client, db, tenant, monkeypatch
    ):
        skill = await _skill(db, tenant, "pull")
        monkeypatch.setattr(settings, "max_upload_mb", 0)  # the framing is left
        for r in (
            await _upload(auth_client, "x" * 100_000),
            await _edit(auth_client, skill, "x" * 100_000),
        ):
            assert _said(r) == (413, "upload_file_too_large")

    def test_an_archive_is_read_no_further_than_the_limit(self):
        bomb = bytearray(_zip({"SKILL.md": b"\0" * 50_000_000}))
        tracemalloc.start()
        try:
            assert _refusal(upload.text_of, "a.zip", bytes(bomb)) == TOO_LARGE
            assert tracemalloc.get_traced_memory()[1] < 5_000_000
        finally:
            tracemalloc.stop()
        # The size it declares is a lie: ten bytes, in the directory's entry.
        entry = bomb.rindex(b"PK\x01\x02")
        bomb[entry + 24 : entry + 28] = (10).to_bytes(4, "little")
        assert _refusal(upload.text_of, "a.zip", bytes(bomb)) == BAD_ZIP

    @pytest.mark.parametrize(
        "method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, zipfile.ZIP_ZSTANDARD]
    )
    def test_only_the_usual_compression(self, method):
        """The rest unpack with no limit on the older patches of 3.14."""
        files = {"SKILL.md": _md()}
        assert _refusal(upload.text_of, "a.zip", _zip(files, method)) == BAD_ZIP
        for usual in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            assert upload.text_of("a.zip", _zip(files, usual)) == (_md(), 0)


class TestTheFile:
    @pytest.mark.parametrize(
        "filename", ["SKILL.txt", "SKILL", "md", "a.md.exe", "a.tar.gz"]
    )
    async def test_only_md_and_zip(self, auth_client, filename):
        r = await _upload(auth_client, _md(), filename=filename)
        assert _said(r) == (415, "bot_skill_file_type")

    async def test_the_extension_in_any_case(self, auth_client):
        assert (await _upload(auth_client, _md(), filename="a.MD")).status_code == 200
        r = await _upload(auth_client, _zip({"skill.md": _md("zip")}), filename="A.ZIP")
        assert r.status_code == 200, r.text

    @pytest.mark.parametrize(
        ("path", "others"),
        [
            ("SKILL.md", ()),
            ("skill.MD", ("README.md", "scripts/run.py")),
            ("pull/Skill.md", ("pull/run.py", "__MACOSX/pull/SKILL.md")),
            ("pull\\SKILL.md", ("pull\\run.py",)),
            ("../../etc/SKILL.md", ("MY-SKILL.md",)),
        ],
    )
    async def test_the_one_skill_of_an_archive(self, auth_client, db, path, others):
        files = {"empty/": "", **dict.fromkeys(others, "x"), path: _md()}
        r = await _upload(auth_client, _zip(files), filename="pull.zip")
        assert r.status_code == 200, r.text
        got = r.json()
        assert got["ignored_files"] == len([o for o in others if "__MACOSX" not in o])
        assert await _bodies(db, uuid.UUID(got["id"])) == [(1, _md(), "upload")]

    async def test_an_archive_with_no_skill_or_several(self, auth_client, db, tenant):
        for files, code in (
            ({}, "bot_skill_zip_no_skill"),
            ({"README.md": _md()}, "bot_skill_zip_no_skill"),
            ({"SKILL.md/": ""}, "bot_skill_zip_no_skill"),
            ({"a/SKILL.md": _md(), "b/skill.md": _md()}, "bot_skill_zip_many"),
        ):
            r = await _upload(auth_client, _zip(files), filename="a.zip")
            assert _said(r) == (422, code)
        assert await _count(db, tenant) == 0

    async def test_a_broken_stream(self, auth_client):
        good = _zip({"SKILL.md": _md(text="work " * 500)})
        start = 30 + len("SKILL.md")
        bad = good[:start] + b"\xff" * 40 + good[start + 40 :]
        r = await _upload(auth_client, bad, filename="a.zip")
        assert _said(r) == BAD_ZIP

    @pytest.mark.parametrize("what", ["garbage", "empty", "cut", "locked", "method"])
    async def test_an_archive_that_does_not_open(self, auth_client, what):
        good = _zip({"SKILL.md": _md()})
        entry = good.rindex(b"PK\x01\x02")

        def patched(offset: int, value: int) -> bytes:
            """The field in the file's own header and in the directory's."""
            out = bytearray(good)
            for at in (offset, entry + offset + 2):
                out[at : at + 2] = value.to_bytes(2, "little")
            return bytes(out)

        content = {
            "garbage": b"not a zip",
            "empty": b"",
            "cut": good[: len(good) // 2],
            "locked": patched(6, 1),  # the flag of a password
            "method": patched(8, 77),
        }[what]
        r = await _upload(auth_client, content, filename="a.zip")
        assert _said(r) == BAD_ZIP


class TestTheReportSection:
    @pytest.mark.parametrize("locale", catalog_locales())
    @pytest.mark.parametrize("construction", ["pipeline", "acceptance"])
    @pytest.mark.parametrize("ends", ["as is", "Windows", "a mixture"])
    def test_what_a_download_added_is_taken_off(self, locale, construction, ends):
        text = _md(more=f"construction: {construction}\n")
        if ends == "a mixture":  # stored with Windows' ends, the section is not
            text = text.replace("\n", "\r\n")
        file = text + runs_service.report_section(uuid.uuid4(), construction, locale)
        if ends == "Windows":
            text, file = (x.replace("\n", "\r\n") for x in (text, file))
        assert upload.parse(file).body == text
        # A file edited on another system: all the ends are the same again.
        lf = file.replace("\r\n", "\n")
        assert upload.parse(lf).body == text.replace("\r\n", "\n")

    def test_a_section_somebody_changed_is_theirs(self):
        section = runs_service.report_section(uuid.uuid4(), "acceptance", "en")
        for file in (
            _md() + section + "More.\n",
            _md() + section.replace("counts only", "everything"),
            _md() + "\n## Report each run\n\nBy mail.\n",
        ):
            assert upload.parse(file).body == file
        # Only the last one is the download's.
        own = _md() + "\n## Report each run\n\nBy mail.\n"
        assert upload.parse(own + section).body == own

    def test_the_section_does_not_count_as_text(self):
        full = _md().ljust(upload.BODY_MAX, "x")
        file = full + runs_service.report_section(uuid.uuid4(), "acceptance", "en")
        assert upload.parse(upload.text_of("a.md", file.encode())[0]).body == full

    async def test_a_download_comes_back_without_it(
        self, auth_client, db, tenant, monkeypatch
    ):
        """The bot has no key by now: nothing about the step is asked."""
        _, step = await _process(db, tenant)
        skill = await _skill(
            db, tenant, "pull", source="coverage", step_id=step.id, bodies=(_md(),)
        )
        section = runs_service.report_section(step.id, "acceptance", "en")

        async def handed_out(db, tenant_id, step_id, body):
            return body + section

        with monkeypatch.context() as patch:
            patch.setattr(service, "handed_out", handed_out)
            file = (await auth_client.get(f"{URL}/{skill.id}/skill.md")).text
        assert file.endswith(section)
        assert (await _upload(auth_client, file)).status_code == 200
        assert (await _edit(auth_client, skill, file)).status_code == 200
        assert await _bodies(db, skill.id) == [
            (1, _md(), "upload"),
            (2, _md(), "upload"),
            (3, _md(), "edit"),
        ]


class TestTheHistory:
    async def test_an_edit_and_make_current(self, auth_client, db, tenant, user):
        first = (await _upload(auth_client, _md())).json()
        skill = await db.get(BotSkill, uuid.UUID(first["id"]))
        second = _md().replace("The title", "New title")
        r = await _edit(auth_client, skill, second)
        assert r.status_code == 200, r.text
        assert (r.json()["current_version"], r.json()["title"]) == (2, "New title")
        r = await _restore(auth_client, skill, 1)
        assert r.status_code == 200, r.text
        # The title is the text's, and goes back with it.
        assert (r.json()["current_version"], r.json()["title"]) == (3, "The title")
        assert await _history(db, skill) == [
            (1, _md(), "upload", user.id),
            (2, second, "edit", user.id),
            (3, _md(), "restore", user.id),
        ]

    async def test_a_generated_skill_keeps_the_title_of_its_step(
        self, auth_client, db, tenant
    ):
        skill = await _skill(
            db, tenant, "pull", title="A step", source="coverage", bodies=(_md(),)
        )
        for r in (
            await _edit(auth_client, skill, _md()),
            await _restore(auth_client, skill, 1),
        ):
            assert (r.status_code, r.json()["title"]) == (200, "A step")

    async def test_the_same_text_is_still_a_version(self, auth_client, db, tenant):
        skill = await _skill(db, tenant, "pull", bodies=(_md(),))
        assert (await _upload(auth_client, _md())).json()["version"] == 2
        assert (await _edit(auth_client, skill, _md())).json()["current_version"] == 3

    async def test_only_an_old_version_is_made_current(self, auth_client, db, tenant):
        skill = await _skill(db, tenant, "pull", bodies=("One", "Two"))
        r = await _restore(auth_client, skill, 2)
        assert _said(r) == (409, "bot_skill_version_is_current")
        assert _said(await _restore(auth_client, skill, 3)) == NOT_FOUND
        assert (await _restore(auth_client, skill, 0)).status_code == 422
        assert await _count(db, tenant) == 2


class TestTwoAtOnce:
    async def _write(self, session, actor, skill, what):
        if what == "restore":
            return await service.restore_version(session, actor, skill.id, 1)
        file = upload.parse(_md())
        if what == "upload by name":
            return await service.upload_skill(session, actor, file)
        return await service.write_version(
            session, actor, skill.id, file, source="edit"
        )

    @pytest.mark.parametrize("what", ["edit", "restore", "upload by name"])
    @pytest.mark.parametrize("visibility", ["restricted", "company"])
    async def test_a_right_taken_meanwhile_writes_nothing(
        self, db, tenant, session_factory, visibility, what
    ):
        """The admin names another owner while the version waits for the row."""
        was, _, _ = await _person(db, tenant, "employee")
        heir, _, _ = await _person(db, tenant, "employee")
        skill = await _skill(
            db,
            tenant,
            "pull",
            owner_id=was.id,
            visibility=visibility,
            bodies=("One", "Two"),
        )
        actor = _actor(was, tenant)
        async with session_factory() as other:
            # As the guard of the route left it: read, and theirs.
            assert await access.edit_skill(
                await access.read_skill(skill.id, other, actor), other, actor
            )
            skill.owner_id = heir.id
            await db.flush()  # the admin holds the row
            waiting = asyncio.create_task(self._write(other, actor, skill, what))
            await _blocked(waiting)
            await db.commit()
            with pytest.raises(AppError) as refused:
                await waiting
        hidden = (
            (409, "bot_skill_name_taken") if what == "upload by name" else NOT_FOUND
        )
        assert (refused.value.status_code, refused.value.code) == (
            hidden if visibility == "restricted" else FORBIDDEN
        )
        assert await _count(db, tenant) == 2

    @pytest.mark.parametrize("what", ["edit", "restore", "upload by name"])
    async def test_a_skill_deleted_meanwhile(
        self, db, tenant, user, session_factory, what
    ):
        """An edit has nothing to change any more; a file starts a new skill."""
        skill = await _skill(db, tenant, "pull", bodies=("One", "Two"))
        async with session_factory() as other:
            skill.deleted_at = datetime.now(UTC)
            await db.flush()  # the deletion holds the row
            waiting = asyncio.create_task(
                self._write(other, _actor(user, tenant, "admin"), skill, what)
            )
            await _blocked(waiting)
            await db.commit()
            if what == "upload by name":
                skill_id, *rest = await waiting
                assert skill_id != skill.id and rest == [1, True]
            else:
                with pytest.raises(AppError) as refused:
                    await waiting
                assert (refused.value.status_code, refused.value.code) == NOT_FOUND
        assert len(await _bodies(db, skill.id)) == 2

    async def test_two_edits_are_two_versions(self, db, tenant, user, session_factory):
        skill = await _skill(db, tenant, "pull", bodies=(_md(),))
        actor = _actor(user, tenant, "admin")

        async def edit(text):
            async with session_factory() as session:
                file = upload.parse(_md(text=text))
                return await service.write_version(
                    session, actor, skill.id, file, source="edit"
                )

        assert sorted(await asyncio.gather(edit("One"), edit("Two"))) == [2, 3]
        written = {body for _, body, _ in await _bodies(db, skill.id)}
        assert written == {_md(), _md(text="One"), _md(text="Two")}

    @pytest.mark.parametrize("second", ["the same person", "a stranger"])
    async def test_two_files_of_one_new_name(self, db, tenant, session_factory, second):
        one, _, _ = await _person(db, tenant, "employee")
        two, _, _ = await _person(db, tenant, "employee")
        file = upload.parse(_md())
        async with session_factory() as first, session_factory() as other:
            await service.lock_names(first, tenant.id)
            waiting = asyncio.create_task(
                service.upload_skill(
                    other,
                    _actor(one if second == "the same person" else two, tenant),
                    file,
                )
            )
            await _blocked(waiting)
            skill_id, *rest = await service.upload_skill(
                first, _actor(one, tenant), file
            )
            assert rest == [1, True]
            if second == "the same person":
                assert await waiting == (skill_id, 2, False)
            else:
                with pytest.raises(AppError) as refused:
                    await waiting
                assert refused.value.code == "bot_skill_name_taken"


class TestTheWriteLimit:
    """A version is never deleted on its own and costs nothing: a loop would
    fill the database."""

    async def test_one_budget_per_person_for_the_three_writes(self, client, db, tenant):
        allowed = int(router.WRITE_LIMIT.split("/")[0])
        _, _, headers = await _person(db, tenant, "admin")
        _, _, other = await _person(db, tenant, "admin")
        skill = await _skill(db, tenant, "pull", bodies=("One",))

        async def write(number, who=headers):
            if number % 3 == 0:
                return await _upload(client, _md(), headers=who)
            if number % 3 == 1:
                return await _edit(client, skill, _md(), who)
            return await _restore(client, skill, 1, who)

        router.limiter.reset()
        try:
            for number in range(allowed):
                r = await write(number)
                assert r.status_code == 200, r.text
            before = await _count(db, tenant)
            for number in range(3):
                assert (await write(number)).status_code == 429
            assert await _count(db, tenant) == before
            # Reading goes on, and a colleague has a budget of their own.
            assert (await client.get(URL, headers=headers)).status_code == 200
            assert (await write(1, other)).status_code == 200
        finally:
            router.limiter.reset()
