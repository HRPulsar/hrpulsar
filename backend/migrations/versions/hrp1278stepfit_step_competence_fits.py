"""HRP-1278: ``work_step_competence_fits`` - whether a competence is about
what a step is about, one row per (step, competence), the model's verdict.

Additive: a new table, nothing existing is read or rewritten. A pair with
no row counts as it did before, so the previous release ignores the table
and the match it serves is unchanged until the first verdicts land.
Downgrade drops the table and the verdicts with it; the next upgrade asks
the model again.

Revision ID: hrp1278stepfit
Revises: hrp1025cforig
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "hrp1278stepfit"
down_revision: str | Sequence[str] | None = "hrp1025cforig"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "work_step_competence_fits"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column(
            "id",
            UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("step_id", UUID(as_uuid=True), nullable=False),
        sa.Column("competence_id", UUID(as_uuid=True), nullable=False),
        sa.Column("fits", sa.Boolean(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["step_id"], ["work_steps.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["competence_id"], ["competences.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("step_id", "competence_id", name="uq_work_step_comp_fit"),
    )
    op.create_index(f"ix_{TABLE}_tenant_id", TABLE, ["tenant_id"])
    op.create_index("ix_work_step_comp_fit_competence", TABLE, ["competence_id"])


def downgrade() -> None:
    op.drop_table(TABLE)
