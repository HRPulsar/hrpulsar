"""HRP-540: guard that SQLAlchemy models and Alembic migrations agree.

``tests/conftest.py`` builds the unit-test schema with
``Base.metadata.create_all`` — migrations never run there, so a model
extended without a matching migration passes the whole suite and only
breaks in production (HRP-539 lived that way from May to August).

This module closes the gap: it provisions a throwaway database, runs
``alembic upgrade heads`` into it, and diffs the resulting schema against
``Base.metadata`` with ``alembic.autogenerate.compare_metadata``.

The test is marked ``migrations`` and excluded from the default run
(``addopts`` in ``pyproject.toml``) because it costs a full migration
replay; CI runs it as its own step. Run it locally with::

    pytest tests/unit/test_schema_drift.py -m migrations

Pre-existing, deliberately tolerated differences live in
``ALLOWED_DRIFT``. Every entry is a case where the database is *wider*
than the model (a larger int, a stricter NOT NULL, an extra index), so
the model can never write a value the column rejects. Closing them needs
real migrations, which is a separate change — the point of this guard is
that **new** drift cannot be added silently.
"""

from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.config import settings
from app.database import Base, import_all_models

# Enterprise models, when this checkout has them. migrations/env.py does the
# same soft import; this file is on the sync guard's EE-import allowlist for
# exactly that reason (see scripts/sync_repos.sh).
try:
    from ee import models as ee_models  # noqa: F401

    EE_MODELS_AVAILABLE = True
except ImportError:  # community checkout — backend/ee is not synced
    EE_MODELS_AVAILABLE = False

pytestmark = pytest.mark.migrations

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Dedicated database: tests/conftest.py drops and rebuilds the public
# schema of ``hrpulsar_test`` on first use of the ``db`` fixture, which
# would race a migrated schema living in the same database.
#
# The name carries a per-process suffix: a fixed one would have two
# pytest-xdist workers dropping and recreating each other's database
# mid-run. Outside xdist the pid keeps concurrent local runs apart.
MIGRATIONS_DB_NAME = (
    f"hrpulsar_migrations_test_"
    f"{os.environ.get('PYTEST_XDIST_WORKER') or f'pid{os.getpid()}'}"
)


def _server_url(database: str) -> str:
    """Swap the database name in the configured async URL.

    ``make_url`` keeps query parameters (``?sslmode=require``) that naive
    string surgery on the last path segment would drop.
    """
    return (
        sa.make_url(settings.database_url)
        .set(database=database)
        .render_as_string(hide_password=False)
    )


def _sync(url: str) -> str:
    return url.replace("+asyncpg", "+psycopg2")


# ---------------------------------------------------------------------------
# Accepted pre-existing drift
# ---------------------------------------------------------------------------
#
# Keys are the normalised diff identities produced by ``_diff_key``. Values
# are the reason the difference is tolerated. Do NOT add entries here to
# silence a model change you just made — write the migration instead.

ALLOWED_DRIFT: dict[str, str] = {}

# --- Column type: DB wider than the model ---------------------------------
# The database accepts every value the model can produce; narrowing the
# column is the risky direction, so these wait for deliberate migrations.
for _key in (
    "modify_type:interviews.file_size_bytes:db=BIGINT():model=Integer()",
    "modify_type:upload_sessions.total_size:db=BIGINT():model=Integer()",
    "modify_type:upload_sessions.uploaded_bytes:db=BIGINT():model=Integer()",
):
    ALLOWED_DRIFT[_key] = "DB BIGINT vs model INTEGER — DB is wider."

# --- Nullability: DB stricter than the model ------------------------------
# Both columns carry a server_default, so every insert populates them and
# the model can never produce the NULL its annotation permits.
for _key in (
    "modify_nullable:vacancy_grades.created_at:db=False:model=True",
    "modify_nullable:vacancy_specializations.created_at:db=False:model=True",
):
    ALLOWED_DRIFT[_key] = "DB NOT NULL vs model nullable — server_default fills it."

