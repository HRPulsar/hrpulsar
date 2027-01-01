"""Guard: global reference rows are written in ``tests/conftest.py`` only.

HRP-1388. ``assessment_statuses`` and ``assessment_types`` have no tenant and
a unique ``code``, and the suite shares one database without rollback: a test
that "finds or creates" a row decides its values for every test after it in
the process. ``change_status`` compares ``sequence``, so one file creating
``done`` at 5 next to another's ``on_review`` at 5 turned every later
on_review -> done transition into a 400 — fixed three times in three months,
each time in a different file. conftest now seeds both tables once, right
after ``create_all``; a test takes a row from the ``assessment_statuses`` /
``assessment_types`` fixtures or selects it by code.

Three checks hold that:

- the AST scan here counts, per file, the calls that can write such a row:
  the model called as a constructor, and the model handed to any call that is
  not a plain read — ``insert(Model)``, or a helper that builds
  ``model(**kw)`` from the class it is given. Outside conftest there must be
  none, with no exceptions;
- the two fixtures in conftest compare what they read with the seed. That
  catches what an AST cannot see: an import alias, ``Model.__table__``, raw
  SQL, an UPDATE or a DELETE;
- ``test_reference_seed_is_what_the_migrations_leave`` in
  ``test_schema_drift.py`` compares the seed with a database built by
  ``alembic upgrade heads``, so a migration that adds or re-sequences a
  status cannot leave the suite on the old values. It lives there because
  that file is the one every ``-m migrations`` run already names.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parents[1]

GLOBAL_REFERENCE_MODELS = frozenset({"AssessmentStatus", "AssessmentType"})

# Calls that only read through the class they are given. Any other call that
# receives one of the models counts as a write site.
READ_ONLY_CALLS = frozenset(
    {"select", "select_from", "get", "join", "outerjoin", "aliased", "isinstance"}
)

# The one place that seeds them.
SEED_HOME = "conftest.py"


def _name(node: ast.AST) -> str | None:
    """``Model`` for both the bare name and ``module.Model``."""
    return getattr(node, "id", getattr(node, "attr", None))


def _write_sites(source: str, models: frozenset[str]) -> int:
    count = 0
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        callee = _name(node.func)
        if callee in models:
            count += 1
        elif callee not in READ_ONLY_CALLS:
            arguments = [*node.args, *(kw.value for kw in node.keywords)]
            count += any(_name(arg) in models for arg in arguments)
    return count


def _write_sites_by_file() -> dict[str, int]:
    found = {}
    for path in TESTS_DIR.rglob("*.py"):
        rel = path.relative_to(TESTS_DIR).as_posix()
        source = path.read_text(encoding="utf-8")
        sites = _write_sites(source, GLOBAL_REFERENCE_MODELS)
        if sites and rel != SEED_HOME:
            found[rel] = sites
    return found


def assert_every_model_is_seen() -> None:
    """The seed writes each model, so a model with no write there is a name
    the scan no longer finds anywhere."""
    seed = (TESTS_DIR / SEED_HOME).read_text(encoding="utf-8")
    unseen = sorted(
        model
        for model in GLOBAL_REFERENCE_MODELS
        if not _write_sites(seed, frozenset({model}))
    )
    assert not unseen, (
        f"{SEED_HOME} does not write {unseen}: the model was renamed or its seed "
        "moved. Update GLOBAL_REFERENCE_MODELS or SEED_HOME, or this check "
        "passes on any write of it."
    )


def test_reference_rows_are_written_only_in_conftest():
    assert_every_model_is_seen()
    found = _write_sites_by_file()
    assert not found, (
        "write sites of a global reference row "
        f"({', '.join(sorted(GLOBAL_REFERENCE_MODELS))}) outside {SEED_HOME}: "
        f"{found}. conftest seeds these tables once — take the row from the "
        "assessment_statuses / assessment_types fixtures or select it by code. "
        "A call that only reads belongs in READ_ONLY_CALLS."
    )


@pytest.mark.parametrize(
    ("source", "sites"),
    [
        ('AssessmentStatus(code="done")', 1),
        ('models.AssessmentType(code="self")', 1),
        ("insert(AssessmentStatus)", 1),
        ('_ensure(db, model=AssessmentType, code="self")', 1),
        ('select(AssessmentStatus).where(AssessmentStatus.code == "done")', 0),
        ("db.get(AssessmentStatus, status_id)", 0),
        ("select(Assessment).join(AssessmentStatus)", 0),
    ],
)
def test_write_sites_tell_a_write_from_a_read(source, sites):
    assert _write_sites(source, GLOBAL_REFERENCE_MODELS) == sites


@pytest.mark.parametrize("renamed", sorted(GLOBAL_REFERENCE_MODELS))
def test_one_renamed_model_is_enough_to_fail(renamed, monkeypatch):
    models = GLOBAL_REFERENCE_MODELS - {renamed} | {f"Old{renamed}"}
    monkeypatch.setitem(globals(), "GLOBAL_REFERENCE_MODELS", models)
    with pytest.raises(AssertionError, match=f"does not write .*Old{renamed}"):
        assert_every_model_is_seen()
