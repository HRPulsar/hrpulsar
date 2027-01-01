"""HRP-871: what a human match stands on - the competences behind the step's
capabilities, each with the score it was read off and the passing score of the
assessment that gave it (HRP-1419). The grounds ride on the matched person, so
the one place that hides a person from a reader hides the scores with them."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.modules.employee.issues import DEFAULT_PASSING
from app.modules.primitives import catalog_data
from app.modules.work import coverage, service
from app.modules.work.schemas import CoverageHuman, StepUpdate

from tests.unit.test_coverage_matching import (
    _competence,
    _container,
    _done,
    _employee,
    _position_expecting,
    _row,
    _step,
)
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_coverage_subject_area import _division, _place
from tests.unit.test_work_access import _person

# Re-exported under the names the tests below ask for: pytest resolves a
# fixture by the name it is bound to in this module.
no_mapping_enqueue = _quiet
seeded = _seeded


class TestGrounds:
    async def test_an_assessed_match_names_the_competence_and_the_score(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6", "P7"])
        emp = await _employee(db, tenant)
        assessment = await _done(db, tenant, emp, comp, 82)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["human"]["label"] == "assessed"
        assert row["human"]["grounds"] == [
            {
                "competence_id": comp.id,
                "title": comp.title,
                "state": "assessed",
                "percent": 82,
                # The assessment stored no bar: the default one.
                "passing_score": DEFAULT_PASSING,
                # HRP-1281: where a development plan for it would start.
                "assessment_id": assessment.id,
                # Only what this step asks for, not all the competence maps to.
                "codes": ["P6"],
            }
        ]

    async def test_the_grade_alone_is_no_match(self, db, tenant, user, seeded):
        """HRP-913: expected by the position, never assessed - nobody is
        named, so there are no grounds to show."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6"])
        position = await _position_expecting(db, tenant, comp, passing_score=60)
        await _employee(db, tenant, position=position)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["human"] is None
        assert row["candidates"] == []

    async def test_confirmed_grounds_come_first(self, db, tenant, user, seeded):
        """A code assessed through one competence and expected through
        another: the match stands on the assessment, listed first; the
        expectation follows without a score, and the score of the match is
        the assessed one alone (HRP-913)."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        expected = await _competence(db, tenant.id, ["P6"])
        proven = await _competence(db, tenant.id, ["P6"])
        other = await _competence(db, tenant.id, ["P8"])  # not this step's
        position = await _position_expecting(db, tenant, expected)
        emp = await _employee(db, tenant, position=position)
        await _done(db, tenant, emp, proven, 90)
        await _done(db, tenant, emp, other, 95)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["human"]["label"] == "assessed"
        assert row["human"]["score"] == 90
        assert [
            (g["competence_id"], g["state"], g["percent"])
            for g in row["human"]["grounds"]
        ] == [
            (proven.id, "assessed", 90),
            (expected.id, "expected", None),
        ]

    async def test_the_codes_of_a_ground_follow_the_catalog(
        self, db, tenant, user, seeded
    ):
        """HRP-1416: in the catalog's order, not in that of the links (stored
        here backwards) or of the letters (P10 before P2)."""
        c = await _container(db, tenant, user)
        codes = ["P2", "P6", "P10"]
        step = await _step(db, tenant, c, codes)
        comp = await _competence(db, tenant.id, codes[::-1])
        await _done(db, tenant, await _employee(db, tenant), comp, 90)
        row, _ = await _row(db, tenant, c, step["id"])
        [ground] = row["human"]["grounds"]
        assert ground["codes"] == codes

    async def test_a_failed_competence_shows_below_the_score(
        self, db, tenant, user, seeded
    ):
        """HRP-1281: a score under the passing one confirms nothing, so the
        match stands on the passed competence alone; the failed one follows
        it, marked ``below`` with its score - the drawer offers a
        development plan for it."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        failed = await _competence(db, tenant.id, ["P6"])
        passed = await _competence(db, tenant.id, ["P6"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, failed, 40)
        await _done(db, tenant, emp, passed, 80)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["human"]["score"] == 80
        assert [
            (g["competence_id"], g["state"], g["percent"])
            for g in row["human"]["grounds"]
        ] == [(passed.id, "assessed", 80), (failed.id, "below", 40)]

    async def test_an_assigned_executor_has_none(self, db, tenant, user, seeded):
        """The company named them; nothing was matched, nothing to explain."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, comp, 90)
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(executor_employee_ids=[emp.id])
        )
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["human"]["label"] == "assigned"
        assert "grounds" not in row["human"]
        assert CoverageHuman.model_validate(row["human"]).grounds == []


async def _ground(db, tenant, emp, comp) -> tuple:
    """What the layer says of one person's one competence."""
    people, _ = await coverage._human_layer(db, tenant.id, {"P6", "P7"})
    [ground] = [
        g
        for p in people
        if p["id"] == emp.id
        for g in p["grounds"]
        if g["competence_id"] == comp.id
    ]
    return ground["state"], ground["percent"], ground["passing_score"]


# HRP-1419. The bar of the person's grade; the results, oldest first, as
# (percent, the bar the assessment stored); the bar of the grade they are moved
# to afterwards; the ground; whether the match names them.
BARS = [
    pytest.param(None, [(69, 70)], None, ("below", 69, 70), False, id="under-the-bar"),
    pytest.param(None, [(70, 70)], None, ("below", 70, 70), False, id="on-the-bar"),
    pytest.param(None, [(71, 70)], None, ("assessed", 71, 70), True, id="over-the-bar"),
    pytest.param(
        None, [(None, 70)], None, ("expected", None, None), False, id="unscored"
    ),
    pytest.param(
        None,
        [(40, 70), (None, 70)],
        None,
        ("below", 40, 70),
        False,
        id="unscored-after-a-failure",
    ),
    pytest.param(
        70, [(80, 70)], 90, ("assessed", 80, 70), True, id="moved-to-a-higher-bar"
    ),
    pytest.param(
        60, [(65, 75)], None, ("below", 65, 75), False, id="the-grade-asks-less"
    ),
    pytest.param(
        80, [(78, 75)], None, ("assessed", 78, 75), True, id="the-grade-asks-more"
    ),
    pytest.param(60, [(75, None)], None, ("below", 75, 75), False, id="no-bar-stored"),
    pytest.param(
        80, [(76, None)], None, ("assessed", 76, 75), True, id="no-bar-stored-passed"
    ),
    # A stored 0 is a bar, not a missing one.
    pytest.param(None, [(1, 0)], None, ("assessed", 1, 0), True, id="a-bar-of-zero"),
    # The bar is that of the assessment that gave the latest result.
    pytest.param(
        None,
        [(80, 90), (80, 70)],
        None,
        ("assessed", 80, 70),
        True,
        id="passed-at-the-latest-bar",
    ),
]


class TestTheBar:
    @pytest.mark.parametrize(("grade", "results", "moved_to", "ground", "named"), BARS)
    async def test_a_result_is_held_against_the_bar_of_its_assessment(
        self, db, tenant, user, seeded, grade, results, moved_to, ground, named
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        position = await _position_expecting(db, tenant, comp, passing_score=grade)
        emp = await _employee(db, tenant, position=position)
        await _place(db, emp, await _division(db, tenant, "sales"))
        for n, (percent, bar) in enumerate(results):
            await _done(
                db,
                tenant,
                emp,
                comp,
                percent,
                days_ago=len(results) - n,
                passing_score=bar,
            )
        if moved_to is not None:
            stricter = await _position_expecting(
                db, tenant, comp, passing_score=moved_to
            )
            emp.position_id = stricter.id
            await db.commit()

        assert await _ground(db, tenant, emp, comp) == ground
        row, _ = await _row(db, tenant, c, step["id"])
        assert [p["employee_id"] for p in row["candidates"]] == [emp.id] * named
        assert row["verdict"] == ("human" if named else "gap")
        # Of the step's area and scored, yet no match: could be developed.
        below = ground[0] == "below"
        assert [p["employee_id"] for p in row["developable"]] == [emp.id] * below
        # The list to assign from says the same as the row.
        picker = await coverage.step_people(db, tenant.id, step["id"], visible=None)
        [offered] = [p for p in picker if p["employee_id"] == emp.id]
        assert offered["match_percent"] == (100 if named else 0)
        assert offered["expected"] is (ground[0] == "expected")

    async def test_each_competence_has_the_bar_of_its_own_assessment(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6", "P7"])
        judge = await _competence(db, tenant.id, ["P6"])
        talk = await _competence(db, tenant.id, ["P7"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, judge, 65, passing_score=60, days_ago=3)
        await _done(db, tenant, emp, talk, 85, passing_score=90, days_ago=2)
        assert await _ground(db, tenant, emp, judge) == ("assessed", 65, 60)
        assert await _ground(db, tenant, emp, talk) == ("below", 85, 90)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["candidates"] == []

        await _done(db, tenant, emp, talk, 85, passing_score=80, days_ago=1)
        row, _ = await _row(db, tenant, c, step["id"])
        assert {
            g["competence_id"]: g["passing_score"] for g in row["human"]["grounds"]
        } == {judge.id: 60, talk.id: 80}

    @pytest.mark.parametrize("higher_id_passed", [True, False])
    async def test_of_two_results_at_one_time_the_higher_id_speaks(
        self, db, tenant, user, seeded, higher_id_passed
    ):
        comp = await _competence(db, tenant.id, ["P6"])
        emp = await _employee(db, tenant)
        low, high = sorted([uuid.uuid4(), uuid.uuid4()])
        at = datetime.now(UTC) - timedelta(days=1)
        # The higher id is written first: the order of writing decides nothing.
        for assessment_id, percent in (
            (high, 90 if higher_id_passed else 40),
            (low, 40 if higher_id_passed else 90),
        ):
            await _done(
                db, tenant, emp, comp, percent, id=assessment_id, finished_at=at
            )
        assert await _ground(db, tenant, emp, comp) == (
            ("assessed", 90, 75) if higher_id_passed else ("below", 40, 75)
        )

    async def test_an_assessment_without_a_finish_date_is_the_oldest(
        self, db, tenant, user, seeded
    ):
        comp = await _competence(db, tenant.id, ["P6"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, comp, 40, days_ago=300)
        await _done(db, tenant, emp, comp, 90, finished_at=None)
        assert await _ground(db, tenant, emp, comp) == ("below", 40, 75)

    async def test_a_competence_of_a_former_position_still_counts(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6"])
        other = await _competence(db, tenant.id, ["P8"])
        former = await _position_expecting(db, tenant, comp, passing_score=70)
        emp = await _employee(db, tenant, position=former)
        await _done(db, tenant, emp, comp, 72, passing_score=70)
        emp.position_id = (await _position_expecting(db, tenant, other)).id
        await db.commit()
        row, _ = await _row(db, tenant, c, step["id"])
        assert [p["employee_id"] for p in row["candidates"]] == [emp.id]

    async def test_a_step_whose_only_person_is_on_the_bar_is_a_gap(
        self, db, tenant, user, seeded
    ):
        """It opens: the people item stays and a hire need can be raised."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, comp, 71, passing_score=70, days_ago=2)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["verdict"] == "human" and "people" in row["open_items"]
        assert (await _gap_kinds(db, tenant, c, user)) == {step["id"]: "unassigned"}

        await _done(db, tenant, emp, comp, 70, passing_score=70, days_ago=1)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["verdict"] == "gap" and "people" in row["open_items"]
        assert (await _gap_kinds(db, tenant, c, user)) == {step["id"]: "no_owner"}

    async def test_an_assigned_person_on_the_bar_stays_and_lacks_the_capability(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6"])
        position = await _position_expecting(db, tenant, comp, passing_score=70)
        emp = await _employee(db, tenant, position=position)
        await _done(db, tenant, emp, comp, 70, passing_score=70)
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(executor_employee_ids=[emp.id])
        )
        row, _ = await _row(db, tenant, c, step["id"])
        human = CoverageHuman.model_validate(row["human"])
        assert (human.employee_id, human.label) == (emp.id, "assigned")
        assert (human.missing_codes, human.grounds) == (["P6"], [])


async def _gap_kinds(db, tenant, container, user) -> dict:
    rows = await coverage.gaps(db, tenant.id, container.id, user_id=user.id)
    return {r["step_id"]: r["kind"] for r in rows}


class TestWhoSeesTheGrounds:
    async def test_the_scores_travel_only_with_a_visible_person(
        self, client, auth_client, db, tenant
    ):
        """HRP-810's rule, unchanged: admin sees everyone, a person sees
        themselves, a colleague with no HR scope sees neither the person nor
        one byte of what the match stood on."""
        await db.execute(catalog_data.seed_insert())
        await db.commit()
        cid = (
            await auth_client.post(
                "/api/work/containers",
                json={
                    "description": "Test process",
                    "type": "process",
                    "title": "Bonus pool",
                },
            )
        ).json()["id"]
        sid = (
            await auth_client.post(
                f"/api/work/containers/{cid}/steps",
                json={"title": "Decide the split", "primitive_codes": ["P6"]},
            )
        ).json()["id"]
        opened = await auth_client.put(
            f"/api/work/containers/{cid}/access",
            json={"visibility": "company", "rules": []},
        )
        assert opened.status_code == 200, opened.text
        _, matched, matched_h = await _person(db, tenant, "employee")
        _, _, colleague_h = await _person(db, tenant, "employee")
        comp = await _competence(db, tenant.id, ["P6"])
        await _done(db, tenant, matched, comp, 88)
        url = f"/api/work/containers/{cid}/coverage"

        def human_of(response):
            assert response.status_code == 200, response.text
            return next(r for r in response.json()["steps"] if r["step_id"] == sid)[
                "human"
            ]

        for seen in (
            await auth_client.get(url),
            await client.get(url, headers=matched_h),
        ):
            human = human_of(seen)
            assert human["employee_id"] == str(matched.id)
            assert "passing_score" not in human
            assert [
                (g["title"], g["percent"], g["passing_score"]) for g in human["grounds"]
            ] == [(comp.title, 88, 75)]

        hidden = await client.get(url, headers=colleague_h)
        assert human_of(hidden) is None
        assert comp.title not in hidden.text
        assert str(comp.id) not in hidden.text
        assert str(matched.id) not in hidden.text
        assert "grounds" not in hidden.text
        assert "passing_score" not in hidden.text
