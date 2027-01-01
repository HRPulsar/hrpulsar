"""HRP-1386: "is this person assessed on this competence?" - one table, five readers.

Five places answer that question from the same rows (architecture review of
24.12.2026, sections 3.2 and 5):

* ``card``            - ``employee/issues.py``: the competence-gap cohort behind
  the employee card, the list badges and the dashboard queue;
* ``my_loop``         - ``analytics/service.py::my_loop``: the personal loop;
* ``coverage``        - ``work/coverage.py::_human_layer``: who can do a step;
* ``talent_market``   - ``talent_market/matching.py``: the auto-pool match;
* ``competences_tab`` - ``employee/competence_overview.py``: the Competences
  tab of the employee page.

Each row of ``TABLE`` is one dataset in the database - one person, one
competence, the listed results - and every place is asked about that same
dataset.

Decision B1 (28.12.2026, HRP-1419): a person's gap is the latest scored result
of each competence, at or below the bar stored on its assessment. The card, the
personal loop and the dashboard follow it through ``issues.latest_scored`` and
``issues.is_gap``. Where a place still answers otherwise, the comment on the
row says whether that stays by the decision (the talent market's Match%, the
levels and the answers of the Competences tab, a competence switched off in
Coverage). Coverage reads the same rule (``coverage._latest_results``).

Unless a row says otherwise, every bar in the dataset is 70 - the snapshot on
each assessment, the passing score of the grade behind the person's position,
the Match% of the talent card - so a row moves one thing at a time.
Deliberately not a product default (75 where an assessment or a grade stores no
score, 80 for a talent card): a place that stops reading its source and falls
back to the constant moves its cells.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.modules.analytics import service as analytics
from app.modules.assessment.models import (
    AnswerOption,
    AnswerScale,
    Assessment,
    AssessmentAnswer,
    AssessmentCompetence,
    AssessmentParticipant,
    AssessmentResult,
)
from app.modules.competence.models import Competence, Indicator, SkillLevel
from app.modules.dictionary.models import DictionaryItem
from app.modules.employee import issues
from app.modules.employee.competence_overview import compute_competence_overview
from app.modules.grade_system.models import GradeCompetenceLink, GradeSpecialization
from app.modules.position.models import Position
from app.modules.talent_market import matching
from app.modules.talent_market.models import TalentCard, TalentCardCompetence
from app.modules.work import coverage
from sqlalchemy import delete

from tests.unit.test_coverage_matching import (  # noqa: F401
    _competence,
    _employee,
    seeded,
)

# Coverage reads people through the capability catalog.
pytestmark = pytest.mark.usefixtures("seeded")

BAR = 70
CODE = "P6"
DAY = datetime(2026, 6, 1, tzinfo=UTC)
# Marks a result whose percent is stored with no answer rows behind it.
BARE = "no answers"
# Marks a result on the other competence, the one no place is asked about.
OTHER = "the other competence"
# Marks a result measured one level below the one the position expects.
LOWER = "a lower level"
# Marks an assessment that stored no bar.
NO_BAR = "no bar"


# --- The dataset -------------------------------------------------------------


async def _position(w, bar: int, comp: Competence) -> Position:
    """A position whose grade matrix expects ``comp`` at the dataset's level
    and passes it at ``bar``."""
    suffix = uuid.uuid4().hex[:6]
    spec = DictionaryItem(
        type="specialization", title=f"Spec {suffix}", tenant_id=w.tenant.id
    )
    grade = DictionaryItem(type="grade", title=f"Grade {suffix}", tenant_id=w.tenant.id)
    w.db.add_all([spec, grade])
    await w.db.flush()
    gs = GradeSpecialization(
        tenant_id=w.tenant.id,
        grade_id=grade.id,
        specialization_id=spec.id,
        salary_currency="EUR",
        passing_score=bar,
    )
    w.db.add(gs)
    await w.db.flush()
    pos = Position(
        tenant_id=w.tenant.id,
        title=f"Pos {suffix}",
        source="manual",
        specialization_id=spec.id,
        grade_id=grade.id,
    )
    w.db.add_all(
        [
            GradeCompetenceLink(
                grade_specialization_id=gs.id,
                competence_id=comp.id,
                skill_level_id=w.level.id,
            ),
            pos,
        ]
    )
    await w.db.commit()
    return pos


@pytest.fixture
async def world(db, tenant, user, assessment_statuses, assessment_types):
    """One person on a position that expects one competence, and a talent
    card that requires it - all three bars at ``BAR``."""
    comp = await _competence(db, tenant.id, [CODE])
    other = await _competence(db, tenant.id, [])
    level = SkillLevel(tenant_id=tenant.id, title="Working", sort_index=1)
    lower = SkillLevel(tenant_id=tenant.id, title="Basic", sort_index=0)
    # One option of weight 100: an answer's score is its percent, so the
    # per-level breakdown of an assessment equals its stored result.
    scale = AnswerScale(title="Percent", tenant_id=tenant.id)
    db.add_all([level, lower, scale])
    await db.flush()
    card = TalentCard(
        tenant_id=tenant.id,
        title="Vacancy",
        card_type="vacancy",
        author_id=user.id,
        start_date=date(2026, 1, 1),
        match_percent=BAR,
    )
    db.add_all(
        [
            AnswerOption(scale_id=scale.id, title="Full", code="full", weight=100),
            card,
        ]
    )
    await db.flush()
    need = TalentCardCompetence(
        card_id=card.id, competence_id=comp.id, skill_level_id=level.id
    )
    db.add(need)
    await db.commit()
    w = SimpleNamespace(
        db=db,
        tenant=tenant,
        comp=comp,
        other=other,
        level=level,
        lower=lower,
        scale=scale,
        card=card,
        need=need,
        done=assessment_statuses["done"],
        kind=assessment_types["self"],
    )
    w.emp = await _employee(db, tenant, position=await _position(w, BAR, comp))
    return w


async def _result(w, percent: int | None, *marks: str, **attrs) -> None:
    """A done assessment of the person on the competence, bar snapshot ``BAR``,
    changed by ``marks``.

    The answer stands behind the score unless the mark is ``BARE``. An unscored
    result never has one: no usable answer is the state
    ``_recompute_assessment_results`` stores as a NULL percent."""
    comp = w.other if OTHER in marks else w.comp
    level = w.lower if LOWER in marks else w.level
    a = Assessment(
        tenant_id=w.tenant.id,
        employee_id=w.emp.id,
        type_id=w.kind.id,
        status_id=w.done.id,
        initiator_id=w.emp.user_id,
        scale_id=w.scale.id,
        passing_score=None if NO_BAR in marks else BAR,
        **attrs,
    )
    w.db.add(a)
    await w.db.flush()
    w.db.add_all(
        [
            AssessmentCompetence(
                assessment_id=a.id, competence_id=comp.id, skill_level_id=level.id
            ),
            AssessmentResult(
                assessment_id=a.id,
                competence_id=comp.id,
                avg_score=(percent or 0) / 100,
                percent=percent,
            ),
        ]
    )
    if percent is not None and BARE not in marks:
        indicator = Indicator(
            title="Does it",
            competence_id=comp.id,
            skill_level_id=level.id,
            tenant_id=w.tenant.id,
        )
        who = AssessmentParticipant(
            assessment_id=a.id, user_id=w.emp.user_id, role="self", is_completed=True
        )
        w.db.add_all([indicator, who])
        await w.db.flush()
        w.db.add(
            AssessmentAnswer(
                assessment_id=a.id,
                participant_id=who.id,
                indicator_id=indicator.id,
                score=percent,
            )
        )
    await w.db.commit()


# --- The five places ---------------------------------------------------------


async def _card(w) -> str:
    facts = await issues.collect_issue_facts(
        w.db, w.tenant.id, employee_ids={w.emp.id}, visible_employee_ids=None
    )
    gap = w.emp.id in issues.issue_cohorts(facts)["competence_gap"]
    return "gap" if gap else "no gap"


async def _my_loop(w) -> str:
    loop = await analytics.my_loop(
        w.db, w.tenant.id, w.emp.user_id, employee_id=w.emp.id
    )
    for answer, items in (
        ("gap", loop["stages"]["gaps"]["items"]),
        ("strength", loop["strengths"]["top"]),
    ):
        if any(i["competence_id"] == str(w.comp.id) for i in items):
            return answer
    return "none"


async def _coverage(w) -> str:
    people, _ = await coverage._human_layer(w.db, w.tenant.id, {CODE})
    for person in people:
        if person["id"] == w.emp.id:
            return next(
                g["state"] for g in person["grounds"] if g["competence_id"] == w.comp.id
            )
    return "none"


async def _talent_market(w) -> str:
    ok, score = await matching._employee_qualifies(
        w.db, w.card, w.emp.id, comp_rows=[w.need], spec_rows=[]
    )
    if score is None:
        return "no score"
    return "match" if ok else "no match"


async def _competences_tab(w) -> str:
    tab = await compute_competence_overview(w.db, w.tenant.id, w.emp)
    row = next(
        r
        for r in tab["current_position"] + tab["other"]
        if r["competence_id"] == w.comp.id
    )
    if row["percent"] is None:
        return "none"
    # The backend hands over the two numbers and the browser takes the
    # verdict: ``isCompetenceGap`` in frontend/src/lib/employee-issues.ts,
    # ``percent <= passing_score``. Spelled out here instead of borrowed from
    # ``issues.is_gap``, so a change to the backend rule moves only the cells
    # of the places that call it. The twin itself is held by
    # frontend/src/__tests__/employee-actions.test.ts (``isCompetenceGap``:
    # 75 at a bar of 75 is a gap, a null percent is not). This column pins
    # the copy below, not the TypeScript: when the rule changes there, the
    # copy is edited by hand.
    return "gap" if row["percent"] <= row["passing_score"] else "no gap"


PLACES = {
    "card": _card,
    "my_loop": _my_loop,
    "coverage": _coverage,
    "talent_market": _talent_market,
    "competences_tab": _competences_tab,
}


# --- The table ---------------------------------------------------------------


async def _moved_to_a_higher_bar(w) -> None:
    w.emp.position_id = (await _position(w, 90, w.comp)).id


async def _moved_off_the_competence(w) -> None:
    w.emp.position_id = (await _position(w, BAR, w.other)).id


async def _competence_switched_off(w) -> None:
    w.comp.is_active = False


def _row(
    name: str,
    results: list[tuple],
    answers: tuple[str, ...],
    *,
    ids_as_written: bool = False,
    then: Callable[[SimpleNamespace], Awaitable[None]] | None = None,
):
    """One row of the table.

    ``results`` - (percent, hour of the day it finished or None, *marks), in
    the order the rows were written. ``ids_as_written`` - whether the ids grow in
    that order or run against it: with two results it decides which of them
    "the higher id" names. ``then`` - what happened afterwards. ``answers`` -
    in the order of ``PLACES``."""
    return pytest.param(results, ids_as_written, then, answers, id=name)


TABLE = [
    _row(
        "below the bar",
        [(BAR - 1, 12)],
        ("gap", "gap", "below", "no match", "gap"),
    ),
    # Decided 28.12: a result exactly on the bar is a gap (``is_gap`` and its
    # frontend twin: ``percent <= bar``). The talent market stays: its bar is
    # Match%, which a score reaches.
    _row(
        "exactly on the bar",
        [(BAR, 12)],
        ("gap", "gap", "below", "match", "gap"),
    ),
    _row(
        "above the bar",
        [(BAR + 1, 12)],
        ("no gap", "strength", "assessed", "match", "no gap"),
    ),
    # The later finish wins in all five, though the 40 holds the higher id
    # in both rows and, in the second, is also the row written last.
    _row(
        "two results on one day, hours apart",
        [(40, 10), (90, 15)],
        ("no gap", "strength", "assessed", "match", "no gap"),
        ids_as_written=False,
    ),
    _row(
        "two results on one day, the later one written first",
        [(90, 15), (40, 10)],
        ("no gap", "strength", "assessed", "match", "no gap"),
        ids_as_written=True,
    ),
    # Decided 28.12: with the same finish time the higher id wins - the 40 in
    # the first row, the 90 in the second. The product stamps ``finished_at`` with
    # ``datetime.now(UTC)`` per assessment (both status-change paths of
    # assessment/service.py), so an identical finish time comes only from
    # rows written from outside - the demo seed off one shared ``now``
    # (demo/seed.py), an import, direct SQL.
    _row(
        "two results on one day, same finish time, ids against the writing",
        [(40, 12), (90, 12)],
        ("gap", "gap", "below", "no match", "gap"),
        ids_as_written=False,
    ),
    _row(
        "two results on one day, same finish time, ids as written",
        [(40, 12), (90, 12)],
        ("no gap", "strength", "assessed", "match", "no gap"),
        ids_as_written=True,
    ),
    # No divergence: a NULL percent is neither a gap nor a pass in any of the
    # five. What "no verdict" leaves behind is each place's own - no gap on
    # the card, only expected of the position in Coverage, no score in the
    # talent market, where the person stays out of the auto-pool as if never
    # assessed.
    _row(
        "a result without a percent",
        [(None, 12)],
        ("no gap", "none", "expected", "no score", "none"),
    ),
    # Decided 28.12: the bar is the snapshot on the assessment (70), whatever
    # the position expects now (90). The talent market reads neither: its bar
    # is the card's Match%. The growth zones of a group
    # (assessment/group_analytics.py, not one of the five places) judge
    # against the constant 75, and stay so.
    _row(
        "moved to a position with a higher bar",
        [(80, 12)],
        ("no gap", "strength", "assessed", "match", "no gap"),
        then=_moved_to_a_higher_bar,
    ),
    # Decided 28.12: an unscored result is skipped, so the failed one before it
    # still stands. The talent market stays as it is.
    _row(
        "an unscored result after a failed one",
        [(40, 10), (None, 15)],
        ("gap", "gap", "below", "no score", "gap"),
        ids_as_written=False,
    ),
    # Stays by the decision of 28.12: a percent stored with no answer rows
    # behind it (an assessment that holds only calibrated totals; rows written
    # by a seed or an import) is a verdict for the four places that read the
    # stored result. The Competences tab builds its rows from the per-level
    # breakdown of the answers, finds none and shows the competence as never
    # assessed.
    _row(
        "a score with no answers behind it",
        [(40, 12, BARE)],
        ("gap", "gap", "below", "no match", "none"),
    ),
    # HRP-1419: one without a finish date is the oldest, though the 90 holds
    # the higher id here and is the row touched last. The talent market used to
    # fail on this pair: it compared an aware date with a naive one.
    _row(
        "two results, the better one without a finish date",
        [(40, 12), (90, None)],
        ("gap", "gap", "below", "no match", "gap"),
        ids_as_written=True,
    ),
    # HRP-1419: the latest result of each competence, not the results of the
    # latest assessment.
    _row(
        "a gap, then an assessment of another competence only",
        [(40, 10), (90, 15, OTHER)],
        ("gap", "gap", "below", "no match", "gap"),
    ),
    # Decided 28.12, after the Competences tab: what a former position expected
    # and a competence switched off still count, until a new result. Coverage
    # stays: a competence switched off confirms no capability. The talent card
    # of this dataset requires the competence in every row.
    _row(
        "moved to a position without the competence, assessed there",
        [(40, 10), (90, 15, OTHER)],
        ("gap", "gap", "below", "no match", "gap"),
        then=_moved_off_the_competence,
    ),
    _row(
        "the competence is switched off",
        [(40, 12)],
        ("gap", "gap", "none", "no match", "gap"),
        then=_competence_switched_off,
    ),
    _row(
        "the competence is switched off, then an assessment without it",
        [(40, 10), (90, 15, OTHER)],
        ("gap", "gap", "none", "no match", "gap"),
        then=_competence_switched_off,
    ),
    _row(
        "expected of the position, never assessed",
        [],
        ("no gap", "none", "expected", "no score", "none"),
    ),
    # Stays by the decision of 28.12: the Competences tab and the talent market
    # take the result measured at the level they need, the other three the
    # latest at any level.
    _row(
        "failed at the expected level, passed later at a lower one",
        [(40, 10), (90, 15, LOWER)],
        ("no gap", "strength", "assessed", "no match", "gap"),
    ),
    # The default bar of 75, not the position's 70.
    _row(
        "an assessment that stored no bar",
        [(issues.DEFAULT_PASSING, 12, NO_BAR)],
        ("gap", "gap", "below", "match", "gap"),
    ),
    _row(
        "above the default bar of an assessment that stored none",
        [(issues.DEFAULT_PASSING + 1, 12, NO_BAR)],
        ("no gap", "strength", "assessed", "match", "no gap"),
    ),
]


async def _write(w, results, *, ids_as_written: bool = False) -> None:
    ids = sorted((uuid.uuid4() for _ in results), reverse=not ids_as_written)
    for n, (percent, hour, *marks) in enumerate(results):
        await _result(
            w,
            percent,
            *marks,
            id=ids[n],
            created_at=DAY - timedelta(days=1) + timedelta(minutes=n),
            finished_at=None if hour is None else DAY + timedelta(hours=hour),
        )


@pytest.mark.parametrize(("results", "ids_as_written", "then", "expected"), TABLE)
async def test_assessed_person_matrix(world, results, ids_as_written, then, expected):
    await _write(world, results, ids_as_written=ids_as_written)
    if then is not None:
        await then(world)
        await world.db.commit()

    answers = {place: await ask(world) for place, ask in PLACES.items()}

    assert answers == dict(zip(PLACES, expected, strict=True))


async def test_a_later_narrow_assessment_adds_its_own_verdict(world):
    """X failed, then an assessment of Y alone passed: a gap in X next to a
    strength in Y, while the assessed stage is still about the latest one."""
    await _write(world, [(40, 10), (90, 15, OTHER)])

    loop = await analytics.my_loop(
        world.db, world.tenant.id, world.emp.user_id, employee_id=world.emp.id
    )

    assert [i["competence_id"] for i in loop["stages"]["gaps"]["items"]] == [
        str(world.comp.id)
    ]
    assert [i["competence_id"] for i in loop["strengths"]["top"]] == [
        str(world.other.id)
    ]
    assert loop["stages"]["assessed"] == {
        "finished_at": (DAY + timedelta(hours=15)).isoformat(),
        "avg_percent": 90,
    }


async def test_a_deleted_competence_leaves_no_verdict(world):
    await _write(world, [(40, 12)])
    assert await _card(world) == "gap"

    await world.db.execute(delete(Competence).where(Competence.id == world.comp.id))
    await world.db.commit()

    assert await _card(world) == "no gap"
    assert await _my_loop(world) == "none"
    assert await _coverage(world) == "none"
    tab = await compute_competence_overview(world.db, world.tenant.id, world.emp)
    assert tab == {"current_position": [], "other": []}
