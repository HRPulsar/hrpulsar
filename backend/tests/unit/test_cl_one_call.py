"""HRP-1293 (design part 5): one call to name a person per step. Until an
AI role takes a step in an AI lane there is nothing to check - the open
question is who does it - so the step asks for a checker only once a role
matches it. A step somebody answers for (``responsibility``) asks as before."""

from __future__ import annotations

from app.modules.work import coverage

from tests.unit.test_coverage_matching import _container, _row, _step
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded

no_mapping_enqueue = _quiet
seeded = _seeded


async def test_a_drafted_step_no_ai_role_takes_asks_for_no_checker(
    db, tenant, user, seeded
):
    """P13 alone: no AI role is built over it, so the step is a gap and its
    one call is the doer's."""
    c = await _container(db, tenant, user)
    step = await _step(db, tenant, c, ["P13"])
    row, result = await _row(db, tenant, c, step["id"])
    assert (row["mode"], row["agent"], row["verdict"]) == (
        "draft_then_review",
        None,
        "gap",
    )
    assert row["needs_accountable"] is False
    assert coverage.summary_of(result)["open"]["checkers"] == 0


async def test_the_same_step_with_an_ai_role_asks_for_a_checker(
    db, tenant, user, seeded
):
    c = await _container(db, tenant, user)
    step = await _step(db, tenant, c, ["P5"])
    row, result = await _row(db, tenant, c, step["id"])
    assert (row["mode"], row["agent"]["pack_code"], row["verdict"]) == (
        "draft_then_review",
        "drafting",
        "agent",
    )
    assert row["needs_accountable"] is True
    assert coverage.summary_of(result)["open"]["checkers"] == 1


async def test_a_step_somebody_answers_for_asks_without_a_role(
    db, tenant, user, seeded
):
    c = await _container(db, tenant, user)
    step = await _step(db, tenant, c, ["P13"], responsibility="formal")
    row, result = await _row(db, tenant, c, step["id"])
    assert (row["mode"], row["agent"]) == ("review_required", None)
    assert row["needs_accountable"] is True
    assert coverage.summary_of(result)["open"]["checkers"] == 1
