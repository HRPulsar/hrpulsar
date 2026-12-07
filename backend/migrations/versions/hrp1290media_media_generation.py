"""HRP-1290: catalog v1.2 - P14 "Generating images, video or audio from a
brief" and the built-in AI role ``media_generation`` over P1 + P14.

Data only, the way P11-P13 reached the table: ``v2prim01`` and ``v2agnt01``
seed whatever ``catalog_data`` and ``pack_data`` hold at run time with
``ON CONFLICT DO NOTHING``, so a fresh install already has P14 and the role
and this revision changes nothing there; an upgraded install gets both here
from the same statements. P14 sorts after P13, so the boundary codes move
one place down - the order a fresh install seeds. The P9 description says
"a technical drawing": next to P14 a bare "drawing" read as an illustration.

Downgrade removes the role and P14 with every link to them: the steps,
agents, competences and tenant roles that carry P14 lose the code, steps
and agents put on the role fall back to none (``SET NULL``). The boundary
codes and the P9 wording move back.

Revision ID: hrp1290media
Revises: hrp1291agent
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1290media"
down_revision: str | Sequence[str] | None = "hrp1291agent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# code -> (sort_index in v1.1, in v1.2); pinned here so a later catalog
# cannot change what this revision does.
BOUNDARY_SORT = {"B1": (13, 14), "B2": (14, 15), "B3": (15, 16), "B4": (16, 17)}
# P9 scope_en (v1.1, v1.2), pinned the same way.
P9_SCOPE = (
    "A drawing, code, a schema, a patent claim, a training course; "
    "verified by whether it works, not by the register of its prose",
    "A technical drawing, code, a schema, a patent claim, a training "
    "course; verified by whether it works, not by the register of its prose",
)
# The tables that reference primitives.id ON DELETE RESTRICT.
P14_LINKS = (
    "work_step_primitives",
    "ai_agent_primitives",
    "competence_primitives",
    "ai_agent_pack_primitives",
)

_SORT = sa.text("UPDATE primitives SET sort_index = :idx WHERE code = :code")
# IS DISTINCT FROM: a fresh install already carries the v1.2 text and keeps
# its updated_at.
_SCOPE = sa.text(
    "UPDATE primitives SET scope_en = :scope, updated_at = now() "
    "WHERE code = 'P9' AND scope_en IS DISTINCT FROM :scope"
)
_P14 = "(SELECT id FROM primitives WHERE code = 'P14')"


def upgrade() -> None:
    # Local imports: graph-only commands load revision modules without
    # env.py, which is what puts the app package on the path.
    from app.modules.ai_workforce.pack_data import seed_statements
    from app.modules.primitives.catalog_data import seed_insert

    for code, (_v11, v12) in BOUNDARY_SORT.items():
        op.execute(_SORT.bindparams(idx=v12, code=code))
    op.execute(_SCOPE.bindparams(scope=P9_SCOPE[1]))
    bind = op.get_bind()
    bind.execute(seed_insert())
    for stmt in seed_statements():
        bind.execute(stmt)


def downgrade() -> None:
    for table in P14_LINKS:
        op.execute(f"DELETE FROM {table} WHERE primitive_id IN {_P14}")
    op.execute(
        "DELETE FROM ai_agent_packs "
        "WHERE code = 'media_generation' AND tenant_id IS NULL"
    )
    op.execute("DELETE FROM primitives WHERE code = 'P14'")
    for code, (v11, _v12) in BOUNDARY_SORT.items():
        op.execute(_SORT.bindparams(idx=v11, code=code))
    op.execute(_SCOPE.bindparams(scope=P9_SCOPE[0]))
