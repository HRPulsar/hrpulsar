"""HRP-1281: ``divisions.subject_area`` - the business function a division
works in; ``work_steps.subject_area`` - the one a process step needs, named
by the breakdown and editable by hand (``subject_area_manual`` keeps a hand
pick through a re-run of the step). Matching offers a step only people
whose division has the step's area.

Additive: nullable keys, no backfill, no CHECK - the list lives in code and
grows. A null area on either side matches anyone, so the previous release
and data from before behave as they did. Downgrade drops the columns with
the areas they hold.

Revision ID: hrp1281area
Revises: hrp1280phase
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1281area"
down_revision: str | Sequence[str] | None = "hrp1280phase"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("divisions", sa.Column("subject_area", sa.String(40), nullable=True))
    op.add_column("work_steps", sa.Column("subject_area", sa.String(40), nullable=True))
    op.add_column(
        "work_steps",
        sa.Column(
            "subject_area_manual",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("work_steps", "subject_area_manual")
    op.drop_column("work_steps", "subject_area")
    op.drop_column("divisions", "subject_area")
