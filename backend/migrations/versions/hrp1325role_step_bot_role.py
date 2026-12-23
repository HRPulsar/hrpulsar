"""HRP-1325: a step keeps the bot the company put on it (data).

Until this release a step with no AI role named took the role of the first
registered bot, by name, whose capabilities covered it, and HRP-1291 let the
company put another bot of that role on the step (``manual_agent_id``). The
role is now read off the step alone (``coverage.step_role``): the pack the
company named, else the first pack of the catalog that holds every code of
the step - and a bot stands on a step by that role. Where the two differ,
the bot the company put on the step would silently leave it.

For a step that names an active bot and no role, where the bot's role is
not the one the step's codes give and some active bot of that role - the
bot itself or another - covers the step, the bot's role is written to
``manual_pack_id``. That is what the step's PATCH stores when the screen
puts a bot of another role on a step, so the row reads the bot and a PATCH
accepts it. A step whose bot was left behind by a reclassification (no bot
of its role covers the step any more) is not touched: it reads without the
bot, as it did.

This is wider than the old rule, which took the role of one bot only - the
first by name of all the covering bots, of any role. Where a covering bot
of a third role came first by name, the step showed that role and the bot
put on it did not show; after the upgrade it shows, and its role is the
step's.

The step's bot instruction (``work_step_skills``), if it has one, follows
the role named here: its ``pack_id`` is rewritten to that role, its status
and text are left as they are. The file was written for the rules of
another role - the previous release wrote it for the role the codes gave
(``skills.pack_for_step``) - but a file is checked against the step's role
only where the company named the role (HRP-863), so the company used it as
ready, whatever its role. Naming the role here must not turn it into one to
create again and pay for; its next regeneration writes it for the named
role.

Upgrade only. The downgrade is a no-op: the previous release reads a named
role the same way, and which rows were written here is not recorded.

Revision ID: hrp1325role
Revises: clruns01
Create Date: 2026-12-18

"""

from collections.abc import Sequence

from alembic import op

revision: str = "hrp1325role"
down_revision: str | Sequence[str] | None = "clruns01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ``coverage.step_role`` without a named pack: the first active pack the
# tenant sees, in the catalog's order (``ai_workforce.service.list_packs``),
# that holds every code of the step ``s``.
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

# The bot ``peer`` covers the step ``s``: every code of the step is one the
# bot was given, or one of its pack that was not taken from it
# (``pack ∪ add − remove``).
_PEER_COVERS = """
    NOT EXISTS (
        SELECT 1 FROM work_step_primitives sp
        WHERE sp.step_id = s.id
          AND NOT EXISTS (
              SELECT 1 FROM ai_agent_primitives ap
              WHERE ap.agent_id = peer.id
                AND ap.primitive_id = sp.primitive_id
                AND ap.mode = 'add'
          )
          AND NOT (
              EXISTS (
                  SELECT 1 FROM ai_agent_pack_primitives pp
                  WHERE pp.pack_id = peer.pack_id
                    AND pp.primitive_id = sp.primitive_id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM ai_agent_primitives ap
                  WHERE ap.agent_id = peer.id
                    AND ap.primitive_id = sp.primitive_id
                    AND ap.mode = 'remove'
              )
          )
    )
"""


# One statement, kept as a constant: the unit tests run it over rows the
# application wrote, and read them back through the application. The steps
# it names a role on, and only those, have their instruction follow it.
UPGRADE = f"""
WITH named AS (
    UPDATE work_steps s
    SET manual_pack_id = bot.pack_id
    FROM ai_agents bot
    JOIN ai_agent_packs role ON role.id = bot.pack_id
    WHERE bot.id = s.manual_agent_id
      AND bot.tenant_id = s.tenant_id
      AND bot.is_active
      AND role.is_active
      AND (role.tenant_id IS NULL OR role.tenant_id = s.tenant_id)
      AND s.manual_pack_id IS NULL
      -- A step with no cognitive code has no AI role and no bot.
      AND EXISTS (
          SELECT 1 FROM work_step_primitives sp
          JOIN primitives pr ON pr.id = sp.primitive_id
          WHERE sp.step_id = s.id AND pr.kind = 'cognitive'
      )
      AND bot.pack_id IS DISTINCT FROM ({_FIRST_PACK})
      AND EXISTS (
          SELECT 1 FROM ai_agents peer
          WHERE peer.tenant_id = s.tenant_id
            AND peer.is_active
            AND peer.pack_id = bot.pack_id
            AND {_PEER_COVERS}
      )
    RETURNING s.id, s.tenant_id, s.manual_pack_id
)
UPDATE work_step_skills k
SET pack_id = named.manual_pack_id
FROM named
WHERE k.step_id = named.id
  AND k.tenant_id = named.tenant_id
  AND k.pack_id IS DISTINCT FROM named.manual_pack_id
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    # Data only, and not recorded: nothing to take back (see the docstring).
    pass
