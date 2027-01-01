"""HRP-1381: ``hrp1380fill`` puts the newest role of the resume into the
position column that still holds the parser's value. On a database built by
``alembic upgrade heads``, inside a transaction that is rolled back."""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.modules.recruitment.candidate_service import _last_position_from_parsed

from tests.unit.test_hrp1325_bot_migrations import _migration
from tests.unit.test_schema_drift import migrated_engine as _migrated_engine

migrated_engine = _migrated_engine
pytestmark = pytest.mark.migrations

EDITED = datetime.now(UTC) - timedelta(days=30)


class _Candidates:
    def __init__(self, conn: sa.Connection) -> None:
        self.conn = conn
        self.migration = _migration("hrp1380fill_candidate_position")
        slug = f"hrp1381-{uuid.uuid4().hex[:10]}"
        self.tenant = conn.execute(
            sa.text("INSERT INTO tenants (name, slug) VALUES (:s, :s) RETURNING id"),
            {"s": slug},
        ).scalar_one()

    def add(self, column: str | None, resume, source: str | None = None) -> uuid.UUID:
        return self.conn.execute(
            sa.text(
                "INSERT INTO candidates (tenant_id, full_name, current_position,"
                " parsed_resume_jsonb, source, updated_at) VALUES"
                " (:t, 'Ada', :p, CAST(:r AS jsonb), :s, :u) RETURNING id"
            ),
            {
                "t": self.tenant,
                "p": column,
                "r": None if resume is None else json.dumps(resume),
                "s": source,
                "u": EDITED,
            },
        ).scalar_one()

    def upgrade(self) -> None:
        with Operations.context(MigrationContext.configure(self.conn)):
            self.migration.upgrade()

    def row(self, candidate: uuid.UUID) -> tuple:
        return tuple(
            self.conn.execute(
                sa.text(
                    "SELECT current_position, updated_at FROM candidates WHERE id = :i"
                ),
                {"i": candidate},
            ).one()
        )

    def after(self, column: str | None, resume, source: str | None = None):
        """The column after the migration. ``updated_at``, the ETag of the
        card, moves together with the column and only with it."""
        candidate = self.add(column, resume, source)
        self.upgrade()
        position, updated_at = self.row(candidate)
        assert (updated_at > EDITED) == (position != column)
        return position


@pytest.fixture
def candidates(migrated_engine):
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            yield _Candidates(conn)
        finally:
            tx.rollback()


def _resume(*entries, top="Engineer") -> dict:
    return {"current_position": top, "experience": list(entries)}


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"position": "CTO", "title": "Lead", "role": "Dev"}, "CTO"),
        ({"title": "Lead", "role": "Dev"}, "Lead"),
        ({"position": " \t\n", "title": "Lead"}, "Lead"),
        ({"position": 7, "title": "Lead"}, "Lead"),
        ({"position": " \t\r\n\xa0CTO \n"}, "CTO"),
        ({"position": "x" * 300}, "x" * 255),
        ({"position": "x" * 254 + " yz"}, "x" * 254),
    ],
)
def test_a_column_with_the_parser_value_takes_the_newest_role(
    candidates, entry, expected
):
    """Also a resume nobody edited, parsed with two different positions."""
    resume = _resume(entry, {"position": "Engineer"})
    assert candidates.after("Engineer", resume) == expected
    role = _last_position_from_parsed(resume)
    assert role is not None and role[:255].strip() == expected


def test_the_column_is_compared_with_the_cut_parser_value(candidates):
    resume = _resume({"position": "CTO"}, top="x" * 300)
    assert candidates.after("x" * 255, resume) == "CTO"


@pytest.mark.parametrize(
    ("column", "top"),
    [
        ("Engineer", " Engineer\t"),
        ("Engineer", "\r\nEngineer\n"),
        ("\tEngineer \n", "Engineer"),
    ],
)
def test_blanks_at_the_ends_are_not_a_correction(candidates, column, top):
    assert candidates.after(column, _resume({"position": "CTO"}, top=top)) == "CTO"


