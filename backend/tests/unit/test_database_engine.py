"""Regression guards for the asyncpg engine settings introduced after a
2026-04 connection-pool lockup (stuck `idle in transaction` backends).
"""

import inspect

from app.config import Settings
from app.core import health
from app.database import engine
from app.modules.notification import router as notification_router
from sqlalchemy import make_url

from tests.conftest import TEST_DB_URL


def test_engine_pre_ping_enabled():
    assert engine.pool._pre_ping is True


def test_engine_tcp_keepalives_propagated():
    cparams = inspect.getclosurevars(engine.pool._creator).nonlocals["cparams"]
    server_settings = cparams.get("server_settings", {})
    assert server_settings.get("tcp_keepalives_idle") == "60"
    assert server_settings.get("tcp_keepalives_interval") == "10"
    assert server_settings.get("tcp_keepalives_count") == "6"


def test_engine_pool_capacity():
    pool = engine.pool
    assert pool.size() == 10
    assert pool._max_overflow == 20
    assert pool._timeout == 10
    assert pool._recycle == 1800


def test_the_app_engine_is_on_the_test_database():
    """HRP-1421: the audit's failure row, the demo activity touch and the
    billing markers go through the app's own engine, not the ``db`` fixture.
    conftest has to repoint the setting before ``app.database`` is imported.
    """
    name = make_url(TEST_DB_URL).database
    assert name == "hrpulsar_test"
    assert engine.url.database == name
    assert Settings().database_url == TEST_DB_URL
    # Imported by name, so patching ``app.database.async_session`` misses them.
    for module in (health, notification_router):
        assert module.async_session.kw["bind"] is engine
