"""HRP-1280: ``work_steps.phase`` - the stage of the process a step belongs
to, named by the breakdown and editable by hand; the process screen groups
the steps by it.

Additive: one nullable column, no backfill. A null phase is a breakdown
made before - the screen shows it without group headers, and the previous
release ignores the column. Downgrade drops it with the names it holds.

Revision ID: hrp1280phase
Revises: hrp1278stepfit
Create Date: 2026-12-02

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1280phase"
down_revision: str | Sequence[str] | None = "hrp1278stepfit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("work_steps", sa.Column("phase", sa.String(80), nullable=True))


def downgrade() -> None:
    op.drop_column("work_steps", "phase")
