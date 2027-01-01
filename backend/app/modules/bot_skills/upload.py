"""What a person's own ``SKILL.md`` has to be (HRP-1362): the text out of a
``.md`` or a zip, and the name and the title out of the text. No database
here.

Nothing the client says about the file is believed but its extension: a zip
is read in memory up to a limit, whatever size it declares, and no path in it
is ever used.

English only: this file reaches the public tree.
"""

from __future__ import annotations

import io
import re
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass

import yaml

from app.core.errors import AppError
from app.core.i18n import catalog_locales, translate
from app.modules.bot_skills.models import NAME_MAX, TITLE_MAX

BODY_MAX = 256 * 1024
ZIP_MAX_MB = 5
ZIP_MAX = ZIP_MAX_MB * 1024 * 1024
FRONTMATTER_MAX = 16 * 1024
FLOW_MAX = 64
# A file downloaded here carries "Report each run" on top of its text.
_RAW_MAX = BODY_MAX + 8 * 1024

# Blank lines before the block and spaces after its marks are let through: a
# person sees the field. The group is the YAML between the marks.
FRONTMATTER = re.compile(
    r"\A(?:[ \t]*\r?\n)*---[ \t]*\r?\n((?:.*?\n)??)---[ \t]*\r?(?:\n|\Z)", re.DOTALL
)
_STEP_ID = re.compile(r"^- `step_id`: `([0-9a-f-]{36})`$", re.MULTILINE)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_HEADING = re.compile(r" {0,3}#[ \t]+(.*)")


class _Loader(yaml.SafeLoader):
    """No real field nests this deep, and the scanner's time grows with the
    square of the open brackets: 16 KB of them take seconds."""

    def fetch_flow_collection_start(self, TokenClass: type) -> None:
        if self.flow_level >= FLOW_MAX:
            raise yaml.YAMLError("nested too deep")
        super().fetch_flow_collection_start(TokenClass)


@dataclass(frozen=True)
class SkillFile:
    """A text the library takes: checked, without the report section."""

    name: str
    body: str


def read_file(filename: str | None, data: bytes) -> tuple[SkillFile, int]:
    text, ignored = text_of(filename, data)
    return parse(text), ignored


def text_of(filename: str | None, data: bytes) -> tuple[str, int]:
    """The text of an uploaded file, and how many other files of the archive
    were left out. ``data`` may be cut one byte past ``ZIP_MAX``."""
    name = (filename or "").lower()
    ignored = 0
    if name.endswith(".zip"):
        data, ignored = _from_zip(data)
    elif not name.endswith(".md"):
        raise AppError("bot_skill_file_type", 415)
    if len(data) > _RAW_MAX:
        raise AppError("bot_skill_too_large", 413)
    try:
        return data.decode("utf-8"), ignored
    except UnicodeDecodeError:
        raise AppError("bot_skill_not_text", 422) from None