# --- TenantMixin's index, superseded by a composite (HRP-581) -------------
# ``TenantMixin`` declares ``index=True`` on every tenant-scoped table, so
# these four models ask for a plain ``tenant_id`` index. Their migrations
# deliberately created something better instead — a composite that *leads*
# with ``tenant_id`` (``(tenant_id, created_at DESC)``, or a UNIQUE on
# ``tenant_id`` alone for the retention config). Postgres serves both the
# tenant-scoped reads and the ON DELETE CASCADE check from that leading
# column, so adding the plain index back would only slow writes on the
# highest-write tables in the system.
#
# This is a reviewed decision, not a backlog item: HRP-581 walked all 42
# model-only indexes, created the 14 that earn their keep (migration
# ``hrp581recidx``) and dropped ``index=True`` from the other 24. These
# four cannot be dropped from the model without overriding the mixin per
# table, which would break a platform-wide invariant to save four lines.
for _key in (
    "add_index:gdpr_erasure_log.ix_gdpr_erasure_log_tenant_id",
    "add_index:gdpr_export_requests.ix_gdpr_export_requests_tenant_id",
    "add_index:recruitment_audit_log.ix_recruitment_audit_log_tenant_id",
    "add_index:recruitment_retention_configs.ix_recruitment_retention_configs_tenant_id",
):
    ALLOWED_DRIFT[_key] = (
        "TenantMixin's plain tenant_id index — a composite leading with "
        "tenant_id already covers it."
    )

# --- Indexes created by a migration but not declared on the model ---------
# Composite / partial / expression indexes added for specific queries and
# never back-ported to the model definition. Dropping them would regress
# those queries, so they are kept and the models stay silent about them.
for _key in (
    "remove_constraint:external_reviewers.external_reviewers_token_key",
    "remove_constraint:invitations.invitations_token_key",
    "remove_index:answer_scale_levels.ux_scale_level_code_per_scale",
    "remove_index:audit_logs.ix_audit_logs_created_at",
    "remove_index:candidate_files.ix_candidate_files_detached_recent",
    "remove_index:consent_requests.ix_consent_requests_token",
    "remove_index:consent_templates.ix_consent_templates_active_unique",
    "remove_index:consolidated_reports.ix_consolidated_reports_vacancy_created",
    "remove_index:gdpr_erasure_log.ix_gdpr_erasure_log_subject",
    "remove_index:gdpr_erasure_log.ix_gdpr_erasure_log_tenant",
    "remove_index:gdpr_export_requests.ix_gdpr_export_requests_subject",
    "remove_index:gdpr_export_requests.ix_gdpr_export_requests_tenant",
    "remove_index:interview_interviewers.ix_interview_interviewers_user_id",
    "remove_index:interviews.ix_interviews_av_status",
    "remove_index:interviews.ix_interviews_tenant_analysis_status",
    "remove_index:interviews.ix_interviews_tenant_transcription_status",
    "remove_index:public_assessment_ip_blocks.ix_public_assessment_ip_blocks_until",
    "remove_index:recruitment_audit_log.ix_recruitment_audit_log_entity",
    "remove_index:recruitment_audit_log.ix_recruitment_audit_log_tenant_created",
    "remove_index:recruitment_retention_configs.ix_recruitment_retention_configs_tenant_unique",
    "remove_index:signup_requests.ix_signup_requests_status",
    "remove_index:signup_requests.uq_signup_requests_email_lower",
    "remove_index:tenant_ai_settings.ix_tenant_ai_settings_tenant_id",
    "remove_index:tenants.ix_tenants_demo_expires_at",
    "remove_index:upload_sessions.ix_upload_sessions_status_expires",
    "remove_index:vacancy_grades.ix_vacancy_grades_vacancy_id",
    "remove_index:vacancy_specializations.ix_vacancy_specializations_vacancy_id",
):
    ALLOWED_DRIFT[_key] = "Index exists in DB by migration, undeclared on the model."

# --- Migration bookkeeping table ------------------------------------------
ALLOWED_DRIFT["remove_table:hrp305_fk_snapshot"] = (
    "Scratch table hrp305_demo_purge_guard_and_user_fk_cascade creates to "
    "make its own downgrade reversible — deliberately has no model."
)

# --- Community checkout: enterprise models absent, their tables are not ---
# audit_logs is created by CORE migration f1a2b3c4d5e6 (which syncs to the
# public repo) but its model lives in ee/models.py (which does not). So a
# community build legitimately has the table with no model behind it. The
# migration is deliberately NOT moved: it is already applied on self-hosted
# installs and rewriting history there would break them.
if not EE_MODELS_AVAILABLE:
    for _key in (
        "remove_table:audit_logs",
        "remove_index:audit_logs.ix_audit_logs_actor_id",
        "remove_index:audit_logs.ix_audit_logs_action",
    ):
        ALLOWED_DRIFT[_key] = (
            "Community build: audit_logs is created by a core migration but "
            "modelled only in ee/models.py."
        )

