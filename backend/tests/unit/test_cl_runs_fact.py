"""HRP-1295 (design part 8, the numbers): plan against fact for the last 30
days - per step on the coverage row, per process in the hours - counted by
the backend, and kept with the process when its steps are replaced."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.core.errors import AppError
from app.modules.ai_workforce import service as agents_service
from app.modules.work import coverage, service
from app.modules.work.models import WorkStep, WorkStepRun
from app.modules.work.schemas import CoverageRead, StepUpdate
from sqlalchemy import event, select, update

from tests.unit.test_coverage_matching import _agent, _container, _put, _step
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded

no_mapping_enqueue = _quiet
seeded = _seeded

ZERO = {"done": 0, "handed_over": 0, "escalated": 0, "failed": 0}


async def _runs(db, tenant, step, agent, *rows):
    """``(status, count, days ago)`` rows from ``agent`` on ``step``."""
    now = datetime.now(UTC)
    container_id = (
        await db.execute(select(WorkStep.container_id).where(WorkStep.id == step["id"]))
    ).scalar_one()
    db.add_all(
        WorkStepRun(
            tenant_id=tenant.id,
            container_id=container_id,
            step_id=step["id"],
            agent_id=agent["id"] if agent else None,
            status=status,
            count=count,
            finished_at=now - timedelta(days=days),
        )
        for status, count, days in rows
    )
    await db.commit()


async def _compute(db, tenant, c):
    result = await coverage.compute(db, tenant.id, c.id)
    return {r["step_id"]: r for r in result["steps"]}, result


class TestStepRuns:
    async def test_a_step_never_reported_has_no_runs(self, db, tenant, user, seeded):
        await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"], runs_per_year=730)
        rows, result = await _compute(db, tenant, c)
        assert rows[step["id"]]["runs"] is None
        assert result["hours"]["fact_30d"] is None

    async def test_the_counts_of_the_last_30_days(self, db, tenant, user, seeded):
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"], runs_per_year=730)
        await _put(db, tenant, step, alpha)
        await _runs(
            db,
            tenant,
            step,
            alpha,
            ("handed_over", 10, 1),
            ("handed_over", 5, 29),
            ("escalated", 2, 3),
            ("failed", 1, 0.5),
            ("handed_over", 100, 31),  # out of the window
        )
        rows, _ = await _compute(db, tenant, c)
        runs = rows[step["id"]]["runs"]
        assert runs["count_30d"] == 18
        assert runs["by_status_30d"] == {
            **ZERO,
            "handed_over": 15,
            "escalated": 2,
            "failed": 1,
        }
        assert runs["plan_30d"] == pytest.approx(60.0)
        assert datetime.now(UTC) - runs["last_at"] < timedelta(days=0.6)
        assert runs["reported_by"] == []
        assert runs["silent"] is False

    async def test_an_old_report_only(self, db, tenant, user, seeded):
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _runs(db, tenant, step, alpha, ("done", 3, 40))
        rows, result = await _compute(db, tenant, c)
        runs = rows[step["id"]]["runs"]
        assert runs["count_30d"] == 0
        assert runs["by_status_30d"] == ZERO
        assert runs["plan_30d"] is None  # no runs_per_year
        assert datetime.now(UTC) - runs["last_at"] > timedelta(days=39)
        assert runs["reported_by"] == []
        assert result["hours"]["fact_30d"] is None

    async def test_the_runs_are_read_within_the_window(self, db, tenant, user, seeded):
        """A coverage read never walks a step's whole history: the sums
        stay inside the 30 days, the last report is one row per step."""
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _runs(db, tenant, step, alpha, ("done", 3, 40), ("done", 2, 1))
        seen: list[str] = []

        def capture(conn, cursor, statement, *args):
            if "work_step_runs" in statement:
                seen.append(statement)

        engine = db.bind.sync_engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            rows, _ = await _compute(db, tenant, c)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert len(seen) == 2
        window, last = sorted(seen, key=lambda s: "LIMIT" in s)
        assert "work_step_runs.finished_at >=" in window
        assert "LIMIT" in last and "ORDER BY work_step_runs.finished_at DESC" in last
        runs = rows[step["id"]]["runs"]
        assert runs["count_30d"] == 2
        assert datetime.now(UTC) - runs["last_at"] < timedelta(days=1.1)

    async def test_reported_by_names_other_bots(self, db, tenant, user, seeded):
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        beta = await _agent(db, tenant, user, "drafting", name="Beta")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _put(db, tenant, step, alpha)
        await _runs(db, tenant, step, beta, ("handed_over", 1, 2))
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["runs"]["reported_by"] == ["Beta"]
        await _runs(db, tenant, step, alpha, ("handed_over", 1, 1))
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["runs"]["reported_by"] == ["Alpha", "Beta"]

    async def test_a_bot_with_a_key_and_no_report_for_a_week_is_silent(
        self, db, tenant, user, seeded
    ):
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _put(db, tenant, step, alpha)
        await _runs(db, tenant, step, alpha, ("handed_over", 4, 8))
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["agent"]["reporting"] is False
        assert rows[step["id"]]["runs"]["silent"] is False  # no key: not asked to

        await agents_service.issue_run_key(db, tenant.id, alpha["id"], user.id)
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["agent"]["reporting"] is True
        assert rows[step["id"]]["runs"]["silent"] is True

        await _runs(db, tenant, step, alpha, ("handed_over", 1, 6))
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["runs"]["silent"] is False

    async def test_a_step_people_do_is_never_silent(self, db, tenant, user, seeded):
        """Moved to people, the step is not the bot's to run: its quiet
        bot says nothing about it."""
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        await agents_service.issue_run_key(db, tenant.id, alpha["id"], user.id)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _put(db, tenant, step, alpha)
        await _runs(db, tenant, step, alpha, ("handed_over", 4, 8))
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["runs"]["silent"] is True
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(manual_mode="blocked_judgment")
        )
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["runs"]["count_30d"] == 4
        assert rows[step["id"]]["runs"]["silent"] is False

    async def test_reporting_follows_the_step_bot(self, db, tenant, user, seeded):
        alpha = await _agent(db, tenant, user, "drafting", name="Alpha")
        beta = await _agent(db, tenant, user, "drafting", name="Beta")
        await agents_service.issue_run_key(db, tenant.id, beta["id"], user.id)
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        # HRP-1325: a bot with a key that merely fits the step is not on it.
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["agent"]["reporting"] is False
        await _put(db, tenant, step, alpha)
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["agent"]["reporting"] is False
        await service.update_step(
            db,
            tenant.id,
            step["id"],
            StepUpdate(manual_agent_id=beta["id"]),
        )
        rows, _ = await _compute(db, tenant, c)
        assert rows[step["id"]]["agent"]["reporting"] is True
        # The single step's agent reads the same.
        row = await db.get(WorkStep, step["id"])
        assert (await coverage.step_agent(db, tenant.id, row))["reporting"] is True


class TestNeedsInstruction:
    """HRP-1323: a step whose own bot reported a run in 30 days is automated
    - it asks for no instruction, on the row, in ``todo`` and in the list's
    count alike."""

    @staticmethod
    async def _step_with_bot(db, tenant, user):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"], runs_per_year=730)
        await _put(db, tenant, step, bot)
        return bot, c, step

    @staticmethod
    async def _asked(db, tenant, c, step):
        rows, result = await _compute(db, tenant, c)
        row = rows[step["id"]]
        return (
            row["needs_instruction"],
            row["todo"],
            coverage.summary_of(result)["open"]["instructions"],
        )

    async def test_a_bot_that_reports_needs_no_instruction(
        self, db, tenant, user, seeded
    ):
        bot, c, step = await self._step_with_bot(db, tenant, user)
        # The bot stands and nothing came: without the file it will not
        # start reporting.
        assert await self._asked(db, tenant, c, step) == (True, "not_automated_yet", 1)
        # Any report counts - a failed run is a bot at work too.
        await _runs(db, tenant, step, bot, ("failed", 1, 29))
        assert await self._asked(db, tenant, c, step) == (False, None, 0)

    async def test_a_report_out_of_the_window_asks_again(
        self, db, tenant, user, seeded
    ):
        bot, c, step = await self._step_with_bot(db, tenant, user)
        await _runs(db, tenant, step, bot, ("handed_over", 9, 31))
        assert await self._asked(db, tenant, c, step) == (True, "not_automated_yet", 1)

    async def test_a_report_from_a_bot_not_on_the_step_changes_nothing(
        self, db, tenant, user, seeded
    ):
        _bot, c, step = await self._step_with_bot(db, tenant, user)
        other = await _agent(db, tenant, user, "drafting", name="Beta")
        await _runs(db, tenant, step, other, ("handed_over", 9, 1))
        assert await self._asked(db, tenant, c, step) == (True, "not_automated_yet", 1)

    async def test_a_step_with_no_bot_asks_whoever_reported(
        self, db, tenant, user, seeded
    ):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await _runs(db, tenant, step, bot, ("handed_over", 9, 1))
        assert await self._asked(db, tenant, c, step) == (True, "not_automated_yet", 1)

    async def test_a_step_people_do_asks_for_none(self, db, tenant, user, seeded):
        """Moved to people, the step is no bot's: nothing to instruct."""
        _bot, c, step = await self._step_with_bot(db, tenant, user)
        await service.update_step(
            db, tenant.id, step["id"], StepUpdate(manual_mode="blocked_judgment")
        )
        needs, todo, count = await self._asked(db, tenant, c, step)
        assert (needs, todo, count) == (False, "unassigned", 0)

    async def test_a_demo_step_closes_on_its_bots_reports(
        self, db, tenant, user, seeded
    ):
        """HRP-1201: a demo waits on no bot - and, with one reporting, on no
        file either."""
        bot, c, step = await self._step_with_bot(db, tenant, user)
        tenant.is_demo = True
        await db.commit()
        assert await self._asked(db, tenant, c, step) == (True, "not_automated_yet", 1)
        await _runs(db, tenant, step, bot, ("handed_over", 1, 1))
        assert await self._asked(db, tenant, c, step) == (False, None, 0)

    async def test_the_route_carries_the_field(
        self, db, tenant, user, seeded, auth_client
    ):
        bot, c, step = await self._step_with_bot(db, tenant, user)
        url = f"/api/work/containers/{c.id}/coverage"
        body = (await auth_client.get(url)).json()
        assert body["steps"][0]["needs_instruction"] is True
        await _runs(db, tenant, step, bot, ("handed_over", 1, 1))
        body = (await auth_client.get(url)).json()
        assert body["steps"][0]["needs_instruction"] is False
        assert body["steps"][0]["todo"] is None


