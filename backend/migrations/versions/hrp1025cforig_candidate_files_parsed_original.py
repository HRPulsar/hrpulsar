"""candidate_files: the model's own resume parse, kept on the first edit.

HRP-1025: the inline edit of the extracted fields overwrites
``parsed_data`` in place. ``update_resume_parsed_data`` now copies the
model's answer here before the first edit (copy-on-write: only corrected
resumes take the space), so the AI usage analytics can tell which fields
a person corrected. Rows parsed before it stay null.

Revision ID: hrp1025cforig
Revises: hrp1024qedited
Create Date: 2026-11-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "hrp1025cforig"
down_revision: str | Sequence[str] | None = "hrp1024qedited"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "candidate_files",
        sa.Column(
            "parsed_data_original",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("candidate_files", "parsed_data_original")