del _key


# ---------------------------------------------------------------------------
# Diff normalisation
# ---------------------------------------------------------------------------


def _table_of(obj: Any) -> str:
    name = getattr(obj, "table_name", None)
    if name:
        return str(name)
    table = getattr(obj, "table", None)
    if table is not None:
        return str(getattr(table, "name", table))
    return "?"


def _columns_of(obj: Any) -> tuple[str, ...]:
    """Ordered column names behind an Index / UniqueConstraint.

    Expression indexes (``lower(email)``) have no plain columns; fall back
    to the rendered expression so they still get a stable identity.
    """
    cols = [str(getattr(c, "name", c)) for c in getattr(obj, "columns", []) or []]
    if cols:
        return tuple(cols)
    expressions = getattr(obj, "expressions", None) or []
    return tuple(str(e) for e in expressions)


def _shape_signature(diff: Any) -> tuple[Any, ...] | None:
    """Name-independent identity of an index / unique-constraint diff.

    Alembic reports a *renamed* index as a remove + an add, and reports the
    same uniqueness guarantee spelled as a UniqueConstraint on one side and
    a unique Index on the other the same way. Both are cosmetic: the
    database enforces exactly the same thing. Reducing each to
    ``(table, columns, unique)`` lets those pairs cancel out, so the guard
    keeps its signal for real structural drift.
    """
    op = diff[0]
    if op not in (
        "add_index",
        "remove_index",
        "add_constraint",
        "remove_constraint",
    ):
        return None
    obj = diff[1]
    columns = _columns_of(obj)
    if not columns:
        return None
    if op.endswith("constraint"):
        # Only uniqueness constraints have an index equivalent; leave check
        # and foreign-key constraints to be reported normally.
        if not isinstance(obj, sa.UniqueConstraint):
            return None
        unique = True
    else:
        unique = bool(getattr(obj, "unique", False))
    return (_table_of(obj), columns, unique, _partial_predicate(obj))


def _partial_predicate(obj: Any) -> str | None:
    """WHERE clause of a partial index, normalised to a string.

    Part of the signature: a full index and a partial one over the same
    columns are different objects, and collapsing them would hide a real
    difference (HRP-540 review).
    """
    options = getattr(obj, "dialect_options", None)
    if options is None or "postgresql" not in options:
        return None
    where = options["postgresql"].get("where")
    return None if where is None else str(where)


def _reconcile_naming(diffs: list[Any]) -> list[Any]:
    """Drop add/remove pairs that differ only in name or DDL spelling."""
    added: dict[tuple[Any, ...], list[Any]] = {}
    removed: dict[tuple[Any, ...], list[Any]] = {}
    for diff in diffs:
        signature = _shape_signature(diff)
        if signature is None:
            continue
        bucket = added if diff[0].startswith("add_") else removed
        bucket.setdefault(signature, []).append(diff)

    cancelled: set[int] = set()
    for signature, add_list in added.items():
        remove_list = removed.get(signature, [])
        for add_diff, remove_diff in zip(add_list, remove_list, strict=False):
            cancelled.add(id(add_diff))
            cancelled.add(id(remove_diff))

    return [d for d in diffs if id(d) not in cancelled]


def _diff_key(diff: Any) -> str:
    """Collapse an alembic diff tuple into a stable, greppable identity.

    ``compare_metadata`` yields either a tuple whose first element is the
    operation name, or a list of such tuples (grouped column changes).
    """
    op = diff[0]

    if op in ("add_table", "remove_table"):
        return f"{op}:{diff[1].name}"

    if op in ("add_column", "remove_column"):
        # (op, schema, table_name, Column)
        return f"{op}:{diff[2]}.{diff[3].name}"

    if op in ("add_index", "remove_index"):
        index = diff[1]
        return f"{op}:{_table_of(index)}.{index.name}"

    if op in ("add_constraint", "remove_constraint"):
        constraint = diff[1]
        # Constraints declared inline on a model carry no explicit name.
        label = constraint.name or "+".join(_columns_of(constraint)) or "?"
        return f"{op}:{_table_of(constraint)}.{label}"

    if op.startswith("modify_"):
        # (op, schema, table_name, column_name, {...}, old, new)
        # The two values are part of the identity: allowlisting
        # "interviews.file_size_bytes is BIGINT in the DB" must not also
        # excuse it silently becoming SMALLINT tomorrow.
        return f"{op}:{diff[2]}.{diff[3]}:db={diff[-2]!r}:model={diff[-1]!r}"

    return f"{op}:{diff[1:]}"


