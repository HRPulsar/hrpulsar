"""HRP-1295: run reports - ``ai_agent_keys``, the key a bot reports its runs
with, and ``work_step_runs``, the runs it reported.

Additive: two new tables, no backfill. Only the SHA-256 of a key is stored
(unique: the key is looked up by it); one active key per bot through a
partial unique index. ``ON DELETE CASCADE`` from the bot - its keys go with
it. A run belongs to its process (CASCADE); a deleted step or bot leaves the
row with a NULL there (SET NULL), indexed so the delete finds the rows. A
runner's own id of a run is kept as a keyed digest only (``ref_hash``).

Downgrade drops both tables and every key and run in them.

Revision ID: clruns01
Revises: hrp1290media
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "clruns01"
down_revision: str | Sequence[str] | None = "hrp1290media"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "tenant_id",
            UUID(as_uuid=True),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "ai_agent_keys",
        *_base_columns(),
        sa.Column(
            "agent_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ai_agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("prefix", sa.String(12), nullable=False),
        sa.Column(
            "created_by",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_ai_agent_keys_tenant_id", "ai_agent_keys", ["tenant_id"])
    op.create_index(
        "uq_ai_agent_keys_active",
        "ai_agent_keys",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        "work_step_runs",
        *_base_columns(),
        sa.Column(
            "container_id",
            UUID(as_uuid=True),
            sa.ForeignKey("work_containers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "step_id",
            UUID(as_uuid=True),
            sa.ForeignKey("work_steps.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "agent_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ai_agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ref_hash", sa.String(64), nullable=True),
        sa.CheckConstraint(
            "status IN ('done', 'handed_over', 'escalated', 'failed')",
            name="ck_work_step_runs_status",
        ),
        sa.CheckConstraint(
            "count >= 1 AND count <= 10000", name="ck_work_step_runs_count"
        ),
    )
    op.create_index("ix_work_step_runs_tenant_id", "work_step_runs", ["tenant_id"])
    op.create_index(
        "ix_work_step_runs_container_id", "work_step_runs", ["container_id"]
    )
    op.create_index("ix_work_step_runs_agent_id", "work_step_runs", ["agent_id"])
    op.create_index(
        "ix_work_step_runs_step_finished", "work_step_runs", ["step_id", "finished_at"]
    )
    op.create_index(
        "uq_work_step_runs_ref",
        "work_step_runs",
        ["agent_id", "step_id", "ref_hash"],
        unique=True,
        postgresql_where=sa.text("ref_hash IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("work_step_runs")
    op.drop_table("ai_agent_keys")
