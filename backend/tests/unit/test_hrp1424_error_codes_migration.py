"""HRP-1424 (``hrp1424codes``): the two CHECKs of the sessions take every code
the models list - ``test_schema_drift`` compares no CHECKs - and the way back
folds the new codes into the old one. On a database built by ``alembic upgrade
heads``, inside a transaction that is rolled back."""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.modules.ai.runtime import REFUSAL_CODES
from app.modules.ai_competence_generation import models as compgen
from app.modules.work import models as work

from tests.unit.test_hrp1325_bot_migrations import _migration
from tests.unit.test_schema_drift import migrated_engine as _migrated_engine

migrated_engine = _migrated_engine
pytestmark = pytest.mark.migrations

OLD = "no_allowed_processor"
COMPGEN = "competence_generation_sessions"
WORK = "work_decomposition_sessions"
CODES = {COMPGEN: compgen.ERROR_CODES, WORK: work.ERROR_CODES}


class _Db:
    def __init__(self, conn: sa.Connection) -> None:
        self.conn = conn
        self.migration = _migration("hrp1424codes_ai_refusal_codes")
        slug = f"hrp1424-{uuid.uuid4().hex[:10]}"
        self.tenant = self.add("tenants", name=slug, slug=slug)
        self.user = self.add(
            "users",
            tenant_id=self.tenant,
            email=f"{slug}@test.com",
            password_hash="x",
            first_name="A",
            last_name="B",
        )
        self.process = self.add(
            "work_containers",
            tenant_id=self.tenant,
            type="process",
            title="Requests",
            catalog_version="v1.2",
        )

    def add(self, table: str, **values) -> uuid.UUID:
        names = ", ".join(values)
        marks = ", ".join(f":{name}" for name in values)
        return self.conn.execute(
            sa.text(f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING id"),
            values,
        ).scalar_one()

    def session(self, table: str, code: str | None) -> uuid.UUID:
        own = (
            {"scope": "whole_base"}
            if table == COMPGEN
            else {"container_id": self.process, "prompt_version": "v1"}
        )
        return self.add(
            table,
            tenant_id=self.tenant,
            user_id=self.user,
            status="error",
            error_code=code,
            **own,
        )

    def code(self, table: str, row: uuid.UUID) -> str | None:
        return self.conn.execute(
            sa.text(f"SELECT error_code FROM {table} WHERE id = :i"), {"i": row}
        ).scalar_one()

    def run(self, step: str) -> None:
        with Operations.context(MigrationContext.configure(self.conn)):
            getattr(self.migration, step)()


@pytest.fixture
def old(migrated_engine):
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            yield _Db(conn)
        finally:
            tx.rollback()


@pytest.mark.parametrize("table", CODES)
def test_every_code_of_the_model_is_one_the_table_takes(old, table):
    assert {OLD, *REFUSAL_CODES} <= set(CODES[table])
    for code in (*CODES[table], None):
        old.session(table, code)


@pytest.mark.parametrize("table", CODES)
def test_an_unknown_code_is_refused(old, table):
    with pytest.raises(sa.exc.IntegrityError, match="error_code"):
        old.session(table, "ai_something_else")


@pytest.mark.parametrize("table", CODES)
def test_the_way_back_and_forth(old, table):
    """Back: the new codes become the old one and nothing else changes.
    Forth: no row is rewritten."""
    rows = {code: old.session(table, code) for code in (*CODES[table], None)}
    back = {code: OLD if code in REFUSAL_CODES else code for code in rows}
    for step in ("downgrade", "upgrade"):
        old.run(step)
        assert {code: old.code(table, row) for code, row in rows.items()} == back


@pytest.mark.parametrize("code", REFUSAL_CODES)
@pytest.mark.parametrize("table", CODES)
def test_the_previous_release_does_not_take_the_new_codes(old, table, code):
    old.run("downgrade")
    with pytest.raises(sa.exc.IntegrityError, match="error_code"):
        old.session(table, code)