def _describe(diff: Any) -> str:
    """Human-readable one-liner for a failure message."""
    op = diff[0]
    key = _diff_key(diff)
    if op.startswith("modify_"):
        return f"{key}: db={diff[-2]!r} model={diff[-1]!r}"
    return key


def _key_table(key: str) -> str:
    """Table an ``ALLOWED_DRIFT`` key refers to."""
    target = key.split(":", 1)[1]
    return target.split(".", 1)[0]


def _flatten(diffs: list[Any]) -> list[Any]:
    flat: list[Any] = []
    for diff in diffs:
        if isinstance(diff, list):
            flat.extend(diff)
        else:
            flat.append(diff)
    return flat


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _alembic_config(target_url: str) -> Config:
    cfg = Config()
    # alembic.ini paths are relative to backend/; resolve them so the test
    # does not depend on pytest's working directory.
    versions = BACKEND_DIR / "migrations" / "versions"
    locations = [versions]
    # migrations/versions/ee is enterprise-only and absent from a community
    # checkout — alembic rejects a version_location that does not exist.
    if (versions / "ee").is_dir():
        locations.append(versions / "ee")
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    # os.pathsep, not a space: a checkout under a path with a space in it
    # would otherwise split into bogus version locations.
    cfg.set_main_option(
        "version_locations", os.pathsep.join(str(path) for path in locations)
    )
    cfg.set_main_option("path_separator", "os")
    cfg.set_main_option("sqlalchemy.url", target_url)
    return cfg


@pytest.fixture(scope="module")
def migrated_engine():
    """A database built purely by ``alembic upgrade heads``."""
    admin_url = _sync(_server_url("postgres"))
    target_async_url = _server_url(MIGRATIONS_DB_NAME)
    target_sync_url = _sync(target_async_url)

    def _drop(conn: sa.Connection) -> None:
        conn.execute(
            sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :name AND pid <> pg_backend_pid()"
            ),
            {"name": MIGRATIONS_DB_NAME},
        )
        conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{MIGRATIONS_DB_NAME}"'))

    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            _drop(conn)
            conn.execute(sa.text(f'CREATE DATABASE "{MIGRATIONS_DB_NAME}"'))
    finally:
        admin.dispose()

    engine = sa.create_engine(target_sync_url)

    # migrations/env.py reads app.config.settings.database_url at call time
    # and drives its own asyncio loop, so point the setting at the throwaway
    # database and run the upgrade from this (sync) test function.
    previous_url = settings.database_url
    previous_env = os.environ.get("DATABASE_URL")
    settings.database_url = target_async_url
    os.environ["DATABASE_URL"] = target_async_url
    try:
        command.upgrade(_alembic_config(target_sync_url), "heads")
    finally:
        settings.database_url = previous_url
        if previous_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_env

    yield engine

    engine.dispose()

    # The name is per-process now, so leaving it behind would litter the
    # server with one scratch database per run.
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            _drop(conn)
    finally:
        admin.dispose()


@pytest.fixture(scope="module")
def full_metadata() -> sa.MetaData:
    """``Base.metadata`` populated exactly like migrations/env.py does.

    Enterprise models register themselves through the module-level soft
    import above; in a community checkout they are simply absent.
    """
    import_all_models()
    return Base.metadata


# ---------------------------------------------------------------------------
# The guard
# ---------------------------------------------------------------------------


def test_models_match_migrations(migrated_engine, full_metadata) -> None:
    """Models and migrations describe the same schema.

    Fails with the exact diff when a model is changed without a migration
    (or a migration lands without the model change).
    """
    with migrated_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        diffs = _reconcile_naming(_flatten(compare_metadata(context, full_metadata)))

    unexpected = [d for d in diffs if _diff_key(d) not in ALLOWED_DRIFT]

    assert not unexpected, (
        "Schema drift between SQLAlchemy models and Alembic migrations.\n\n"
        + "\n".join(f"  - {_describe(d)}" for d in unexpected)
        + "\n\nEither add the missing Alembic migration, or — if the "
        "difference is deliberate and safe — add its key to ALLOWED_DRIFT "
        "in this file with a reason."
    )


