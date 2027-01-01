"""HRP-1395: a stored field of a step is named in the schemas, and every
other place reads it by name.

``service.STEP_FIELDS`` is read off ``StepUpdate``; a coverage row repeats
the ones ``CoverageStep`` declares (``coverage.ROW_STEP_FIELDS``); the public
check copies those its ``ResultStep`` declares. None of the lists is typed by
hand, so what is left to go wrong is a schema and the dict the code builds
for it drifting apart - silently, both ways: ``response_model`` drops a key
its schema lacks and fills a field that has a default where the code built
no key. The tests hold the keys to the fields and name the one that is off.

The values are pinned elsewhere for the row - the Coverage snapshots
(``test_coverage_snapshot.py``) hold every key of it - and here for the
public check, whose frozen step no other test reads whole.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

from app.modules.public_check import service as public_check
from app.modules.work import coverage, service
from app.modules.work.models import WorkStep
from app.modules.work.schemas import CoverageStep, StepCreate, StepRead
from pydantic import BaseModel

from tests.unit._work_factories import (
    _container,
    _step,
    no_mapping_enqueue,
    seeded,
)

__all__ = ["no_mapping_enqueue", "seeded"]


def _drift(built: Iterable[str], schema: type[BaseModel], what: str) -> list[str]:
    """What ``built``, the keys of ``what``, and the fields of ``schema`` do
    not share - one line a name, [] when they are the same set."""
    keys, fields = set(built), set(schema.model_fields)
    return [
        f"{schema.__name__}.{name} is declared, {what} has no such key"
        for name in sorted(fields - keys)
    ] + [
        f"{what} has the key {name!r}, {schema.__name__} does not declare it"
        for name in sorted(keys - fields)
    ]


async def test_a_step_is_read_with_the_fields_of_step_read(db, tenant, user, seeded):
    container = await _container(db, tenant, user)
    step = await _step(db, tenant, container, ["P1"])

    problems = _drift(step, StepRead, "a step as service._step_reads builds it")
    assert problems == [], "\n" + "\n".join(problems)


async def test_a_coverage_row_has_the_fields_of_coverage_step(db, tenant, user, seeded):
    container = await _container(db, tenant, user)
    await _step(db, tenant, container, ["P1"])

    result = await coverage.compute(db, tenant.id, container.id)
    computed = set(result["steps"][0])
    served = set(coverage.redact_people(result, visible=None)["steps"][0])

    problems = _drift(served, CoverageStep, "a coverage row as the router serves it")
    assert problems == [], "\n" + "\n".join(problems)
    # What ``compute`` leaves to ``redact_people``: the developable people are
    # counted after they are cut to the reader's scope, and the skill is named
    # to a reader who may open it.
    assert served - computed == {"developable_count", "bot_skill_id"}
    assert computed <= served


def test_every_step_field_is_a_column_of_the_step():
    """A step is read off its row by ``STEP_FIELDS``, which is every field of
    ``StepUpdate`` but one left out by name: a second field of the schema
    that is not stored would fail every read with an ``AttributeError`` that
    names the attribute, not where to leave it out."""
    columns = set(WorkStep.__table__.columns.keys())
    problems = [
        f"StepUpdate.{name} is not a column of {WorkStep.__tablename__}: leave it "
        "out of service.STEP_FIELDS as executor_employee_ids is"
        for name in sorted(set(service.STEP_FIELDS) - columns)
    ]
    assert problems == [], "\n" + "\n".join(problems)


def test_a_step_is_created_with_fields_it_is_read_by():
    """``create_step`` writes every field of ``StepCreate`` to the row, the
    codes apart; one that is not in ``STEP_FIELDS`` would be stored and never
    read back."""
    written = set(StepCreate.model_fields) - {"primitive_codes"}
    unread = sorted(written - set(service.STEP_FIELDS))
    assert unread == [], (
        f"StepCreate declares {unread}, StepUpdate does not: service.STEP_FIELDS "
        "is read off StepUpdate, so a step is not read by them"
    )


def test_the_public_check_freezes_what_its_result_declares_of_a_step():
    """Of what a coverage row repeats, the frozen step takes the fields
    ``ResultStep`` declares - not the code flag and the code's name - with
    the hours and the reason beside. Whole, so a field the copy loses shows:
    the stage and the business function have a default and would go unseen."""
    step = WorkStep(
        title="Reconcile the ledger",
        description="Match the bank lines to the entries",
        phase="Close",
        subject_area="finance",
        responsibility="formal",
        output_type="draft",
        hours_per_run=Decimal("1.50"),
        runs_per_year=12,
        by_code=True,
        code_name="Python",
    )
    row = {
        "position": 3,
        "codes": ["P1", "P5"],
        "hours_per_year": 18.0,
        "mode": "review_required",
    }
    catalog = {"P1": ("cognitive", "strong"), "P5": ("cognitive", "draft")}

    frozen = public_check._step(row, step, catalog)

    assert frozen.model_dump() == {
        "position": 3,
        "title": "Reconcile the ledger",
        "description": "Match the bank lines to the entries",
        "phase": "Close",
        "subject_area": "finance",
        "codes": ["P1", "P5"],
        "hours_per_run": 1.5,
        "runs_per_year": 12,
        "hours_per_year": 18.0,
        "reason": {
            "mode": "review_required",
            "codes": [],
            "responsibility": "formal",
            "output_type": "draft",
        },
    }
