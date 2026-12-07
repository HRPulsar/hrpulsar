"""HRP-1291: ``work_steps.manual_agent_id`` - the tenant's bot of the step's
AI role the company put on the step; null - the role's own bot, as before.

Additive: a nullable key, no backfill. ``ON DELETE SET NULL``: a deleted bot
drops off the step and the role's bot takes it again. Indexed, so that
delete - a tenant purge deletes its bots - finds the steps without scanning
``work_steps``. Downgrade drops the column with the picks it holds.

Revision ID: hrp1291agent
Revises: hrp1281area
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "hrp1291agent"
down_revision: str | Sequence[str] | None = "hrp1281area"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "work_steps",
        sa.Column(
            "manual_agent_id",
            UUID(as_uuid=True),
            sa.ForeignKey("ai_agents.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_work_steps_manual_agent_id", "work_steps", ["manual_agent_id"])


def downgrade() -> None:
    op.drop_index("ix_work_steps_manual_agent_id", table_name="work_steps")
    op.drop_column("work_steps", "manual_agent_id")