def test_a_role_that_differs_in_blanks_only_is_the_same_role(candidates):
    assert candidates.after(" CTO", _resume({"position": "CTO"}, top=" CTO")) == " CTO"


def test_a_column_corrected_by_hand_stays(candidates):
    assert candidates.after("Architect", _resume({"position": "CTO"})) == "Architect"


def test_a_blank_column_is_not_an_empty_one(candidates):
    """The list would show the blank: only an empty column falls back."""
    assert candidates.after(" ", _resume({"position": "CTO"}, top=" ")) == "CTO"


@pytest.mark.parametrize("column", [None, ""])
@pytest.mark.parametrize("top", ["Engineer", ""])
def test_an_empty_column_stays_empty(candidates, column, top):
    assert candidates.after(column, _resume({"position": "CTO"}, top=top)) == column


@pytest.mark.parametrize(
    "resume",
    [
        None,
        [],
        "Engineer",
        {},
        {"experience": [{"position": "CTO"}]},
        {"current_position": None, "experience": [{"position": "CTO"}]},
        {"current_position": "Engineer"},
        {"current_position": "Engineer", "experience": None},
        {"current_position": "Engineer", "experience": "CTO"},
        {"current_position": "Engineer", "experience": {"position": "CTO"}},
        _resume(),
        _resume("CTO"),
        _resume(None),
        _resume(["CTO"]),
        _resume({"company": "Acme"}),
        _resume({"company": "Acme"}, {"position": "CTO"}),
        _resume({"position": " ", "title": "", "role": "\n"}),
        _resume({"position": 7}),
        _resume({"position": {"name": "CTO"}}),
        _resume({"position": ["CTO"]}),
    ],
)
def test_a_resume_without_a_role_changes_nothing(candidates, resume):
    assert candidates.after("Engineer", resume) == "Engineer"


@pytest.mark.parametrize(
    "entry",
    [
        {"role": "Dev"},
        {"position": None, "role": "Dev"},
        {"position": " \t\n", "title": "", "role": "Dev"},
        {"position": 7, "title": None, "role": "Dev"},
    ],
)
def test_the_legacy_role_key_changes_nothing(candidates, entry):
    """The list showed the column for such an entry, never the key."""
    assert candidates.after("Engineer", _resume(entry)) == "Engineer"


@pytest.mark.parametrize(
    ("source", "expected"),
    [("internal", "Engineer"), ("upload", "CTO"), (None, "CTO")],
)
def test_an_internal_candidate_keeps_the_employee_position(
    candidates, source, expected
):
    assert (
        candidates.after("Engineer", _resume({"position": "CTO"}), source) == expected
    )


def test_an_erased_candidate_stays_erased(candidates):
    assert candidates.after(None, {"redacted": True}) is None


def test_a_second_run_changes_nothing(candidates):
    filled = candidates.add("Engineer", _resume({"position": "CTO"}))
    corrected = candidates.add("Architect", _resume({"position": "CTO"}))
    candidates.upgrade()
    assert candidates.row(filled)[0] == "CTO"
    # now() stands still inside the transaction: put the mark back.
    candidates.conn.execute(
        sa.text("UPDATE candidates SET updated_at = :u WHERE id = :i"),
        {"u": EDITED, "i": filled},
    )
    candidates.upgrade()
    assert candidates.row(filled) == ("CTO", EDITED)
    assert candidates.row(corrected) == ("Architect", EDITED)


def test_the_downgrade_leaves_the_column(candidates):
    candidate = candidates.add("CTO", _resume({"position": "CTO"}))
    candidates.migration.downgrade()
    assert candidates.row(candidate) == ("CTO", EDITED)


def test_the_migration_trims_what_python_trims():
    blanks = {chr(i) for i in range(sys.maxunicode + 1) if chr(i).isspace()}
    assert set(_migration("hrp1380fill_candidate_position").BLANKS) == blanks
