"""questions: when a person last changed what a question asks.

HRP-1024: the AI usage analytics tell an interview question left as the
model wrote it from one a person rewrote. ``update_question_v2`` stamps the
column when the text, the goal, the priority, the expected answers or the
follow-ups change - not when the question is marked as asked. Rows written
before it stay null: the analytics count their sets apart.

Revision ID: hrp1024qedited
Revises: hrp1242aiprov
Create Date: 2026-11-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1024qedited"
down_revision: str | Sequence[str] | None = "hrp1242aiprov"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "questions",
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("questions", "edited_at")
