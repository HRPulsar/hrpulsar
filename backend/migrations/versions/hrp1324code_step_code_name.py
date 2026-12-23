"""HRP-1324: ``work_steps.by_code`` - code does the step - and
``work_steps.code_name``, the name of that code ("Python") as the step's
panel shows it.

Additive: a boolean with a false default and a nullable column, no backfill.
A step whose bot is registered as code is code's without the flag, and a
null name reads as that bot's name on the screen, so nothing is copied
here; the previous release ignores both columns. Downgrade drops them with
what they hold.

Revision ID: hrp1324code
Revises: hrp1325runs
Create Date: 2026-12-21

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1324code"
down_revision: str | Sequence[str] | None = "hrp1325runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "work_steps",
        sa.Column("by_code", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column("work_steps", sa.Column("code_name", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("work_steps", "code_name")
    op.drop_column("work_steps", "by_code")
