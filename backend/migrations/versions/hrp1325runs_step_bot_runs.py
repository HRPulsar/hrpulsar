"""HRP-1325: a bot that reported runs of a step stays on it (data).

Until this release a step with no bot named showed the first registered bot,
by name, whose capabilities covered it; now a step shows only the bot the
company put on it (``manual_agent_id``). A bot that sends its runs for a step
was put to work on it by the company, so a step with reports would lose its
bot - and with it the reading of its runs (HRP-1323, HRP-1295).

For each step that names no bot, the bot of its last run (``finished_at``)
is written to ``manual_agent_id`` - of the runs whose bot could stand on the
step: active, of the step's tenant, of an active AI role the tenant sees,
and, where the company named the step's role, of that role (a bot of another
role did not stand there before either). Where the bot's role is not the one
the step's codes give, it is named too (``manual_pack_id``), as
``hrp1325role`` does and as the step's PATCH stores when the screen puts a
bot of another role on a step. A step with no runs, or with no cognitive
code, is not touched.

Where the role is named here, the step's bot instruction follows it, as in
``hrp1325role``: its ``pack_id`` is rewritten to that role, its status and
text are left as they are. The previous release wrote the file of a step
with no role named for the role the codes gave and checked a file against
the role only where the company named it (HRP-863), so the company used
the file as ready; the next regeneration writes it for the named role. A
role the company named itself was checked against the file before too:
that file is not touched.

Upgrade only. The downgrade is a no-op: the previous release reads a named
bot and role the same way, and which rows were written here is not recorded.

Revision ID: hrp1325runs
Revises: hrp1325role
Create Date: 2026-12-18

"""

from collections.abc import Sequence

from alembic import op

revision: str = "hrp1325runs"
down_revision: str | Sequence[str] | None = "hrp1325role"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ``coverage.step_role`` without a named pack, for the step ``s`` - the same
# subquery as ``hrp1325role._FIRST_PACK``, kept here: a migration does not
# import another.
_FIRST_PACK = """
    SELECT p.id
    FROM ai_agent_packs p
    WHERE p.is_active
      AND (p.tenant_id IS NULL OR p.tenant_id = s.tenant_id)
      AND NOT EXISTS (
          SELECT 1 FROM work_step_primitives sp
          WHERE sp.step_id = s.id
            AND NOT EXISTS (
                SELECT 1 FROM ai_agent_pack_primitives pp
                WHERE pp.pack_id = p.id AND pp.primitive_id = sp.primitive_id
            )
      )
    ORDER BY (p.tenant_id IS NOT NULL), p.sort_index, p.code
    LIMIT 1
"""

# One statement, kept as a constant: the unit tests run it over rows the
# application wrote, and read them back through the application.
UPGRADE = f"""
WITH last_bot AS (
    SELECT DISTINCT ON (r.step_id) r.step_id, bot.id AS agent_id, bot.pack_id,
        s.manual_pack_id AS named_before
    FROM work_step_runs r
    JOIN work_steps s ON s.id = r.step_id
    JOIN ai_agents bot ON bot.id = r.agent_id
    JOIN ai_agent_packs role ON role.id = bot.pack_id
    WHERE s.manual_agent_id IS NULL
      AND bot.tenant_id = s.tenant_id
      AND bot.is_active
      AND role.is_active
      AND (role.tenant_id IS NULL OR role.tenant_id = s.tenant_id)
      AND (s.manual_pack_id IS NULL OR s.manual_pack_id = bot.pack_id)
      -- A step with no cognitive code has no AI role and no bot.
      AND EXISTS (
          SELECT 1 FROM work_step_primitives sp
          JOIN primitives pr ON pr.id = sp.primitive_id
          WHERE sp.step_id = s.id AND pr.kind = 'cognitive'
      )
    ORDER BY r.step_id, r.finished_at DESC, r.created_at DESC, r.id DESC
),
kept AS (
    UPDATE work_steps s
    SET manual_agent_id = last_bot.agent_id,
        manual_pack_id = CASE
            WHEN s.manual_pack_id IS NOT NULL THEN s.manual_pack_id
            WHEN last_bot.pack_id IS DISTINCT FROM ({_FIRST_PACK}) THEN last_bot.pack_id
        END
    FROM last_bot
    WHERE s.id = last_bot.step_id
    RETURNING s.id, s.tenant_id, s.manual_pack_id, last_bot.named_before
)
UPDATE work_step_skills k
SET pack_id = kept.manual_pack_id
FROM kept
WHERE k.step_id = kept.id
  AND k.tenant_id = kept.tenant_id
  AND kept.named_before IS NULL
  AND kept.manual_pack_id IS NOT NULL
  AND k.pack_id IS DISTINCT FROM kept.manual_pack_id
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    # Data only, and not recorded: nothing to take back (see the docstring).
    pass
