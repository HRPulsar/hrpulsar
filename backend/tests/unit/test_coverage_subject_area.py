"""HRP-1281: a step is offered only people whose division works in the
step's business function - qualifying a lead went to developers. Either
side without an area filters nobody, so the day it ships nothing changes.
People of the step's area at or below the passing score show as developable and
close nothing."""

from __future__ import annotations

import uuid

import pytest
from app.modules.company.models import Division
from app.modules.work import coverage

from tests.unit.test_coverage_matching import (
    _competence,
    _container,
    _done,
    _employee,
    _row,
    _step,
)
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_coverage_subject_fit import _verdict

no_mapping_enqueue = _quiet
seeded = _seeded

pytestmark = pytest.mark.asyncio


async def _division(db, tenant, area, parent=None) -> Division:
    div = Division(
        tenant_id=tenant.id,
        name=f"D {uuid.uuid4().hex[:6]}",
        subject_area=area,
        parent_id=parent.id if parent else None,
    )
    db.add(div)
    await db.commit()
    return div


async def _place(db, emp, division) -> None:
    emp.division_id = division.id
    await db.commit()


async def _person(db, tenant, competence, percent, division=None, **kw):
    emp = await _employee(db, tenant, **kw)
    if division is not None:
        await _place(db, emp, division)
    assessment = await _done(db, tenant, emp, competence, percent)
    return emp, assessment


def _ids(people):
    return [p["employee_id"] for p in people]


