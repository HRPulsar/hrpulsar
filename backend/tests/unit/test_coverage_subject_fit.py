"""HRP-1278: a capability code names a kind of work, not its subject - an API
review and a lead check are both P2, and a developer was offered for the
lead. The match counts a code only from a competence the model said fits
the step; a pair it has not judged counts as before, and a manager's read
asks about it."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from app.modules.ai import llm_client
from app.modules.work import coverage, fit_service, service
from app.modules.work.models import WorkContainer, WorkStep, WorkStepCompetenceFit
from app.modules.work.schemas import ContainerUpdate, StepUpdate
from sqlalchemy import select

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

no_mapping_enqueue = _quiet
seeded = _seeded

# Taken before the suite-wide fixture swaps it for a mock (``conftest``).
_real_schedule = fit_service.schedule

pytestmark = pytest.mark.asyncio


async def _verdict(db, tenant, step_id, competence, fits, *, fresh=True):
    step = await db.get(WorkStep, step_id)
    container = await db.get(WorkContainer, step.container_id)
    db.add(
        WorkStepCompetenceFit(
            tenant_id=tenant.id,
            step_id=step_id,
            competence_id=competence.id,
            fits=fits,
            fingerprint=(
                fit_service.fingerprint_of(container, step, competence)
                if fresh
                else "0" * 64
            ),
        )
    )
    await db.commit()


async def _read(db, tenant, step_id, competence_ids):
    step = await db.get(WorkStep, step_id)
    container = await db.get(WorkContainer, step.container_id)
    await db.refresh(container)
    return await fit_service.read_verdicts(
        db, tenant.id, container, [step], {step_id: set(competence_ids)}
    )


async def _rows(db, step_id):
    rows = await db.execute(
        select(WorkStepCompetenceFit.competence_id, WorkStepCompetenceFit.fits).where(
            WorkStepCompetenceFit.step_id == step_id
        )
    )
    return dict(rows.tuples().all())


class TestMatch:
    async def test_an_unjudged_pair_counts_as_before(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        row, _ = await _row(db, tenant, c, step["id"])
        assert [m["employee_id"] for m in row["candidates"]] == [emp.id]

    async def test_a_competence_off_the_subject_matches_nobody(
        self, db, tenant, user, seeded
    ):
        """The reported case: the lead check asks P2, the only P2 anyone
        passed is an API review, and the model said it does not fit."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], title="Qualify the lead")
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await _verdict(db, tenant, step["id"], api, False)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["candidates"] == []
        assert row["human"] is None
        # As on the screenshot: an agent type takes P2, and no person is
        # listed behind it any more.
        assert row["verdict"] == "agent"
        assert row["human_backup"] is False

    async def test_the_fitting_competence_still_matches_and_is_the_only_ground(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        sales = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 95)
        await _done(db, tenant, emp, sales, 80)
        await _verdict(db, tenant, step["id"], api, False)
        await _verdict(db, tenant, step["id"], sales, True)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["human"]["employee_id"] == emp.id
        assert [g["competence_id"] for g in row["human"]["grounds"]] == [sales.id]
        # The score is read off what the match stood on, not the API review.
        assert row["human"]["score"] == 80

    async def test_the_verdict_is_per_step(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        lead = await _step(db, tenant, c, ["P2"], title="Qualify the lead")
        review = await _step(db, tenant, c, ["P2"], title="Review the API")
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await _verdict(db, tenant, lead["id"], api, False)
        await _verdict(db, tenant, review["id"], api, True)
        result = await coverage.compute(db, tenant.id, c.id)
        by_step = {r["step_id"]: r for r in result["steps"]}
        assert by_step[lead["id"]]["candidates"] == []
        assert [m["employee_id"] for m in by_step[review["id"]]["candidates"]] == [
            emp.id
        ]

    async def test_a_stale_verdict_holds_until_replaced(self, db, tenant, user, seeded):
        """The step was reworded since: the old verdict still counts - no
        flicker back to the developer - and the pair is asked again."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await _verdict(db, tenant, step["id"], api, False, fresh=False)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["candidates"] == []
        verdicts = await _read(db, tenant, step["id"], [api.id])
        assert verdicts.unjudged == {step["id"]: [api.id]}

    async def test_rewriting_the_process_goal_asks_again(
        self, db, tenant, user, seeded
    ):
        """The process is in the prompt, so it is in the fingerprint."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        await _verdict(db, tenant, step["id"], api, False)
        assert (await _read(db, tenant, step["id"], [api.id])).unjudged == {}
        await service.update_container(
            db, tenant.id, c.id, ContainerUpdate(goal="Sell machine tools in Europe")
        )
        assert (await _read(db, tenant, step["id"], [api.id])).unjudged == {
            step["id"]: [api.id]
        }

    async def test_an_assignee_lacks_a_code_only_an_unfit_competence_gave(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(executor_employee_ids=[emp.id])
        )
        await _verdict(db, tenant, step["id"], api, False)
        row, _ = await _row(db, tenant, c, step["id"])
        assert row["executors"][0]["missing_codes"] == ["P2"]

    async def test_the_picker_percent_counts_what_the_match_counts(
        self, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await _verdict(db, tenant, step["id"], api, False)
        people = await coverage.step_people(db, tenant.id, step["id"], visible=None)
        assert (
            next(p for p in people if p["employee_id"] == emp.id)["match_percent"] == 0
        )

    async def test_another_tenants_verdict_is_not_read(self, db, tenant, user, seeded):
        from app.modules.company.models import Tenant

        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await _verdict(db, other, step["id"], api, False)
        row, _ = await _row(db, tenant, c, step["id"])
        assert [m["employee_id"] for m in row["candidates"]] == [emp.id]


class TestTrigger:
    async def test_a_managers_read_asks_about_the_unjudged_pairs(
        self, db, tenant, user, seeded, monkeypatch
    ):
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        judged = await _competence(db, tenant.id, ["P2"])
        fresh = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, judged, 88)
        await _done(db, tenant, emp, fresh, 90)
        await _verdict(db, tenant, step["id"], judged, True)
        result = await coverage.compute(db, tenant.id, c.id, user_id=user.id)
        schedule.assert_awaited_once()
        tenant_id, container_id, pairs, user_id = schedule.await_args.args
        assert (tenant_id, container_id, user_id) == (tenant.id, c.id, user.id)
        # Shared-library competences other tests leave behind may ride
        # along; this tenant's own are exactly the unjudged one.
        assert fresh.id in pairs[step["id"]]
        assert judged.id not in pairs[step["id"]]
        assert result["mapping_pending"] is True

    async def test_a_competence_nobody_holds_is_asked_about_too(
        self, db, tenant, user, seeded, monkeypatch
    ):
        """A hire need or a SKILL.md of the step may name it (review of
        the consumers): an expected-only or never-assessed competence of the
        step's codes is in the run as well."""
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        expected = await _competence(db, tenant.id, ["P2"])
        idle = await _competence(db, tenant.id, ["P2"])
        proven = await _competence(db, tenant.id, ["P2"])
        other_code = await _competence(db, tenant.id, ["P5"])
        position = await _position_expecting(db, tenant, expected)
        emp = await _employee(db, tenant, position=position)
        await _done(db, tenant, emp, proven, 90)
        await coverage.compute(db, tenant.id, c.id, user_id=user.id)
        asked = set(schedule.await_args.args[2][step["id"]])
        assert {expected.id, idle.id, proven.id} <= asked
        assert other_code.id not in asked

    async def test_a_plain_readers_read_does_not(
        self, db, tenant, user, seeded, monkeypatch
    ):
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        result = await coverage.compute(db, tenant.id, c.id, schedule_mapping=False)
        schedule.assert_not_awaited()
        assert result["mapping_pending"] is False
        assert step["id"] in {r["step_id"] for r in result["steps"]}

    async def test_it_waits_for_the_competence_mapping(
        self, db, tenant, user, seeded, monkeypatch
    ):
        """Codes in flight change which competences a step reaches."""
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        c = await _container(db, tenant, user)
        await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        await _competence(db, tenant.id, ["P2"], mapped=False)
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await coverage.compute(db, tenant.id, c.id)
        schedule.assert_not_awaited()

    async def test_a_demo_makes_no_model_call(
        self, db, tenant, user, seeded, monkeypatch
    ):
        """HRP-276: the demo's mapping is seeded and nothing in it calls a
        model live; an unjudged pair counts as before there."""
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        tenant.is_demo = True
        await db.commit()
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        row, result = await _row(db, tenant, c, step["id"])
        schedule.assert_not_awaited()
        assert result["mapping_pending"] is False
        assert [m["employee_id"] for m in row["candidates"]] == [emp.id]

    async def test_a_judged_pair_is_not_asked_again(
        self, db, tenant, user, seeded, monkeypatch
    ):
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await _done(db, tenant, emp, api, 88)
        await _verdict(db, tenant, step["id"], api, False)
        await coverage.compute(db, tenant.id, c.id)
        # Shared-library competences other tests leave behind may still be
        # asked about; this tenant's own judged pair is not.
        asked = {
            cid
            for call in schedule.await_args_list
            for cid in call.args[2].get(step["id"], [])
        }
        assert api.id not in asked


class TestConsumers:
    """Review of HRP-1278: a hire need and a SKILL.md pick a step's
    competences by code too - the same verdicts decide them."""

    async def test_a_hire_need_leaves_the_unfit_out_and_puts_the_fit_first(
        self, db, tenant, user, seeded
    ):
        from app.modules.recruitment.models import VacancyCompetence
        from app.modules.work.schemas import HireNeedCreate

        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P6", "P8"])
        # Overlaps the gap on both codes, so it led the list before.
        api = await _competence(db, tenant.id, ["P6", "P8"])
        fit = await _competence(db, tenant.id, ["P6"])
        rest = [await _competence(db, tenant.id, ["P6"]) for _ in range(6)]
        await _verdict(db, tenant, step["id"], api, False)
        await _verdict(db, tenant, step["id"], fit, True)
        need = await service.create_hire_need(
            db,
            tenant.id,
            c.id,
            HireNeedCreate(step_ids=[step["id"]], internal_search_allowed=False),
            user_id=user.id,
        )
        named = set(
            (
                await db.execute(
                    select(VacancyCompetence.competence_id).where(
                        VacancyCompetence.vacancy_id == need.vacancy_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert api.id not in named
        assert fit.id in named
        assert len(named) == service.HIRE_NEED_COMPETENCES
        assert named & {r.id for r in rest}

    async def test_the_skill_takes_the_fit_first_and_leaves_the_unfit_out(
        self, db, tenant, user, seeded
    ):
        from app.modules.work import skills

        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        idle = await _competence(db, tenant.id, ["P2"])
        fit = await _competence(db, tenant.id, ["P2"])
        await _verdict(db, tenant, step["id"], api, False)
        await _verdict(db, tenant, step["id"], fit, True)
        titles = [
            t
            for t, _ in await skills.load_indicators(db, tenant.id, step["id"], ["P2"])
        ]
        assert titles[0] == fit.title
        assert idle.title in titles
        assert api.title not in titles

    async def test_unfit_on_one_step_and_unjudged_on_another_stays(
        self, db, tenant, user, seeded
    ):
        """A need of two steps: off the subject of one, never asked about
        the other - it counts as before there (review of the consumers)."""
        c = await _container(db, tenant, user)
        lead = await _step(db, tenant, c, ["P6"], title="Qualify the lead")
        spec = await _step(db, tenant, c, ["P6"], title="Review the spec")
        api = await _competence(db, tenant.id, ["P6"])
        await _verdict(db, tenant, lead["id"], api, False)
        found = await fit_service.mapped(db, tenant.id, ["P6"])
        both = await fit_service.marks(
            db, tenant.id, {lead["id"]: {"P6"}, spec["id"]: {"P6"}}, found
        )
        assert both[api.id] == {False, None}
        assert api.id in fit_service.ranked(found, both)
        only_lead = await fit_service.marks(db, tenant.id, {lead["id"]: {"P6"}}, found)
        assert api.id not in fit_service.ranked(found, only_lead)

    async def test_an_expected_ground_is_read_the_same_by_every_reader(
        self, db, tenant, user, seeded
    ):
        """A verdict on a competence the grade only expects changes nothing:
        the details list it and the picker marks it, whoever reads."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        expected = await _competence(db, tenant.id, ["P2"])
        proven = await _competence(db, tenant.id, ["P2"])
        position = await _position_expecting(db, tenant, expected)
        emp = await _employee(db, tenant, position=position)
        await _done(db, tenant, emp, proven, 90)
        await _verdict(db, tenant, step["id"], expected, False)
        for schedule_mapping in (True, False):
            result = await coverage.compute(
                db, tenant.id, c.id, schedule_mapping=schedule_mapping
            )
            row = next(r for r in result["steps"] if r["step_id"] == step["id"])
            assert [
                (g["competence_id"], g["state"]) for g in row["human"]["grounds"]
            ] == [(proven.id, "assessed"), (expected.id, "expected")]

    async def test_no_pool_on_a_step_people_are_assigned_to(
        self, db, tenant, user, seeded, monkeypatch
    ):
        """No hire need is opened for it: its pairs are not paid for."""
        schedule = AsyncMock(return_value=True)
        monkeypatch.setattr(fit_service, "schedule", schedule)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        idle = await _competence(db, tenant.id, ["P2"])
        emp = await _employee(db, tenant)
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(executor_employee_ids=[emp.id])
        )
        await coverage.compute(db, tenant.id, c.id, user_id=user.id)
        asked = {
            cid
            for call in schedule.await_args_list
            for cid in call.args[2].get(step["id"], [])
        }
        assert idle.id not in asked


def test_ties_read_the_title_as_a_person_does():
    """Case aside, as the database's collation ordered SKILL.md's list."""
    a, b = uuid.uuid4(), uuid.uuid4()
    # By code points "Backend" < "api"; read as a person does, "api" first.
    found = {a: ({"P2"}, "Backend"), b: ({"P2"}, "api")}
    assert fit_service.ranked(found, {}) == [b, a]


class TestSlot:
    """One run per process at a time, the way coverage arranges the mapping."""

    async def test_one_run_per_process_and_string_arguments(self, monkeypatch):
        from app.core import task_enqueue
        from app.core.redis import redis_client

        sent: list[tuple] = []
        monkeypatch.setattr(
            task_enqueue, "enqueue_task", lambda task, *a, **kw: sent.append((a, kw))
        )
        tenant_id, container_id = uuid.uuid4(), uuid.uuid4()
        step_id, competence_id = uuid.uuid4(), uuid.uuid4()
        try:
            pairs = {step_id: [competence_id]}
            assert await _real_schedule(tenant_id, container_id, pairs, None) is True
            # The slot is taken: in flight, nothing enqueued twice.
            assert await _real_schedule(tenant_id, container_id, pairs, None) is True
            assert len(sent) == 1
            args, kwargs = sent[0]
            assert args == (
                str(tenant_id),
                str(container_id),
                {str(step_id): [str(competence_id)]},
            )
            assert kwargs["action"] == "judge_step_fits"
            async with redis_client() as client:
                assert await client.ttl(fit_service.lock_key(container_id)) > 0
        finally:
            await fit_service.release(container_id)

    async def test_a_failed_enqueue_frees_the_slot(self, monkeypatch):
        from app.core import task_enqueue
        from app.core.redis import redis_client

        def boom(*_a, **_k):
            raise RuntimeError("broker down")

        monkeypatch.setattr(task_enqueue, "enqueue_task", boom)
        container_id = uuid.uuid4()
        pairs = {uuid.uuid4(): [uuid.uuid4()]}
        assert await _real_schedule(uuid.uuid4(), container_id, pairs, None) is False
        async with redis_client() as client:
            assert await client.get(fit_service.lock_key(container_id)) is None


class TestTask:
    def test_the_run_frees_the_slot(self, monkeypatch):
        from app.modules.work import tasks

        judge = AsyncMock(return_value={"pairs": 1})
        release = AsyncMock()
        monkeypatch.setattr(fit_service, "judge", judge)
        monkeypatch.setattr(fit_service, "release", release)

        @asynccontextmanager
        async def session():
            yield object()

        monkeypatch.setattr(
            tasks, "_run_with_async_session", lambda run: asyncio.run(run(session))
        )
        container_id = str(uuid.uuid4())
        assert tasks.judge_step_fits_task(str(uuid.uuid4()), container_id, {}) == {
            "pairs": 1
        }
        release.assert_awaited_once_with(container_id)

    def test_a_wrong_shape_is_not_retried(self, monkeypatch):
        from app.modules.work import tasks
        from pydantic import ValidationError

        def boom(_run):
            fit_service._FitsSchema.model_validate({"nope": 1})

        def fake_retry(self, exc=None, **kwargs):
            raise AssertionError("a schema error must not be retried")

        task = tasks.judge_step_fits_task._get_current_object()
        monkeypatch.setattr(tasks, "_run_with_async_session", boom)
        monkeypatch.setattr(type(task), "retry", fake_retry)
        with pytest.raises(ValidationError):
            tasks.judge_step_fits_task(str(uuid.uuid4()), str(uuid.uuid4()), {})

    def test_a_clipped_answer_is_retried(self, monkeypatch):
        from app.modules.work import tasks

        def boom(_run):
            raise json.JSONDecodeError("Unterminated string", '{"steps": [', 11)

        retried: dict = {}

        def fake_retry(self, exc=None, **kwargs):
            retried["exc"] = exc
            return RuntimeError("retry scheduled")

        task = tasks.judge_step_fits_task._get_current_object()
        monkeypatch.setattr(tasks, "_run_with_async_session", boom)
        monkeypatch.setattr(type(task), "retry", fake_retry)
        with pytest.raises(RuntimeError, match="retry scheduled"):
            tasks.judge_step_fits_task(str(uuid.uuid4()), str(uuid.uuid4()), {})
        assert isinstance(retried["exc"], json.JSONDecodeError)


class FakeLLM:
    """Stands in for ``llm_client.generate_json``: ``fits`` maps a step id
    to what it answers - a list of ids, or None; a step not in it is left
    out of the answer."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.fits: dict[str, list[str] | None] = {}

    async def __call__(self, prompt: str, **kwargs):
        self.calls.append(json.loads(prompt))
        steps = [
            {"step_id": s["step_id"], "fits": self.fits[s["step_id"]]}
            for s in self.calls[-1]["steps"]
            if s["step_id"] in self.fits
        ]
        return kwargs["schema"].model_validate({"steps": steps})


@pytest.fixture
def llm(monkeypatch) -> FakeLLM:
    fake = FakeLLM()
    monkeypatch.setattr(llm_client, "generate_json", fake)
    return fake


class TestJudge:
    async def test_stores_a_verdict_for_every_pair_of_an_answered_step(
        self, db, tenant, user, seeded, llm
    ):
        c = await _container(db, tenant, user, title="Cold sales of CNC machines")
        step = await _step(db, tenant, c, ["P2"], title="Qualify the lead")
        api = await _competence(db, tenant.id, ["P2"])
        sales = await _competence(db, tenant.id, ["P2"])
        llm.fits = {str(step["id"]): [str(sales.id), str(uuid.uuid4())]}
        counts = await fit_service.judge(
            db, tenant.id, c.id, {str(step["id"]): [str(api.id), str(sales.id)]}
        )
        assert await _rows(db, step["id"]) == {api.id: False, sales.id: True}
        assert counts["fit"] == 1 and counts["unfit"] == 1
        # The model saw the process the step belongs to.
        assert llm.calls[0]["process"]["title"] == "Cold sales of CNC machines"
        # A fresh verdict: nothing left to ask.
        verdicts = await _read(db, tenant, step["id"], [api.id, sales.id])
        assert verdicts.unjudged == {}
        assert verdicts.unfit == {step["id"]: {api.id}}

    async def test_a_competence_shared_by_steps_is_sent_once(
        self, db, tenant, user, seeded, llm
    ):
        c = await _container(db, tenant, user)
        one = await _step(db, tenant, c, ["P2"], title="one")
        two = await _step(db, tenant, c, ["P2"], title="two")
        api = await _competence(db, tenant.id, ["P2"])
        llm.fits = {str(one["id"]): [], str(two["id"]): [str(api.id)]}
        await fit_service.judge(
            db,
            tenant.id,
            c.id,
            {str(one["id"]): [str(api.id)], str(two["id"]): [str(api.id)]},
        )
        sent = llm.calls[0]
        assert [x["competence_id"] for x in sent["competences"]] == [str(api.id)]
        assert [s["competence_ids"] for s in sent["steps"]] == [
            [str(api.id)],
            [str(api.id)],
        ]
        assert await _rows(db, one["id"]) == {api.id: False}
        assert await _rows(db, two["id"]) == {api.id: True}

    async def test_a_step_left_out_of_the_answer_is_none_fits(
        self, db, tenant, user, seeded, llm
    ):
        """Otherwise every read would ask - and pay - again (review)."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"], title="left out")
        other = await _step(db, tenant, c, ["P2"], title="answered")
        api = await _competence(db, tenant.id, ["P2"])
        llm.fits = {str(other["id"]): [str(api.id)]}
        counts = await fit_service.judge(
            db,
            tenant.id,
            c.id,
            {str(step["id"]): [str(api.id)], str(other["id"]): [str(api.id)]},
        )
        assert await _rows(db, step["id"]) == {api.id: False}
        assert await _rows(db, other["id"]) == {api.id: True}
        assert counts["unanswered"] == 1
        assert (await _read(db, tenant, step["id"], [api.id])).unjudged == {}

    async def test_an_answer_naming_no_step_is_a_malfunction(
        self, db, tenant, user, seeded, llm
    ):
        """Stored, it would drop every person off the call's steps until a
        text changes (re-review); raised, the task retries once."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        llm.fits = {str(uuid.uuid4()): []}
        with pytest.raises(ValueError, match="names no step"):
            await fit_service.judge(
                db, tenant.id, c.id, {str(step["id"]): [str(api.id)]}
            )
        assert await _rows(db, step["id"]) == {}

    async def test_null_is_an_empty_list(self, db, tenant, user, seeded, llm):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        llm.fits = {str(step["id"]): None}
        counts = await fit_service.judge(
            db, tenant.id, c.id, {str(step["id"]): [str(api.id)]}
        )
        assert await _rows(db, step["id"]) == {api.id: False}
        assert counts["unanswered"] == 0

    async def test_a_pair_judged_for_its_texts_is_not_paid_for_again(
        self, db, tenant, user, seeded, llm
    ):
        """A retry or an overlapping run re-sends nothing already stored."""
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        await _verdict(db, tenant, step["id"], api, False)
        counts = await fit_service.judge(
            db, tenant.id, c.id, {str(step["id"]): [str(api.id)]}
        )
        assert llm.calls == []
        assert counts["batches"] == 0

    async def test_a_new_answer_replaces_the_old(self, db, tenant, user, seeded, llm):
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        api = await _competence(db, tenant.id, ["P2"])
        await _verdict(db, tenant, step["id"], api, False, fresh=False)
        llm.fits = {str(step["id"]): [str(api.id)]}
        await fit_service.judge(db, tenant.id, c.id, {str(step["id"]): [str(api.id)]})
        assert await _rows(db, step["id"]) == {api.id: True}

    async def test_ids_of_another_tenant_buy_nothing(
        self, db, tenant, user, seeded, llm
    ):
        from app.modules.company.models import Tenant

        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P2"])
        foreign = await _competence(db, other.id, ["P2"])
        llm.fits = {str(step["id"]): [str(foreign.id)]}
        counts = await fit_service.judge(
            db, tenant.id, c.id, {str(step["id"]): [str(foreign.id)]}
        )
        assert llm.calls == []
        assert counts["pairs"] == 0
        assert await _rows(db, step["id"]) == {}
        # Nor a step of another tenant's process under this tenant's name.
        await fit_service.judge(
            db, other.id, c.id, {str(step["id"]): [str(foreign.id)]}
        )
        assert llm.calls == []
        # Nor is another tenant's competence read for a verdict.
        assert (await _read(db, tenant, step["id"], [foreign.id])).unjudged == {}


def test_a_call_carries_a_bounded_number_of_pairs():
    """The ceiling on the answer holds every id of a call (HRP-1278 review)."""
    step = WorkStep(id=uuid.uuid4(), title="s")
    many = [object()] * (fit_service.PAIRS_PER_CALL * 2 + 5)
    small = [(WorkStep(id=uuid.uuid4(), title=str(i)), [object()]) for i in range(20)]
    batches = fit_service._batches([(step, many), *small])
    assert all(
        sum(len(own) for _, own in b) <= fit_service.PAIRS_PER_CALL for b in batches
    )
    assert all(len(b) <= fit_service.STEPS_PER_CALL for b in batches)
    # Every pair goes out exactly once, and a step is in a call at most once.
    assert sum(len(own) for b in batches for _, own in b) == len(many) + 20
    assert all(len({s.id for s, _ in b}) == len(b) for b in batches)
