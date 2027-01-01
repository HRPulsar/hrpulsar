"""The team's library of ``SKILL.md`` files (HRP-1358): a skill, its
numbered versions and who may open it.

A version is never rewritten and never deleted on its own: a change of any
kind is the next number, so ``current_version`` is always the last one. A
deleted skill keeps its texts (``deleted_at``) and frees its name and its
step for the next one. The links to a process and a step are references
only: either may be deleted, the skill stays.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models import BaseModel, TenantMixin
from app.modules.work.models import RULE_ROLE_CODES, VISIBILITIES

NAME_MAX = 100
TITLE_MAX = 300
SKILL_SOURCES = ("coverage", "upload")
VERSION_SOURCES = ("coverage", "upload", "edit", "restore")
# Coverage's list and ``hr``: HR reads every process whatever its rules say,
# so Coverage offers no such rule; a skill is open to HR only by its Access.
SKILL_RULE_ROLE_CODES = (*RULE_ROLE_CODES, "hr")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class BotSkill(BaseModel, TenantMixin):
    __tablename__ = "bot_skills"
    __table_args__ = (
        CheckConstraint(_in("source", SKILL_SOURCES), name="ck_bot_skills_source"),
        CheckConstraint(
            _in("visibility", VISIBILITIES), name="ck_bot_skills_visibility"
        ),
        Index(
            "ux_bot_skills_tenant_name",
            "tenant_id",
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ux_bot_skills_step",
            "step_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND step_id IS NOT NULL"),
        ),
        Index("ix_bot_skills_process_id", "process_id"),
    )

    # The ``name`` of the file's frontmatter; the two are the same whenever
    # the text has that line: Coverage may store one without it.
    name: Mapped[str] = mapped_column(String(NAME_MAX), nullable=False)
    title: Mapped[str] = mapped_column(String(TITLE_MAX), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    process_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("work_containers.id", ondelete="SET NULL"),
        nullable=True,
    )
    step_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("work_steps.id", ondelete="SET NULL"),
        nullable=True,
    )
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    visibility: Mapped[str] = mapped_column(
        String(20), nullable=False, default="restricted", server_default="restricted"
    )
    current_version: Mapped[int] = mapped_column(Integer, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BotSkillVersion(BaseModel, TenantMixin):
    """One text of a skill. Written once: nothing updates a row."""

    __tablename__ = "bot_skill_versions"
    __table_args__ = (
        UniqueConstraint("skill_id", "version", name="uq_bot_skill_versions_number"),
        CheckConstraint("version >= 1", name="ck_bot_skill_versions_number"),
        CheckConstraint(
            _in("source", VERSION_SOURCES), name="ck_bot_skill_versions_source"
        ),
    )

    skill_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("bot_skills.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class BotSkillAccessRule(BaseModel, TenantMixin):
    """One reason a user opens a ``restricted`` skill - the form of
    ``WorkContainerAccessRule``: exactly one target per row; a deleted
    position or employee takes its rules with it."""

    __tablename__ = "bot_skill_access_rules"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(role_code, position_id, employee_id) = 1",
            name="ck_bot_skill_access_rules_one_target",
        ),
        CheckConstraint(
            f"role_code IS NULL OR {_in('role_code', SKILL_RULE_ROLE_CODES)}",
            name="ck_bot_skill_access_rules_role_code",
        ),
        Index(
            "ux_bot_skill_access_rules_role",
            "skill_id",
            "role_code",
            unique=True,
            postgresql_where=text("role_code IS NOT NULL"),
        ),
        Index(
            "ux_bot_skill_access_rules_position",
            "skill_id",
            "position_id",
            unique=True,
            postgresql_where=text("position_id IS NOT NULL"),
        ),
        Index(
            "ux_bot_skill_access_rules_employee",
            "skill_id",
            "employee_id",
            unique=True,
            postgresql_where=text("employee_id IS NOT NULL"),
        ),
    )

    skill_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("bot_skills.id", ondelete="CASCADE"),
        nullable=False,
    )
    role_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    position_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("positions.id", ondelete="CASCADE"),
        nullable=True,
    )
    employee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=True,
    )
