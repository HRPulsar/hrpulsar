"""HRP-1422: bell template for a cancelled assessment, reviewer side.

Cancelling an assessment writes a bell row for the assessee and the manager.
A peer or a subordinate got the letter only: ``assessment.peer_cancelled`` was
dispatched with no template behind it. Cancellations made before this revision
are not backfilled.

Russian is enterprise-only, its row is seeded by ``ee037peercancelru``.

Revision ID: hrp1422peer
Revises: hrp1364scope
Create Date: 2026-12-29

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1422peer"
down_revision: str | Sequence[str] | None = "hrp1364scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CODE = "assessment.peer_cancelled"

_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    (
        "en",
        "Evaluation cancelled",
        "The evaluation{% if employee_name %} of {{employee_name}}{% endif %} "
        "was cancelled.",
    ),
    (
        "de",
        "Bewertung abgebrochen",
        "Die Bewertung{% if employee_name %} von {{employee_name}}{% endif %} "
        "wurde abgebrochen.",
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    for locale, subject, body in _TEMPLATES:
        bind.execute(
            sa.text("""
                INSERT INTO notification_templates
                    (id, code, locale, subject_template, body_template,
                     notification_type, created_at, updated_at)
                VALUES
                    (gen_random_uuid(), :code, :locale, :subject, :body,
                     'assessment', now(), now())
                ON CONFLICT (code, locale) DO NOTHING
                """),
            {"code": CODE, "locale": locale, "subject": subject, "body": body},
        )


def downgrade() -> None:
    """Removes every row of the code, one that was there before the upgrade
    (and that the upgrade left alone) included."""
    bind = op.get_bind()
    # Bell rows reference the template by FK, so they go first.
    bind.execute(
        sa.text("""
            DELETE FROM notifications
            WHERE template_id IN (
                SELECT id FROM notification_templates WHERE code = :code
            )
            """),
        {"code": CODE},
    )
    bind.execute(
        sa.text("DELETE FROM notification_templates WHERE code = :code"),
        {"code": CODE},
    )
