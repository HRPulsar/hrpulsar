"""HRP-1381: the candidate's position column catches up with the resume.

Editing a resume used to write the parser's top-level ``current_position``
into ``candidates.current_position`` instead of the newest role, and the
vacancy list read the role off the resume. The list now reads the column
first, so a column still equal to the parser's value would bring the old
position back. Such a column takes the newest role of the resume:
``position``, else ``title``. The legacy ``role`` key is not read on purpose:
the list never showed it, so an entry with nothing else keeps the column.

Left alone: a column that differs from the parser's value (corrected by
hand), an empty one (the list falls back to the resume by itself) and an
internal candidate, whose column is the employee's position here while the
newest resume entry may be a previous employer.

A filled row gets a new ``updated_at``: it is the ETag of the candidate card,
and a card opened before the upgrade would otherwise save the old position
back along with any other field. The other rows keep theirs.

Revision ID: hrp1380fill
Revises: hrp1422peer
Create Date: 2026-12-29

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1380fill"
down_revision: str | Sequence[str] | None = "hrp1422peer"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# What ``str.strip()`` trims; a bare ``btrim(x)`` trims the space only.
BLANKS = (
    " \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def _role(key: str) -> str:
    """The trimmed text under ``key`` of the newest entry; NULL when it is
    blank or not a string."""
    entry = "parsed_resume_jsonb->'experience'->0"
    return (
        f"NULLIF(btrim(CASE WHEN jsonb_typeof({entry}->'{key}') = 'string'"
        f" THEN {entry}->>'{key}' END, :blanks), '')"
    )


_NEWEST = f"btrim(left(COALESCE({_role('position')}, {_role('title')}), 255), :blanks)"

# No join of the table with itself: a row changed while the update waits for
# its lock is read again whole.
_FILL = f"""
UPDATE candidates
   SET current_position = {_NEWEST}, updated_at = now()
 WHERE source IS DISTINCT FROM 'internal'
   AND current_position <> ''
   AND jsonb_typeof(parsed_resume_jsonb->'experience') = 'array'
   AND btrim(current_position, :blanks)
       = btrim(left(parsed_resume_jsonb->>'current_position', 255), :blanks)
   AND btrim(current_position, :blanks) <> {_NEWEST}
"""


def upgrade() -> None:
    op.get_bind().execute(sa.text(_FILL), {"blanks": BLANKS})


def downgrade() -> None:
    """Nothing to undo: which rows were filled is not recorded, and the
    previous value is still in the resume, under ``current_position``."""
