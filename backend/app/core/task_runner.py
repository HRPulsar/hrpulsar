"""Run an async body from a Celery task on an engine of its own."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.database import make_async_engine


def run_with_async_session(
    coro_factory: Callable[[async_sessionmaker[AsyncSession]], Awaitable[Any]],
) -> Any:
    """Wrap a coroutine with a freshly-created async engine + session factory.

    A new engine per task run keeps the connection pool tied to the event
    loop that asyncio.run() creates. Sharing app.database.engine across
    Celery's prefork workers risks asyncpg "loop is closed" errors when a
    second task lands on the same worker — short-lived engines avoid that.
    """

    async def _inner() -> Any:
        engine = make_async_engine(
            settings.database_url,
            pool_size=2,
            max_overflow=2,
            pool_recycle=300,
            pool_pre_ping=True,
        )
        session_factory = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        try:
            return await coro_factory(session_factory)
        finally:
            await engine.dispose()

    return asyncio.run(_inner())