class TestMatch:
    async def test_a_person_from_another_area_is_not_offered(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P2"])
        dev, _ = await _person(
            db, tenant, comp, 90, await _division(db, tenant, "software_development")
        )
        seller, _ = await _person(
            db, tenant, comp, 90, await _division(db, tenant, "sales")
        )
        row, _ = await _row(db, tenant, c, step["id"])
        assert _ids(row["candidates"]) == [seller.id]
        assert row["subject_area"] == "sales"

    async def test_without_an_area_on_either_side_nobody_is_filtered(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        sales_step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        plain = await _step(db, tenant, c, ["P6"], title="plain")
        comp = await _competence(db, tenant.id, ["P6"])
        a, _ = await _person(
            db, tenant, comp, 90, await _division(db, tenant, None), last_name="A"
        )
        b, _ = await _person(db, tenant, comp, 90, last_name="B")
        dev, _ = await _person(
            db,
            tenant,
            comp,
            90,
            await _division(db, tenant, "software_development"),
            last_name="C",
        )
        row_sales, _ = await _row(db, tenant, c, sales_step["id"])
        assert set(_ids(row_sales["candidates"])) == {a.id, b.id}
        row_plain, _ = await _row(db, tenant, c, plain["id"])
        assert dev.id in _ids(row_plain["candidates"])
        assert row_plain["subject_area"] is None

    async def test_a_division_takes_its_parents_area(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        sales = await _division(db, tenant, "sales")
        software = await _division(db, tenant, "software_development")
        inside, _ = await _person(
            db, tenant, comp, 90, await _division(db, tenant, None, parent=sales)
        )
        await _person(
            db, tenant, comp, 90, await _division(db, tenant, None, parent=software)
        )
        row, _ = await _row(db, tenant, c, step["id"])
        assert _ids(row["candidates"]) == [inside.id]

    async def test_people_of_the_steps_area_come_first(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        adams, _ = await _person(db, tenant, comp, 90, last_name="Adams")
        zed, _ = await _person(
            db, tenant, comp, 90, await _division(db, tenant, "sales"), last_name="Zed"
        )
        row, _ = await _row(db, tenant, c, step["id"])
        assert _ids(row["candidates"]) == [zed.id, adams.id]


class TestDevelopable:
    async def test_a_same_area_person_below_the_passing_score_can_be_developed(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        sales = await _division(db, tenant, "sales")
        seller2, _ = await _person(db, tenant, comp, 40, sales, last_name="Abel")
        seller, assessment = await _person(db, tenant, comp, 60, sales, last_name="Zed")
        await _person(
            db, tenant, comp, 60, await _division(db, tenant, "software_development")
        )
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["verdict"] == "gap" and row["candidates"] == []
        assert _ids(row["developable"]) == [seller.id, seller2.id]
        first = row["developable"][0]
        assert (first["label"], first["score"], first["missing_codes"]) == (
            "developable",
            60,
            ["P6"],
        )
        [g] = first["grounds"]
        assert (g["state"], g["percent"], g["assessment_id"]) == (
            "below",
            60,
            assessment.id,
        )

    async def test_a_step_without_an_area_has_nobody_to_develop(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        comp = await _competence(db, tenant.id, ["P6"])
        await _person(db, tenant, comp, 60, await _division(db, tenant, "sales"))
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["verdict"] == "gap" and row["developable"] == []

    async def test_an_off_subject_competence_below_the_score_develops_nobody(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        await _person(db, tenant, comp, 60, await _division(db, tenant, "sales"))
        await _verdict(db, tenant, step["id"], comp, False)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["verdict"] == "gap" and row["developable"] == []

    async def test_developable_people_do_not_back_an_agent(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P2"])
        await _person(db, tenant, comp, 60, await _division(db, tenant, "sales"))
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["verdict"] == "agent"
        assert row["human_backup"] is False and row["developable"] == []

    async def test_the_picker_lists_the_steps_area_first(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P2"])
        dev, _ = await _person(
            db,
            tenant,
            comp,
            100,
            await _division(db, tenant, "software_development"),
            last_name="Adams",
        )
        seller = await _employee(db, tenant, last_name="Zed")
        await _place(db, seller, await _division(db, tenant, "sales"))
        people = await coverage.step_people(db, tenant.id, step["id"], visible=None)
        order = [p["employee_id"] for p in people]
        assert order.index(seller.id) < order.index(dev.id)
        by_id = {p["employee_id"]: p for p in people}
        assert (by_id[seller.id]["match_percent"], by_id[dev.id]["match_percent"]) == (
            0,
            100,
        )


class TestSubjectFitStillHolds:
    """HRP-1278 is not switched off for people of another area: they are
    not suggested, but someone may assign them by hand or see them in the
    picker, and a competence off the step's subject still confirms
    nothing there (review of HRP-1281)."""

    async def test_an_off_area_assignee_lacks_a_code_only_an_unfit_competence_gave(
        self, db, tenant, user, seeded
    ):
        from app.modules.work import service
        from app.modules.work.schemas import StepUpdate

        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], subject_area="sales")
        api = await _competence(db, tenant.id, ["P2"])
        dev, _ = await _person(
            db, tenant, api, 88, await _division(db, tenant, "software_development")
        )
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(executor_employee_ids=[dev.id])
        )
        await _verdict(db, tenant, step["id"], api, False)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["executors"][0]["missing_codes"] == ["P2"]

    async def test_the_picker_percent_of_an_off_area_person_counts_the_check(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], subject_area="sales")
        api = await _competence(db, tenant.id, ["P2"])
        dev, _ = await _person(
            db, tenant, api, 88, await _division(db, tenant, "software_development")
        )
        await _verdict(db, tenant, step["id"], api, False)
        people = await coverage.step_people(db, tenant.id, step["id"], visible=None)
        assert (
            next(p for p in people if p["employee_id"] == dev.id)["match_percent"] == 0
        )

    async def test_a_match_does_not_list_a_low_score_off_the_subject(
        self, db, tenant, user, seeded
    ):
        """A full match on a step without an area keeps its grounds below
        the bar only where they are about the step - the drawer would offer
        a development plan for the rest. A plain reader's read: a manager's
        also asks about the competences a hire need would take, which hid
        it."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"])
        pricing = await _competence(db, tenant.id, ["P6"])
        api = await _competence(db, tenant.id, ["P6"])
        emp, _ = await _person(db, tenant, pricing, 90)
        await _done(db, tenant, emp, api, 50)
        await _verdict(db, tenant, step["id"], api, False)
        result = await coverage.compute(db, tenant.id, c.id, schedule_mapping=False)
        [row] = result["steps"]
        assert [g["competence_id"] for g in row["human"]["grounds"]] == [pricing.id]


class TestNoPaidCheckWithoutAUse:
    """A score at or below the bar is asked about only where it can show: a step
    nobody is assigned to, for people who are at work (review of HRP-1281).
    Pairs of an assigned step would be paid again on every rewrite."""

    @staticmethod
    def _spy(monkeypatch):
        from app.modules.work import fit_service

        asked: dict = {}
        real = fit_service.read_verdicts

        async def spy(db, tenant_id, container, steps, candidates):
            for step_id, ids in candidates.items():
                asked.setdefault(step_id, set()).update(ids)
            return await real(db, tenant_id, container, steps, candidates)

        monkeypatch.setattr(fit_service, "read_verdicts", spy)
        return asked

    async def test_an_assigned_step_asks_nothing_about_low_scores(
        self, db, tenant, user, seeded, monkeypatch
    ):
        from app.modules.work import service
        from app.modules.work.schemas import StepUpdate

        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        await _person(db, tenant, comp, 60, await _division(db, tenant, "sales"))
        doer = await _employee(db, tenant, last_name="Doer")
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(executor_employee_ids=[doer.id])
        )
        asked = self._spy(monkeypatch)
        await coverage.compute(db, tenant.id, c.id, schedule_mapping=False)
        assert comp.id not in asked.get(step["id"], set())

    async def test_a_low_score_of_someone_on_leave_is_not_asked_about(
        self, db, tenant, user, seeded, monkeypatch
    ):
        from app.modules.work import service
        from app.modules.work.schemas import StepUpdate

        c = await _container(db, tenant, user)
        assigned = await _step(db, tenant, c, ["P8"], title="assigned")
        open_step = await _step(db, tenant, c, ["P6"], subject_area="sales")
        comp = await _competence(db, tenant.id, ["P6"])
        away, _ = await _person(
            db, tenant, comp, 60, await _division(db, tenant, "sales")
        )
        await service.update_step(
            db, tenant.id, assigned["id"], StepUpdate(executor_employee_ids=[away.id])
        )
        away.status = "on_leave"
        await db.commit()
        asked = self._spy(monkeypatch)
        await coverage.compute(db, tenant.id, c.id, schedule_mapping=False)
        assert comp.id not in asked.get(open_step["id"], set())