def _from_zip(data: bytes) -> tuple[bytes, int]:
    if len(data) > ZIP_MAX:
        raise AppError("upload_file_too_large", 413, max_mb=ZIP_MAX_MB)
    # Whatever a broken, an encrypted or an oddly compressed archive raises:
    # every codec has errors of its own.
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        files = [
            info
            for info in archive.infolist()
            if not info.is_dir() and not info.filename.startswith("__MACOSX/")
        ]
    except Exception:  # noqa: BLE001
        raise AppError("bot_skill_zip_invalid", 422) from None
    found = [
        info
        for info in files
        # Some Windows tools write the backslash.
        if re.split(r"[/\\]", info.filename)[-1].lower() == "skill.md"
    ]
    if not found:
        raise AppError("bot_skill_zip_no_skill", 422)
    if len(found) > 1:
        raise AppError("bot_skill_zip_many", 422)
    # Every zip tool writes one of the two. The limit of ``read`` below holds
    # the memory of the others only on the latest patches of Python 3.14:
    # before, 451 bytes of bz2 unpacked to 400 MB.
    if found[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise AppError("bot_skill_zip_invalid", 422)
    try:
        with archive.open(found[0]) as file:
            return file.read(_RAW_MAX + 1), len(files) - 1
    except Exception:  # noqa: BLE001
        raise AppError("bot_skill_zip_invalid", 422) from None


def parse(text: str) -> SkillFile:
    """``text`` as the library stores it: no byte order mark, no report
    section, every other character as it was."""
    body = without_report_section(text.removeprefix("\ufeff"))
    try:
        size = len(body.encode())
    except UnicodeEncodeError:  # half of a surrogate pair, from JSON
        raise AppError("bot_skill_not_text", 422) from None
    if size > BODY_MAX:
        raise AppError("bot_skill_too_large", 413)
    if "\0" in body:
        raise AppError("bot_skill_not_text", 422)
    return SkillFile(name=_name(body), body=body)


def _name(body: str) -> str:
    block = FRONTMATTER.match(body)
    if block is None:
        raise AppError("bot_skill_name_missing", 422)
    if len(block.group().encode()) > FRONTMATTER_MAX:
        raise AppError("bot_skill_yaml_invalid", 422)
    # The tree, not ``safe_load``: that one builds every other field too, and
    # a few hundred bytes of nested merge keys (``<<``) take all the memory.
    try:
        root = yaml.compose(block[1], Loader=_Loader)
    except yaml.YAMLError, RecursionError, ValueError:
        raise AppError("bot_skill_yaml_invalid", 422) from None
    found = None
    if isinstance(root, yaml.MappingNode):
        for key, value in root.value:
            if key.value == "name":  # of two, the last, as YAML reads it
                found = value
    if found is None or (
        isinstance(found, yaml.ScalarNode) and not found.value.strip()
    ):
        raise AppError("bot_skill_name_missing", 422)
    name = found.value
    # An escape in quotes spells characters the file itself does not have; an
    # invisible one or a space at an end makes a second skill that looks the
    # same as the first.
    if (
        not isinstance(found, yaml.ScalarNode)
        or found.tag != "tag:yaml.org,2002:str"
        or len(name) > NAME_MAX
        or name != name.strip()
        or any(
            unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp")
            for char in name
        )
    ):
        raise AppError("bot_skill_name_invalid", 422)
    return name


def title_of(body: str, name: str) -> str:
    """What to call a skill no step names: the first ``# heading``
    outside the frontmatter and the code blocks, or ``name``."""
    block = FRONTMATTER.match(body)
    fence = ""
    for line in re.split(r"\r?\n", body[block.end() :] if block else body):
        if mark := _FENCE.fullmatch(line):
            run, rest = mark.groups()
            if not fence:
                # A backtick after the run makes it inline code, not a block.
                fence = "" if run[0] == "`" and "`" in rest else run
            elif run.startswith(fence) and not rest.strip():
                fence = ""
        elif not fence and (heading := _HEADING.fullmatch(line)):
            title = heading[1].strip()
            bare = title.rstrip("#")
            if not bare or bare[-1] in " \t":  # the closing "#" of "# Title #"
                title = bare.rstrip()
            if title:
                return title[:TITLE_MAX].rstrip()
    return name


def without_report_section(text: str) -> str:
    """``text`` without the "Report each run" a download added to its end,
    only when that end is the section word for word. The key of the bot may
    be gone by now and the content language another one, so neither is asked."""
    # Coverage reads this module's package, so its own come in here.
    from app.modules.work import runs_service

    for locale in catalog_locales():
        heading = re.escape(translate("work_runs.heading", locale))
        starts = [m.start() for m in re.finditer(rf"\r?\n## {heading}\r?\n", text)]
        if not starts:
            continue
        # Windows editors change the line ends.
        tail = text[starts[-1] :].replace("\r\n", "\n")
        step = _STEP_ID.search(tail)
        if step is None:
            continue
        try:
            step_id = uuid.UUID(step[1])
        except ValueError:
            continue
        # The section follows the role of the step, which is not asked.
        for construction in ("pipeline", "acceptance"):
            if tail == runs_service.report_section(step_id, construction, locale):
                return text[: starts[-1]]
    return text
