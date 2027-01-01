"""The two AI refusals under their own codes in both session CHECKs.

HRP-1424: a breakdown and a competence generation write why the AI settings
refused the call - ``ai_no_allowed_processor`` or ``ai_model_unavailable`` -
as a bot instruction already does. ``no_allowed_processor``, which stood for
both, stays: older rows carry it, and an old worker may still write it while
the release rolls out. No row is rewritten.

Downgrade folds the two codes back into ``no_allowed_processor``.

Revision ID: hrp1424codes
Revises: hrp1380fill
Create Date: 2026-12-29

"""

from collections.abc import Sequence

from alembic import op

revision: str = "hrp1424codes"
down_revision: str | Sequence[str] | None = "hrp1380fill"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ADDED = "'ai_no_allowed_processor', 'ai_model_unavailable'"
_SHARED = (
    "'service_error', 'overload', 'insufficient_data', 'parse_error', "
    "'reaped_stuck', 'output_truncated', 'no_allowed_processor'"
)
# (table, constraint, the codes it took before)
_CHECKS = (
    ("competence_generation_sessions", "ck_compgen_error_code", _SHARED),
    (
        "work_decomposition_sessions",
        "ck_workdecomp_error_code",
        _SHARED
        + ", 'credits_limit_reached', 'credits_demo_quota_exhausted', "
        + "'wrong_language'",
    ),
)


def _set_codes(table: str, constraint: str, codes: str) -> None:
    op.drop_constraint(constraint, table, type_="check")
    op.create_check_constraint(
        constraint, table, f"error_code IS NULL OR error_code IN ({codes})"
    )


def upgrade() -> None:
    for table, constraint, codes in _CHECKS:
        _set_codes(table, constraint, f"{codes}, {_ADDED}")


def downgrade() -> None:
    for table, constraint, codes in _CHECKS:
        op.execute(
            f"UPDATE {table} SET error_code = 'no_allowed_processor' "
            f"WHERE error_code IN ({_ADDED})"
        )
        _set_codes(table, constraint, codes)
