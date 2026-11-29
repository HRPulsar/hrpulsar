"""tenant_ai_settings: the provider the effort presets run on.

HRP-1242: the provider picked in Settings -> AI was a list filter only, so a
workspace on a preset always ran the platform default provider. Null keeps
that default.

Pinning a model was the only way onto another provider until now, so a
pinned row gets its model's provider: picking a preset afterwards keeps the
workspace on it. The prefixes mirror ``app.modules.ai.providers.PROVIDERS``
(longest wins: ``gpt://`` is Yandex, not OpenAI); a model no prefix owns (a
local server's) stays null.

Revision ID: hrp1242aiprov
Revises: hrp1239lang
Create Date: 2026-11-25

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "hrp1242aiprov"
down_revision: str | Sequence[str] | None = "hrp1239lang"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_SQL = """
UPDATE tenant_ai_settings SET llm_provider = CASE
    WHEN llm_model LIKE 'gpt://%' OR llm_model LIKE 'yandexgpt%' THEN 'yandex'
    WHEN llm_model LIKE 'claude%' THEN 'anthropic'
    WHEN llm_model LIKE 'gemini%' THEN 'gemini'
    WHEN llm_model LIKE 'gpt%' OR llm_model LIKE 'o1%' OR llm_model LIKE 'o3%'
        OR llm_model LIKE 'o4%' OR llm_model LIKE 'text-embedding%' THEN 'openai'
END
WHERE llm_model IS NOT NULL AND llm_provider IS NULL
"""


def upgrade() -> None:
    op.add_column(
        "tenant_ai_settings",
        sa.Column("llm_provider", sa.String(length=32), nullable=True),
    )
    op.execute(BACKFILL_SQL)


def downgrade() -> None:
    op.drop_column("tenant_ai_settings", "llm_provider")
