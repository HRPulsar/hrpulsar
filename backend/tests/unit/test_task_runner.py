"""Celery tasks that run an async body on a short-lived engine (HRP-1401).

The task opens the engine, hands its body a session of the worker's own and
returns what the body returned. These tests swap the body and keep the rest:
the session they receive is real and answers a query.
"""

from __future__ import annotations

import uuid

import pytest
from app.config import settings
from app.core import task_runner
from app.core.task_runner import run_with_async_session
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def _answers(db: AsyncSession) -> bool:
    return (await db.execute(text("SELECT 1"))).scalar_one() == 1


def test_the_runner_returns_what_the_body_returns() -> None:
    async def _body(session_factory) -> tuple[bool, bool]:
        async with session_factory() as first, session_factory() as second:
            return await _answers(first), await _answers(second)

    assert run_with_async_session(_body) == (True, True)


def test_the_runner_lets_the_body_s_exception_through_and_closes_the_engine() -> None:
    engines: list = []

    async def _body(session_factory) -> None:
        async with session_factory() as db:
            await _answers(db)
            engines.append(db.bind)
        raise LookupError("no such row")

    with pytest.raises(LookupError, match="no such row"):
        run_with_async_session(_body)
    # Disposed: the pool the body used holds no connection any more.
    assert engines[0].pool.checkedout() == 0
    assert engines[0].pool.checkedin() == 0


def test_the_runner_s_pool_is_two_connections_and_two_more_on_demand(
    monkeypatch,
) -> None:
    """One runner serves every task module, so its pool is the pool of each:
    a change here changes how many connections every task may hold."""
    built: list[dict] = []
    make_engine = task_runner.make_async_engine

    def _spy(url, **kwargs):
        built.append({"url": url, **kwargs})
        return make_engine(url, **kwargs)

    async def _body(session_factory) -> tuple[int, int, int]:
        async with (
            session_factory() as first,
            session_factory() as second,
            session_factory() as third,
            session_factory() as fourth,
        ):
            for db in (first, second, third, fourth):
                assert await _answers(db)
            pool = first.bind.pool
            return pool.size(), pool.checkedout(), pool.overflow()

    monkeypatch.setattr(task_runner, "make_async_engine", _spy)
    # Four sessions held at once: the two of the pool and both of its overflow.
    assert run_with_async_session(_body) == (2, 4, 2)
    assert built == [
        {
            "url": settings.database_url,
            "pool_size": 2,
            "max_overflow": 2,
            "pool_recycle": 300,
            "pool_pre_ping": True,
        }
    ]


def test_gdpr_export_task_runs_its_body_on_a_session_of_its_own(monkeypatch) -> None:
    from app.modules.recruitment import gdpr_service
    from app.modules.recruitment.tasks import run_gdpr_export_task

    request_id = uuid.uuid4()
    seen: list[tuple[bool, uuid.UUID]] = []

    async def _export(db: AsyncSession, asked: uuid.UUID) -> dict:
        seen.append((await _answers(db), asked))
        return {"status": "completed", "request_id": str(asked)}

    monkeypatch.setattr(gdpr_service, "_perform_gdpr_export", _export)
    assert run_gdpr_export_task.run(str(request_id)) == {
        "status": "completed",
        "request_id": str(request_id),
    }
    assert seen == [(True, request_id)]


def test_gdpr_export_task_reports_a_crash_as_an_error_dict(monkeypatch) -> None:
    from app.modules.recruitment import gdpr_service
    from app.modules.recruitment.tasks import run_gdpr_export_task

    async def _crash(db: AsyncSession, asked: uuid.UUID) -> dict:
        raise RuntimeError("storage down")

    monkeypatch.setattr(gdpr_service, "_perform_gdpr_export", _crash)
    assert run_gdpr_export_task.run(str(uuid.uuid4())) == {
        "status": "error",
        "error": "storage down",
    }


def test_gdpr_export_task_answers_an_empty_dict_for_a_body_that_returns_nothing(
    monkeypatch,
) -> None:
    from app.modules.recruitment import gdpr_service
    from app.modules.recruitment.tasks import run_gdpr_export_task

    async def _nothing(db: AsyncSession, asked: uuid.UUID) -> None:
        return None

    monkeypatch.setattr(gdpr_service, "_perform_gdpr_export", _nothing)
    assert run_gdpr_export_task.run(str(uuid.uuid4())) == {}


def test_purge_task_runs_its_body_on_a_session_of_its_own(monkeypatch) -> None:
    from app.modules.recruitment import interview_service
    from app.modules.recruitment.tasks import purge_archived_interviews_task

    seen: list[bool] = []

    async def _purge(db: AsyncSession) -> int:
        seen.append(await _answers(db))
        return 3

    monkeypatch.setattr(interview_service, "purge_expired_archived_interviews", _purge)
    assert purge_archived_interviews_task.run() == {"status": "ok", "purged": 3}
    assert seen == [True]
