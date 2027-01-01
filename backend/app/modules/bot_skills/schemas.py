"""What ``/api/bot-skills`` takes and answers (HRP-1360, HRP-1362)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.bot_skills.access import Access
from app.modules.work.schemas import AccessOwnerRead, Visibility

SkillSource = Literal["coverage", "upload"]
VersionSource = Literal["coverage", "upload", "edit", "restore"]
# Postgres stores no NUL in a text, nor compares with one.
NO_NUL = r"^[^\x00]*$"
# Coverage's list and ``hr``, as ``models.SKILL_RULE_ROLE_CODES``.
SkillRuleRoleCode = Literal["manager", "recruiter", "hiring_manager", "employee", "hr"]


class SkillOwnerRead(BaseModel):
    user_id: uuid.UUID
    name: str


class SkillRead(BaseModel):
    """A skill without its text. The process and the step are empty when
    there is none, when it was deleted, and when the reader may not open the
    process: the three look the same."""

    id: uuid.UUID
    name: str
    title: str
    source: SkillSource
    process_id: uuid.UUID | None
    process_title: str | None
    step_id: uuid.UUID | None
    step_title: str | None
    step_position: int | None
    current_version: int
    current_version_at: datetime
    owner: SkillOwnerRead | None
    visibility: Visibility
    my_access: Access


class SkillList(BaseModel):
    items: list[SkillRead]
    total: int


class SkillUploadRead(SkillRead):
    """The card, and what became of the file."""

    created: bool
    # The number this file got.
    version: int
    # The other files of the archive: not stored.
    ignored_files: int


class SkillVersionCreate(BaseModel):
    # No ``max_length``: a text too long is ``bot_skill_too_large``.
    body: str


class SkillVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    created_at: datetime
    # None: nobody wrote it by hand, or the account is gone.
    author_name: str | None = None
    source: VersionSource


class SkillVersionText(SkillVersionRead):
    # As stored: what an editor starts from.
    body: str
    # As it leaves the platform: the preview, Copy and the file.
    handed_out: str


class SkillRuleRef(BaseModel):
    """One target of an access rule. Exactly one field is set; the service
    refuses anything else with ``work_access_rule_invalid``."""

    role_code: SkillRuleRoleCode | None = None
    position_id: uuid.UUID | None = None
    employee_id: uuid.UUID | None = None


class SkillRuleRead(SkillRuleRef):
    # A position's title or an employee's name; a role is labelled by the SPA.
    label: str | None = None


class SkillAccessRead(BaseModel):
    visibility: Visibility
    owner: AccessOwnerRead | None
    rules: list[SkillRuleRead]


class SkillAccessUpdate(BaseModel):
    visibility: Visibility
    # Required: the list replaces the stored one, and leaving it out must not
    # read as "remove them all".
    rules: list[SkillRuleRef] = Field(max_length=200)


class SkillOwnerUpdate(BaseModel):
    owner_id: uuid.UUID
