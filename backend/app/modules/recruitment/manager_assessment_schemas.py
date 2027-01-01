"""HRP-186: pydantic schemas for the manager-assessment subsystem."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator


class ScaleLevelIn(BaseModel):
    value: int = Field(ge=0, le=99)
    label: str = Field(min_length=1, max_length=100)
    description: str | None = None
    weight: int = Field(ge=0, le=100)
    color: str | None = Field(default=None, max_length=30)
    sort_order: int = 0


class ScaleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    is_default: bool = False
    divergence_threshold: int = Field(default=2, ge=1, le=10)
    levels: list[ScaleLevelIn]

    @field_validator("levels")
    @classmethod
    def _check_levels(cls, levels: list[ScaleLevelIn]) -> list[ScaleLevelIn]:
        if not 2 <= len(levels) <= 10:
            raise ValueError("Scale must have between 2 and 10 levels")
        values = [lvl.value for lvl in levels]
        if len(set(values)) != len(values):
            raise ValueError("Level values must be unique within the scale")
        return levels


class ScaleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    is_default: bool | None = None
    divergence_threshold: int | None = Field(default=None, ge=1, le=10)
    levels: list[ScaleLevelIn] | None = None

    @field_validator("levels")
    @classmethod
    def _check_levels(
        cls, levels: list[ScaleLevelIn] | None
    ) -> list[ScaleLevelIn] | None:
        if levels is None:
            return None
        if not 2 <= len(levels) <= 10:
            raise ValueError("Scale must have between 2 and 10 levels")
        values = [lvl.value for lvl in levels]
        if len(set(values)) != len(values):
            raise ValueError("Level values must be unique within the scale")
        return levels


class RoundCreate(BaseModel):
    type: Literal["pre_interview", "interview", "final"]
    # ``round_number`` is server-assigned for ``interview``; ignored
    # for the other types. Clients may still pass it for idempotency.
    round_number: int | None = Field(default=None, ge=1, le=50)


class RoundEvaluatorAdd(BaseModel):
    user_id: uuid.UUID


# Evaluator free text (per-score comments, closing notes) is fed verbatim
# into the LLM report prompt, so it is bounded at the edge rather than
# trusted to the textarea.
MAX_EVALUATOR_TEXT = 2000


class CompetenceScoreIn(BaseModel):
    score_value: int | None = Field(default=None, ge=0, le=99)
    score_source: Literal["manual", "computed_from_indicators"] = "manual"
    comment: str | None = Field(default=None, max_length=MAX_EVALUATOR_TEXT)


class IndicatorScoreIn(BaseModel):
    competence_id: uuid.UUID
    score_value: int | None = Field(default=None, ge=0, le=99)
    comment: str | None = Field(default=None, max_length=MAX_EVALUATOR_TEXT)


class ManagerAssessmentInviteIn(BaseModel):
    # HRP-350: full RFC-style validation — a bare "Aaa" must be rejected
    # server-side, not only by the browser's type="email" hint.
    email: EmailStr = Field(max_length=255)
    name: str = Field(min_length=2, max_length=255)
    round_id: uuid.UUID | None = None


class ManagerAssessmentInviteCreate(BaseModel):
    invitees: list[ManagerAssessmentInviteIn] = Field(min_length=1, max_length=20)
    round_id: uuid.UUID | None = None
    expires_in_days: int = Field(default=7, ge=1, le=30)
    allow_reediting: bool = True
    personal_message: str | None = Field(default=None, max_length=500)


class ExtendInviteIn(BaseModel):
    additional_days: int = Field(ge=1, le=30)


class PublicEvaluatorNameUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=100)


class FinalNotesIn(BaseModel):
    final_notes: str | None = Field(default=None, max_length=MAX_EVALUATOR_TEXT)


class PublicAssessmentSubmit(BaseModel):
    confirm: bool = True


__all__ = [
    "ScaleCreate",
    "ScaleUpdate",
    "ScaleLevelIn",
    "RoundCreate",
    "RoundEvaluatorAdd",
    "CompetenceScoreIn",
    "IndicatorScoreIn",
    "ManagerAssessmentInviteIn",
    "ManagerAssessmentInviteCreate",
    "ExtendInviteIn",
    "PublicEvaluatorNameUpdate",
    "FinalNotesIn",
    "PublicAssessmentSubmit",
]
