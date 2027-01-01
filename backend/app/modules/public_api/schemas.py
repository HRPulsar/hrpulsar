from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.modules.bot_skills.schemas import NO_NUL, SkillSource, VersionSource

# --- Pagination ---


class PaginatedResponse(BaseModel):
    items: list = []
    total: int = 0


# --- Batch common ---


class BatchItemResult(BaseModel):
    index: int
    success: bool
    id: uuid.UUID | None = None
    error: str | None = None


class BatchResponse(BaseModel):
    total: int
    created: int
    errors: int
    results: list[BatchItemResult]


# --- Batch Employee ---


class EmployeeBatchItem(BaseModel):
    email: str = Field(max_length=255)
    first_name: str = Field(max_length=100)
    last_name: str = Field(max_length=100)
    position: str = Field(
        default="Employee", max_length=255
    )  # text, resolved to position_id
    position_id: uuid.UUID | None = None
    hire_date: date
    division_id: uuid.UUID | None = None


class EmployeeBatchCreate(BaseModel):
    items: list[EmployeeBatchItem] = Field(min_length=1, max_length=100)


class EmployeeBatchUpdateItem(BaseModel):
    id: uuid.UUID
    position: str | None = Field(
        default=None, max_length=255
    )  # text, resolved to position_id
    position_id: uuid.UUID | None = None
    division_id: uuid.UUID | None = None
    status: str | None = Field(
        default=None, pattern="^(active|inactive|on_leave|terminated)$"
    )


class EmployeeBatchUpdate(BaseModel):
    items: list[EmployeeBatchUpdateItem] = Field(min_length=1, max_length=100)


# --- Batch Division ---


class DivisionBatchItem(BaseModel):
    name: str = Field(max_length=255)
    description: str | None = Field(default=None, max_length=500)
    parent_id: uuid.UUID | None = None


class DivisionBatchCreate(BaseModel):
    items: list[DivisionBatchItem] = Field(min_length=1, max_length=100)


# --- Batch Specialization ---


class SpecializationBatchItem(BaseModel):
    title: str = Field(max_length=255)
    description: str | None = Field(default=None, max_length=500)


class SpecializationBatchCreate(BaseModel):
    items: list[SpecializationBatchItem] = Field(min_length=1, max_length=100)


# --- Batch Grade ---


class GradeBatchItem(BaseModel):
    title: str = Field(max_length=255)
    description: str | None = Field(default=None, max_length=500)
    sort_index: int = 0


class GradeBatchCreate(BaseModel):
    items: list[GradeBatchItem] = Field(min_length=1, max_length=100)


# --- Batch Assessment ---


class AssessmentBatchCreate(BaseModel):
    employee_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    type_code: str  # self, 180, 360
    title: str | None = Field(default=None, max_length=255)
    specialization_id: uuid.UUID | None = None
    grade_id: uuid.UUID | None = None
    scale_id: uuid.UUID | None = None
    ended_at: datetime | None = None


# --- Batch Exam ---


class ExamBatchAssign(BaseModel):
    mass_exam_id: uuid.UUID
    employee_ids: list[uuid.UUID] | None = None
    division_ids: list[uuid.UUID] | None = None
    specialization_ids: list[uuid.UUID] | None = None


# --- Keys page (HRP-1364) ---


class KeyCreate(BaseModel):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=255, pattern=NO_NUL
        ),
    ]


class KeyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    prefix: str
    scope: Literal["full", "skills:read"]
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None


class KeyCreated(KeyRead):
    # The value itself: in this answer only.
    key: str


class KeyList(BaseModel):
    items: list[KeyRead]
    api_url: str
    mcp_url: str
    # How many skills a library key reads right now.
    visible_skills: int


# --- Skill library (HRP-1364) ---


class LibrarySkill(BaseModel):
    """A skill without its text. The process and the step are empty when
    there is none and when the process is not open to the whole company. Who
    owns the skill and who may open it is not told to a key."""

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


class LibrarySkillList(BaseModel):
    items: list[LibrarySkill]
    total: int


class LibrarySkillVersion(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    created_at: datetime
    source: VersionSource


class LibrarySkillVersionText(LibrarySkillVersion):
    # The same text as the version's ``skill.md``.
    body: str