class TestFact:
    async def test_freed_hours_by_lane(self, db, tenant, user, seeded):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha", add=["P1"])
        c = await _container(db, tenant, user)
        # AI does it: the share is 1.
        moves = await _step(db, tenant, c, ["P1"], hours_per_run=0.5, runs_per_year=365)
        # AI drafts, the default share: half the hours stay with the checker.
        drafts = await _step(db, tenant, c, ["P5"], hours_per_run=1, runs_per_year=73)
        # AI drafts with its own share: a fifth stays.
        own = await _step(db, tenant, c, ["P5"], hours_per_run=2, runs_per_year=365)
        await service.update_step(
            db, tenant.id, own["id"], StepUpdate(review_human_share=20)
        )
        # The P1 step's role is another one: the bot comes with its own.
        await _put(db, tenant, moves, bot, manual_pack_id=bot["pack_id"])
        await _put(db, tenant, drafts, bot)
        await _put(db, tenant, own, bot)
        await _runs(db, tenant, moves, bot, ("done", 10, 1), ("handed_over", 2, 2))
        await _runs(db, tenant, drafts, bot, ("handed_over", 4, 1))
        await _runs(
            db,
            tenant,
            own,
            bot,
            ("handed_over", 5, 1),
            # Hours stayed with people, or nothing was done.
            ("escalated", 7, 1),
            ("failed", 9, 1),
        )
        rows, result = await _compute(db, tenant, c)
        assert {r["agent"]["agent_id"] for r in rows.values()} == {bot["id"]}
        fact = result["hours"]["fact_30d"]
        assert fact["freed"] == pytest.approx(12 * 0.5 + 4 * 1 * 0.5 + 5 * 2 * 0.8)
        assert fact["plan_freed"] == pytest.approx(
            30 * 0.5 + 6 * 1 * 0.5 + 30 * 2 * 0.8
        )
        assert (fact["steps_reporting"], fact["ai_steps"]) == (3, 3)
        CoverageRead.model_validate(result)

    async def test_a_step_without_an_estimate_shows_runs_but_frees_nothing(
        self, db, tenant, user, seeded
    ):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        bare = await _step(db, tenant, c, ["P5"], runs_per_year=100)
        priced = await _step(db, tenant, c, ["P5"], hours_per_run=1, runs_per_year=73)
        await _step(db, tenant, c, ["P5"], hours_per_run=1, runs_per_year=73)
        await _runs(db, tenant, bare, bot, ("handed_over", 9, 1))
        await _runs(db, tenant, priced, bot, ("handed_over", 2, 1))
        rows, result = await _compute(db, tenant, c)
        assert rows[bare["id"]]["runs"]["count_30d"] == 9
        fact = result["hours"]["fact_30d"]
        assert fact["freed"] == pytest.approx(2 * 0.5)
        assert fact["plan_freed"] == pytest.approx(6 * 0.5)
        # Reporting is reporting, estimated or not; the third is silent.
        assert (fact["steps_reporting"], fact["ai_steps"]) == (2, 3)

    async def test_a_step_people_do_frees_nothing(self, db, tenant, user, seeded):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        judged = await _step(db, tenant, c, ["P6"], hours_per_run=1, runs_per_year=365)
        await _runs(db, tenant, judged, bot, ("done", 5, 1))
        rows, result = await _compute(db, tenant, c)
        assert rows[judged["id"]]["runs"]["count_30d"] == 5
        assert result["hours"]["fact_30d"] is None

    async def test_an_empty_process(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        result = await coverage.compute(db, tenant.id, c.id)
        assert result["hours"]["fact_30d"] is None
        CoverageRead.model_validate(result)

    async def test_the_list_summary_carries_no_fact(self, db, tenant, user, seeded):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"], hours_per_run=1, runs_per_year=73)
        await _runs(db, tenant, step, bot, ("handed_over", 2, 1))
        result = await coverage.compute(db, tenant.id, c.id)
        assert result["hours"]["fact_30d"] is not None
        assert "fact_30d" not in coverage.summary_of(result)["hours"]

    async def test_the_coverage_endpoint_carries_it(
        self, auth_client, db, tenant, user, seeded
    ):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"], hours_per_run=1, runs_per_year=73)
        await _runs(db, tenant, step, bot, ("handed_over", 2, 1))
        r = await auth_client.get(f"/api/work/containers/{c.id}/coverage")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["hours"]["fact_30d"] == {
            "freed": 1.0,
            "plan_freed": 3.0,
            "steps_reporting": 1,
            "ai_steps": 1,
        }
        [row] = body["steps"]
        assert row["agent"]["reporting"] is False
        assert row["runs"]["by_status_30d"] == {**ZERO, "handed_over": 2}


class TestReplacedSteps:
    async def _ready_session(self, db, tenant, user, c):
        sess = await service.create_session(db, tenant.id, user.id, c.id)
        sess.status = "ready"
        sess.payload = {"steps": [{"title": "New step", "primitives": ["P5"]}]}
        await db.commit()
        return sess

    async def _untouched(self, db, c):
        """As the breakdown wrote it: nothing of the company's own to lose."""
        await db.execute(
            update(WorkStep)
            .where(WorkStep.container_id == c.id)
            .values(state="system_suggested")
        )
        await db.commit()

    async def _rows(self, db, c_id):
        db.expire_all()
        return (
            (
                await db.execute(
                    select(WorkStepRun).where(WorkStepRun.container_id == c_id)
                )
            )
            .scalars()
            .all()
        )

    async def test_regenerating_a_process_with_runs_asks_first(
        self, db, tenant, user, seeded
    ):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        c_id, tenant_id = c.id, tenant.id
        first = await _step(db, tenant, c, ["P5"])
        second = await _step(db, tenant, c, ["P5"])
        await _step(db, tenant, c, ["P5"])
        await self._untouched(db, c)
        await _runs(db, tenant, first, bot, ("handed_over", 3, 1), ("failed", 1, 2))
        await _runs(db, tenant, second, bot, ("handed_over", 1, 20))
        sess = await self._ready_session(db, tenant, user, c)

        with pytest.raises(AppError) as exc:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k-1")
        assert exc.value.status_code == 409
        assert exc.value.code == "work_apply_would_discard"
        # Runs alone: nothing paid for or edited by hand goes.
        assert exc.value.detail["run_steps"] == 2
        assert exc.value.detail["work"] is False

        await service.apply_session(
            db, tenant.id, sess.id, idempotency_key="k-1", force=True
        )
        rows = await self._rows(db, c_id)
        assert len(rows) == 3
        assert {r.step_id for r in rows} == {None}
        assert {r.container_id for r in rows} == {c_id}
        # Out of every figure: no step, no hours.
        result = await coverage.compute(db, tenant_id, c_id)
        assert result["hours"]["fact_30d"] is None

    async def test_old_runs_do_not_ask(self, db, tenant, user, seeded):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])
        await self._untouched(db, c)
        await _runs(db, tenant, step, bot, ("handed_over", 3, 31))
        sess = await self._ready_session(db, tenant, user, c)
        await service.apply_session(db, tenant.id, sess.id, idempotency_key="k-2")

    async def test_edits_alone_ask_with_no_run_steps(self, db, tenant, user, seeded):
        c = await _container(db, tenant, user)
        await _step(db, tenant, c, ["P5"])  # typed in: the company's own
        sess = await self._ready_session(db, tenant, user, c)
        with pytest.raises(AppError) as exc:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k-3")
        assert exc.value.detail["run_steps"] == 0
        assert exc.value.detail["work"] is True

    async def test_edits_and_runs_ask_with_both(self, db, tenant, user, seeded):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        step = await _step(db, tenant, c, ["P5"])  # typed in: the company's own
        await _runs(db, tenant, step, bot, ("handed_over", 2, 1))
        sess = await self._ready_session(db, tenant, user, c)
        with pytest.raises(AppError) as exc:
            await service.apply_session(db, tenant.id, sess.id, idempotency_key="k-4")
        assert exc.value.detail["run_steps"] == 1
        assert exc.value.detail["work"] is True

    async def test_the_409_names_both_on_the_wire(
        self, auth_client, db, tenant, user, seeded
    ):
        c = await _container(db, tenant, user)
        await _step(db, tenant, c, ["P5"])
        sess = await self._ready_session(db, tenant, user, c)
        r = await auth_client.post(
            f"/api/work/decomposition/sessions/{sess.id}/apply",
            json={"idempotency_key": "k-wire-1"},
        )
        assert r.status_code == 409
        body = r.json()
        assert body["code"] == "work_apply_would_discard"
        assert body["detail"]["run_steps"] == 0
        assert body["detail"]["work"] is True
        assert body["detail"]["message"]

    async def test_a_deleted_step_leaves_its_runs_with_the_process(
        self, db, tenant, user, seeded
    ):
        bot = await _agent(db, tenant, user, "drafting", name="Alpha")
        c = await _container(db, tenant, user)
        c_id = c.id
        step = await _step(db, tenant, c, ["P5"])
        await _runs(db, tenant, step, bot, ("handed_over", 3, 1))
        await service.delete_step(db, tenant.id, step["id"])
        [row] = await self._rows(db, c_id)
        assert row.step_id is None and row.container_id == c_id
