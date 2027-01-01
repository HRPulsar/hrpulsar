"""HRP-1364: ``api_keys.scope`` - what a key opens.

``full`` is the public API as a whole, what every key opened until now;
``skills:read`` reads the skill library and nothing else.

Downgrade deletes the ``skills:read`` keys before it drops the column: the
previous release knows no scopes and would read them as keys to everything.

Revision ID: hrp1364scope
Revises: hrp1359skills
Create Date: 2026-12-29

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1364scope"
down_revision: str | Sequence[str] | None = "hrp1359skills"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("scope", sa.String(20), nullable=False, server_default="full"),
    )
    op.create_check_constraint(
        "ck_api_keys_scope", "api_keys", "scope IN ('full', 'skills:read')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM api_keys WHERE scope = 'skills:read'")
    op.drop_constraint("ck_api_keys_scope", "api_keys", type_="check")
    op.drop_column("api_keys", "scope")