def test_allowlist_has_no_stale_entries(migrated_engine, full_metadata) -> None:
    """Every ``ALLOWED_DRIFT`` entry still corresponds to real drift.

    Keeps the allowlist from rotting into a list of differences somebody
    already fixed — a stale entry would silently tolerate that drift if it
    ever came back.

    Entries for tables the checkout does not have are ignored rather than
    reported: a community build has no enterprise tables, and its copy of
    this file is the same one.
    """
    with migrated_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        diffs = _reconcile_naming(_flatten(compare_metadata(context, full_metadata)))
        present = set(sa.inspect(conn).get_table_names())

    observed = {_diff_key(d) for d in diffs}
    stale = sorted(
        key for key in set(ALLOWED_DRIFT) - observed if _key_table(key) in present
    )

    assert not stale, (
        "ALLOWED_DRIFT lists differences that no longer exist — remove them:\n"
        + "\n".join(f"  - {key}" for key in stale)
    )


def test_guard_detects_unmigrated_model(migrated_engine) -> None:
    """The guard actually fires — a model with no migration is reported.

    Without this, a silent failure in the comparison (wrong metadata, an
    over-eager reconciliation) would make ``test_models_match_migrations``
    pass vacuously forever, which is the exact failure mode HRP-540 exists
    to prevent.
    """
    unmigrated = sa.MetaData()
    sa.Table(
        "hrp540_guard_probe",
        unmigrated,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("payload", sa.String(32), nullable=False),
    )

    with migrated_engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        diffs = _reconcile_naming(_flatten(compare_metadata(context, unmigrated)))

    keys = {_diff_key(d) for d in diffs}
    assert "add_table:hrp540_guard_probe" in keys
    assert "add_table:hrp540_guard_probe" not in ALLOWED_DRIFT


def test_reference_seed_is_what_the_migrations_leave(migrated_engine) -> None:
    """HRP-1388: the suite's reference rows are the ones a real install has.

    ``tests/conftest.py`` builds its schema with ``create_all``, so it seeds
    ``assessment_statuses`` and ``assessment_types`` from two constants — a
    copy of what the data migrations insert. A migration that adds a status
    or moves a ``sequence`` has to move the constants with it; otherwise the
    suite keeps exercising the old status machine while production runs the
    new one.
    """
    from tests.conftest import ASSESSMENT_STATUSES, ASSESSMENT_TYPES

    def migrated(table: str, columns: str) -> list[dict[str, Any]]:
        with migrated_engine.connect() as conn:
            rows = conn.execute(sa.text(f"SELECT {columns} FROM {table}")).mappings()
            return sorted(map(dict, rows), key=lambda row: row["code"])

    def seeded(seed: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(seed, key=lambda row: row["code"])

    assert migrated("assessment_statuses", "code, title, sequence") == seeded(
        ASSESSMENT_STATUSES
    )
    assert migrated("assessment_types", "code, title") == seeded(ASSESSMENT_TYPES)


# ---------------------------------------------------------------------------
# Notification templates the code dispatches (HRP-1402)
# ---------------------------------------------------------------------------

# Functions that send by a database template or fetch one, and where each one
# takes what names it: (keyword, positional index or None for keyword-only).
# They take the template code itself, except ``EVENT_DISPATCHERS``.
TEMPLATE_DISPATCHERS: dict[str, tuple[str, int | None]] = {
    "send_notification": ("template_code", 2),
    "send_notification_sync": ("template_code", 2),
    "get_template_for_locale": ("template_code", 1),
    "get_template_for_locale_sync": ("template_code", 1),
    # The public check's letters (public_check/service.py).
    "_mail": ("code", 2),
    "notify_sync": ("event", None),
    "_async_handle": ("event", 0),
}

# The recruitment dispatcher takes an event name; ``EVENT_TEMPLATE`` maps it to
# the code.
EVENT_DISPATCHERS = frozenset({"notify_sync", "_async_handle"})

# Defines the functions above and calls them with whatever code it was given:
# no list of codes would mean anything there.
NOTIFICATION_SERVICE = "app/modules/notification/service.py"

# Codes dispatched today with no template behind them: nothing reaches the
# recipient, every such call is a 0 and a line in the error log. Seeding a code
# (or dropping its mapping) takes its line out of here; a new line here is never
# the fix.
UNSEEDED_TEMPLATE_CODES: frozenset[str] = frozenset()


def template_dispatch_calls(base: str) -> list[tuple[str, str, str | None]]:
    """Every call of a ``TEMPLATE_DISPATCHERS`` function under ``backend/<base>``.

    One ``(site, function, literal)`` per call: ``site`` is
    ``<path>::<enclosing function>``, ``literal`` is the string the call names
    its template with, or ``None`` when that argument is anything but a
    string literal. ``NOTIFICATION_SERVICE`` itself is left out.
    """
    files = sorted((BACKEND_DIR / base).rglob("*.py"))
    assert files, f"nothing to scan under backend/{base}"
    calls: list[tuple[str, str, str | None]] = []

    def walk(node: ast.AST, path: str, scope: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = node.name
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in TEMPLATE_DISPATCHERS:
                keyword, index = TEMPLATE_DISPATCHERS[name]
                arg = next(
                    (kw.value for kw in node.keywords if kw.arg == keyword), None
                )
                if arg is None and index is not None and len(node.args) > index:
                    arg = node.args[index]
                literal = (
                    arg.value
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                    else None
                )
                calls.append((f"{path}::{scope}", name, literal))
        for child in ast.iter_child_nodes(node):
            walk(child, path, scope)

    for file in files:
        path = file.relative_to(BACKEND_DIR).as_posix()
        if path != NOTIFICATION_SERVICE:
            walk(ast.parse(file.read_text(encoding="utf-8")), path, "<module>")
    return calls


def test_called_notification_templates_are_seeded(migrated_engine) -> None:
    """HRP-1402: every template code the code dispatches has an ``en`` row.

    The notification service answers a code no migration seeded with nothing
    and a line in the error log - in production, after the fact. This finds it
    before:
    each call of a ``TEMPLATE_DISPATCHERS`` function under ``backend/app`` is
    resolved to its template code, and the code must be in
    ``notification_templates`` for ``en`` (the fallback row every other locale
    leans on) once the migrations have run.

    A call that names its template with a string literal is read as is. Any
    other call is listed in ``computed`` below with the codes it can pass, and
    the list is a two-way ratchet: a new such call is red until it is listed,
    a listed one that is gone is red until it is removed. The codes dispatched
    without a template today are pinned in ``UNSEEDED_TEMPLATE_CODES`` under
    the same two-way rule.

    A seeded code nothing here dispatches is not a failure: templates are
    reached by other roads too (see the limits).

    Known limits:

    - calls are found by function name: an alias (``import ... as``) or the
      function handed on as a reference is not seen (none today);
    - queries on ``NotificationTemplate`` itself are not scanned: the demo
      seed (``demo/seed.py``) and the invoice letter (``invoice_issued`` in
      ``ee/tasks.py`` and ``ee/service.py``);
    - calls inside ``NOTIFICATION_SERVICE`` are left out, so a code named by a
      literal there would not be seen (none today);
    - a site is ``<path>::<innermost function>``: computed calls that share
      one share a ``computed`` entry, and nothing checks that the entry names
      every code such a call can pass;
    - ``backend/ee`` is not scanned here (this file ships to the public repo
      without it); ``tests/unit/ee/test_notification_templates_ee.py`` pins
      that nothing there dispatches;
    - where ``migrations/versions/ee`` exists its migrations run as well, so a
      code under ``backend/app`` that only an enterprise migration seeds is
      red in the community checkout only.
    """
    from app.core.event_notifications import EVENT_NOTIFICATION_MAP
    from app.modules.ai_workforce.service import OWNER_NEEDED_TEMPLATE
    from app.modules.public_check.service import CONFIRM_TEMPLATE, MAGIC_TEMPLATE
    from app.modules.recruitment.notifications import EVENT_TEMPLATE

    # State of the code at HRP-1402, not a target: site -> codes it can pass.
    computed: dict[str, tuple[str, ...]] = {
        # The code is looked up by the employee event type.
        "app/core/event_notifications.py::on_employee_event": tuple(
            EVENT_NOTIFICATION_MAP.values()
        ),
        # The code is picked by the lifecycle event and the recipient's role;
        # the call is the bell row, the letter beside it is no template.
        "app/modules/assessment/service.py::_send_role_email": (
            "assessment.self_evaluate",
            "assessment.manager_evaluate",
            "assessment.evaluate_employee",
            "assessment.self_completed",
            "assessment.manager_completed",
            "assessment.self_cancelled",
            "assessment.manager_cancelled",
            "assessment.peer_cancelled",
        ),
        # Module constants: which letter the address is due, then the one place
        # that fetches it.
        "app/modules/public_check/service.py::save_check": (CONFIRM_TEMPLATE,),
        "app/modules/public_check/service.py::request_link": (
            CONFIRM_TEMPLATE,
            MAGIC_TEMPLATE,
        ),
        "app/modules/public_check/service.py::_mail": (
            CONFIRM_TEMPLATE,
            MAGIC_TEMPLATE,
        ),
        # Its two callers name the code; the preview is rendered here.
        "app/modules/talent_market/candidate_service.py::_reply_context": (
            "talent_market.reaction_gap",
            "talent_market.plan_requested",
        ),
        # The recruitment dispatcher, by request and by task: the event has
        # been mapped already.
        "app/modules/recruitment/notifications.py::_async_dispatch": tuple(
            EVENT_TEMPLATE.values()
        ),
        "app/modules/recruitment/notifications.py::notify_sync": tuple(
            EVENT_TEMPLATE.values()
        ),
        # A module constant, shared with the bell preview rendered beside it.
        "app/modules/ai_workforce/service.py::_notify_owner_needed": (
            OWNER_NEEDED_TEMPLATE,
        ),
        # The event name is built from the analysis mode and the outcome.
        # Whichever it builds, the code comes out of EVENT_TEMPLATE, so all of
        # its codes are checked; test_hrp494_analysis_notifications.py drives
        # the real path per mode to pin the names.
        "app/modules/recruitment/tasks/analysis.py::_notify_analysis_result": tuple(
            EVENT_TEMPLATE.values()
        ),
    }
    assert all(computed.values()), "a `computed` entry names at least one code"

    called: dict[str, set[str]] = {}  # template code -> sites that dispatch it
    unmapped: list[str] = []
    computed_sites: set[str] = set()
    for site, function, literal in template_dispatch_calls("app"):
        if literal is None:
            computed_sites.add(site)
            codes: tuple[str, ...] = computed.get(site, ())
        elif function not in EVENT_DISPATCHERS:
            codes = (literal,)
        elif literal in EVENT_TEMPLATE:
            codes = (EVENT_TEMPLATE[literal],)
        else:
            unmapped.append(f"{site}: {literal}")
            continue
        for code in codes:
            called.setdefault(code, set()).add(site)

    assert not unmapped, (
        "Recruitment events dispatched without an entry in EVENT_TEMPLATE - "
        "the dispatcher drops them with a warning:\n"
        + "\n".join(f"  - {line}" for line in sorted(unmapped))
    )
    unlisted = sorted(computed_sites - set(computed))
    assert not unlisted, (
        "Calls that do not name their template with a string literal. Pass "
        "the literal, or add the site to `computed` in this test with the "
        "codes it can pass:\n" + "\n".join(f"  - {site}" for site in unlisted)
    )
    stale = sorted(set(computed) - computed_sites)
    assert not stale, (
        "`computed` lists calls that are gone or name a literal now - remove "
        "them:\n" + "\n".join(f"  - {site}" for site in stale)
    )

    with migrated_engine.connect() as conn:
        seeded = set(
            conn.execute(
                sa.text("SELECT code FROM notification_templates WHERE locale = 'en'")
            ).scalars()
        )
    missing = set(called) - seeded
    unseeded = sorted(missing - UNSEEDED_TEMPLATE_CODES)
    assert not unseeded, (
        "Template codes the code dispatches that no migration seeds for `en` "
        "(the call reaches nobody: it returns 0 and leaves a line in the log). "
        "Seed the template with ON CONFLICT (code, locale):\n"
        + "\n".join(
            f"  - {code}  <- {', '.join(sorted(called[code]))}" for code in unseeded
        )
    )
    healed = sorted(UNSEEDED_TEMPLATE_CODES - missing)
    assert not healed, (
        "UNSEEDED_TEMPLATE_CODES lists codes that are seeded now or no longer "
        "dispatched - remove them:\n" + "\n".join(f"  - {code}" for code in healed)
    )


# ---------------------------------------------------------------------------
# assessment.peer_cancelled (HRP-1422)
# ---------------------------------------------------------------------------

PEER_CANCELLED = "assessment.peer_cancelled"


@pytest.fixture
def peer_cancelled(migrated_engine):
    """A connection rolled back afterwards, and the migrations that seed the
    code: the core one, then the enterprise one where the checkout has it."""
    versions = BACKEND_DIR / "migrations" / "versions"
    paths = [versions / "hrp1422peer_peer_cancelled_template.py"]
    if (versions / "ee").is_dir():
        paths.append(versions / "ee" / "ee037_peer_cancelled_ru_template.py")
    modules = []
    for path in paths:
        spec = importlib.util.spec_from_file_location(path.stem, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules.append(module)
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            with Operations.context(MigrationContext.configure(conn)):
                yield conn, modules
        finally:
            tx.rollback()


def _peer_cancelled_rows(conn: sa.Connection) -> dict[str, tuple[str, str, str]]:
    return {
        locale: (subject, body, kind)
        for locale, subject, body, kind in conn.execute(
            sa.text(
                "SELECT locale, subject_template, body_template, notification_type "
                "FROM notification_templates WHERE code = :code"
            ),
            {"code": PEER_CANCELLED},
        )
    }


def test_peer_cancelled_is_seeded_in_every_locale_of_the_build(peer_cancelled) -> None:
    from jinja2 import Template

    conn, modules = peer_cancelled
    rows = _peer_cancelled_rows(conn)
    assert set(rows) == {"en", "de"} | ({"ru"} if len(modules) == 2 else set())
    assert {kind for _, _, kind in rows.values()} == {"assessment"}
    assert rows["en"][0] == "Evaluation cancelled"
    body = Template(rows["en"][1])
    assert body.render(employee_name="Ada") == "The evaluation of Ada was cancelled."
    assert body.render(employee_name=None) == "The evaluation was cancelled."
    for _, text, _ in rows.values():
        assert "Ada" in Template(text).render(employee_name="Ada")
        assert "None" not in Template(text).render(employee_name=None)


def test_peer_cancelled_seed_keeps_a_template_that_is_already_there(
    peer_cancelled,
) -> None:
    conn, modules = peer_cancelled
    conn.execute(
        sa.text(
            "UPDATE notification_templates SET subject_template = 'Ours', "
            "body_template = 'Our text' WHERE code = :code"
        ),
        {"code": PEER_CANCELLED},
    )
    before = _peer_cancelled_rows(conn)
    for module in modules:
        module.upgrade()
    assert _peer_cancelled_rows(conn) == before


def test_peer_cancelled_downgrades_past_sent_rows_and_backfills_nothing(
    peer_cancelled,
) -> None:
    conn, modules = peer_cancelled

    def add(table: str, **values: Any) -> Any:
        names = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        return conn.execute(
            sa.text(f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING id"),
            values,
        ).scalar_one()

    def bell_rows() -> int:
        return conn.execute(sa.text("SELECT count(*) FROM notifications")).scalar_one()

    tenant = add("tenants", name="P", slug="p-hrp1422")
    peer = add(
        "users",
        email="peer-hrp1422@test.com",
        password_hash="x",
        first_name="P",
        last_name="P",
        tenant_id=tenant,
    )
    employee = add("employees", user_id=peer, tenant_id=tenant, hire_date="2024-01-15")
    status = conn.execute(
        sa.text("SELECT id FROM assessment_statuses WHERE code = 'cancelled'")
    ).scalar_one()
    kind = conn.execute(
        sa.text("SELECT id FROM assessment_types WHERE code = '360'")
    ).scalar_one()
    assessment = add(
        "assessments",
        title="Old",
        tenant_id=tenant,
        employee_id=employee,
        initiator_id=peer,
        status_id=status,
        type_id=kind,
    )
    add("assessment_participants", assessment_id=assessment, user_id=peer, role="peer")
    for template in conn.execute(
        sa.text("SELECT id FROM notification_templates WHERE code = :code"),
        {"code": PEER_CANCELLED},
    ).scalars():
        add("notifications", template_id=template, recipient_id=peer, tenant_id=tenant)
    assert bell_rows() == len(_peer_cancelled_rows(conn))

    for module in reversed(modules):
        module.downgrade()
    assert (bell_rows(), _peer_cancelled_rows(conn)) == (0, {})

    for module in modules:
        module.upgrade()
    assert len(_peer_cancelled_rows(conn)) == len(modules) + 1
    assert bell_rows() == 0
