"""CR12 WebSocket tests.

Two layers:

1. ConnectionManager unit tests (no network, no FastAPI)
   - local connect/disconnect bookkeeping
   - dispatch routing for user / tenant channels
   - publish_to_user uses the injected Redis client

2. Endpoint + integration tests via Starlette TestClient
   - JWT auth via query param (valid / invalid / wrong-type token)
   - ping → pong heartbeat
   - send_notification fans out to manager.publish_to_user
   - execute_session emits compgen.session.updated on running/ready
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import uuid
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import redis
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

# ---------------------------------------------------------------------------
# 1. ConnectionManager unit tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connect_and_disconnect_track_local_sockets():
    from app.core.websocket import ConnectionManager

    mgr = ConnectionManager()
    ws = MagicMock()
    await mgr.connect("t1", "u1", ws)
    assert ("t1", "u1") in mgr._user_sockets
    assert ws in mgr._user_sockets[("t1", "u1")]
    assert ws in mgr._tenant_sockets["t1"]

    await mgr.disconnect("t1", "u1", ws)
    assert ("t1", "u1") not in mgr._user_sockets
    assert "t1" not in mgr._tenant_sockets


@pytest.mark.asyncio
async def test_dispatch_user_channel_sends_to_local_socket():
    from app.core.websocket import ConnectionManager

    mgr = ConnectionManager()
    ws = MagicMock()
    ws.send_text = AsyncMock()
    await mgr.connect("tenantA", "userA", ws)

    await mgr.dispatch("ws:tenant:tenantA:user:userA", '{"type":"ping"}')
    ws.send_text.assert_awaited_once_with('{"type":"ping"}')


@pytest.mark.asyncio
async def test_dispatch_tenant_channel_sends_to_all_tenant_sockets():
    from app.core.websocket import ConnectionManager

    mgr = ConnectionManager()
    ws_a, ws_b = MagicMock(), MagicMock()
    ws_a.send_text = AsyncMock()
    ws_b.send_text = AsyncMock()
    await mgr.connect("tenantA", "userA", ws_a)
    await mgr.connect("tenantA", "userB", ws_b)

    await mgr.dispatch("ws:tenant:tenantA:broadcast", '{"x":1}')
    ws_a.send_text.assert_awaited_once_with('{"x":1}')
    ws_b.send_text.assert_awaited_once_with('{"x":1}')


@pytest.mark.asyncio
async def test_dispatch_unknown_channel_is_noop():
    from app.core.websocket import ConnectionManager

    mgr = ConnectionManager()
    ws = MagicMock()
    ws.send_text = AsyncMock()
    await mgr.connect("t", "u", ws)
    await mgr.dispatch("not-a-channel", "msg")
    ws.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_publish_to_user_publishes_via_redis_client():
    from app.core.websocket import ConnectionManager, user_channel

    mgr = ConnectionManager()
    fake_redis = MagicMock()
    fake_redis.publish = AsyncMock()
    mgr.set_redis_client(fake_redis)

    payload = {"type": "notification.new", "payload": {"id": "abc"}}
    await mgr.publish_to_user("t1", "u1", payload)

    fake_redis.publish.assert_awaited_once_with(
        user_channel("t1", "u1"), json.dumps(payload)
    )


@pytest.mark.asyncio
async def test_publish_swallows_redis_errors():
    from app.core.websocket import ConnectionManager

    mgr = ConnectionManager()
    fake_redis = MagicMock()
    fake_redis.publish = AsyncMock(side_effect=RuntimeError("boom"))
    mgr.set_redis_client(fake_redis)

    # Must not raise — best-effort.
    await mgr.publish_to_user("t1", "u1", {"type": "x"})


def test_a_worker_delivers_every_event_and_reports_no_failure(caplog):
    """HRP-1422: a Celery worker runs each task in its own ``asyncio.run``.
    A client kept between them belonged to a closed loop: the event went out,
    but every second publish logged "Event loop is closed". Real Redis on
    purpose: a fake has no connection to go stale."""
    from app.config import settings
    from app.core.websocket import ConnectionManager, tenant_channel, user_channel

    mgr = ConnectionManager()
    tenant = uuid.uuid4().hex
    gc.collect()  # what earlier tests left open must not count here
    with (
        redis.Redis.from_url(settings.redis_url, decode_responses=True) as server,
        server.pubsub(ignore_subscribe_messages=True) as inbox,
        warnings.catch_warnings(record=True) as caught,
    ):
        warnings.simplefilter("always")
        inbox.subscribe(user_channel(tenant, "u"), tenant_channel(tenant))
        inbox.get_message(timeout=5)
        inbox.get_message(timeout=5)
        for n in range(3):
            asyncio.run(mgr.publish_to_user(tenant, "u", {"n": n}))
            asyncio.run(mgr.publish_to_tenant(tenant, {"n": n}))
        got = [inbox.get_message(timeout=5) for _ in range(6)]
        gc.collect()

    assert [json.loads(m["data"])["n"] for m in got if m] == [0, 0, 1, 1, 2, 2]
    assert "failed" not in caplog.text
    # Each task closed its connection instead of leaving it to the collector.
    assert [str(w.message) for w in caught if "unclosed" in str(w.message)] == []


@pytest.mark.asyncio
async def test_a_failed_publish_silences_the_next_ones_for_a_while():
    """HRP-1422: with Redis down every event would cost its own timeout."""
    from app.core.websocket import ConnectionManager

    mgr = ConnectionManager()
    fake_redis = MagicMock(publish=AsyncMock(side_effect=ConnectionError("down")))
    mgr.set_redis_client(fake_redis)
    await mgr.publish_to_user("t", "u1", {})
    await mgr.publish_to_user("t", "u2", {})
    assert fake_redis.publish.await_count == 1

    mgr._paused_until = 0.0  # the pause is over
    await mgr.publish_to_user("t", "u3", {})
    assert fake_redis.publish.await_count == 2


@pytest.mark.asyncio
async def test_the_events_a_screen_waits_for_are_never_paused(monkeypatch):
    """HRP-1422: the last event of a generation or of a step breakdown goes
    out even during the pause after a failed publish; the bell and the ticks of
    the progress heed it."""
    from app.core.websocket import manager
    from app.modules.ai_competence_generation import tasks as generation
    from app.modules.work import tasks as breakdown

    redis_stub = MagicMock(publish=AsyncMock(side_effect=ConnectionError("down")))
    monkeypatch.setattr(manager, "_redis", redis_stub)
    await manager.publish_to_user("t", "u", {"type": "notification.new"})
    redis_stub.publish = AsyncMock()

    await manager.publish_to_user("t", "u", {"type": "notification.new"})
    await generation._broadcast_session_update(
        session_id="s", tenant_id="t", user_id="u", status="ready"
    )
    await generation._broadcast_progress("t", "u", "s", "indicators")
    await breakdown._broadcast(
        SimpleNamespace(
            id="s",
            container_id="c",
            tenant_id="t",
            user_id="u",
            status="done",
            phase=None,
        )
    )
    sent = [json.loads(c.args[1])["type"] for c in redis_stub.publish.await_args_list]
    assert sent[0] == "compgen.session.updated"
    assert not {"notification.new", "compgen.progress"} & set(sent)
    assert len(sent) == 2


@pytest.mark.asyncio
async def test_the_indicator_ticks_share_one_connection(monkeypatch):
    """HRP-1422: the generation sends one event per indicator."""
    from app.core import websocket
    from app.modules.ai_competence_generation import tasks

    opened: list[object] = []
    ticks: list[int] = []

    @contextlib.asynccontextmanager
    async def _client():
        async def _publish(_channel, raw):
            event = json.loads(raw)["payload"]
            if event["phase"] == "indicators":
                ticks.append(event["current"])

        opened.append(client := MagicMock(publish=_publish))
        yield client

    monkeypatch.setattr(websocket, "manager", websocket.ConnectionManager())
    monkeypatch.setattr(websocket, "redis_client", _client)
    monkeypatch.setattr(tasks, "PROGRESS_INDICATOR_STEP_DELAY_S", 0)
    await tasks._stream_progress_after_parse(
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        {"indicators": [{}] * 5},
        "indicators",
        None,
    )
    assert ticks == [1, 2, 3, 4, 5]
    assert len(opened) == 2  # the "competences" event and the whole run of ticks
    assert websocket.manager._redis is None


@pytest.mark.asyncio
async def test_a_web_process_publishes_through_the_client_of_its_listener(monkeypatch):
    from app.core.websocket import ConnectionManager

    def _no_second_client():
        raise AssertionError("a web process opens one client")

    monkeypatch.setattr("app.core.websocket.redis_client", _no_second_client)
    mgr = ConnectionManager()
    tenant = uuid.uuid4().hex
    inbox: asyncio.Queue[str] = asyncio.Queue()
    await mgr.connect(tenant, "u", MagicMock(send_text=inbox.put))
    await mgr.start_listener()
    try:
        async with asyncio.timeout(5):
            while inbox.empty():  # until the subscription is up
                await asyncio.sleep(0.05)
                if mgr._redis is not None:
                    await mgr.publish_to_user(tenant, "u", {"n": "warm-up"})
            client = mgr._redis
            for n in range(3):
                await mgr.publish_to_user(tenant, "u", {"n": n})
            got: list[object] = []
            while len(got) < 3:
                n = json.loads(await inbox.get())["n"]
                if n != "warm-up":
                    got.append(n)
        assert got == [0, 1, 2]
        assert mgr._redis is client
    finally:
        await mgr.stop_listener()


# ---------------------------------------------------------------------------
# 2. Endpoint tests via Starlette TestClient
# ---------------------------------------------------------------------------


@pytest.fixture
def ws_client(user, access_token):
    """TestClient with get_db pointed at a fresh engine.

    The TestClient drives the app on its own anyio portal/loop, distinct
    from the outer pytest-asyncio loop. Reusing the test `db` session
    across that boundary triggers asyncpg's "different loop" guard, so
    we spin up a dedicated engine inside the override.
    """
    from app.config import settings as app_settings
    from app.database import get_db
    from app.main import app
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )

    test_db_url = app_settings.database_url.rsplit("/", 1)[0] + "/hrpulsar_test"

    # Create the engine lazily inside the portal loop on first use.
    state: dict[str, object] = {"engine": None, "factory": None}

    async def _override_get_db():
        if state["factory"] is None:
            engine = create_async_engine(test_db_url, echo=False)
            state["engine"] = engine
            state["factory"] = async_sessionmaker(
                engine, class_=AsyncSession, expire_on_commit=False
            )
        factory = state["factory"]
        async with factory() as session:  # type: ignore[misc]
            yield session

    app.dependency_overrides[get_db] = _override_get_db

    # WS endpoint opens its own short-lived session via `async_session()` (not
    # via Depends). Repoint that factory at the test DB for the test run.
    from app.modules.notification import router as notif_router

    original_factory = notif_router.async_session

    def _factory_proxy():
        if state["factory"] is None:
            engine = create_async_engine(test_db_url, echo=False)
            state["engine"] = engine
            state["factory"] = async_sessionmaker(
                engine, class_=AsyncSession, expire_on_commit=False
            )
        return state["factory"]()  # type: ignore[misc]

    notif_router.async_session = _factory_proxy  # type: ignore[assignment]
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, access_token
    finally:
        notif_router.async_session = original_factory  # type: ignore[assignment]
        app.dependency_overrides.clear()
    # The engine outlives the TestClient portal — dispose is a best-effort
    # noop here; the test process tearing down releases its connections.


def test_ws_rejects_invalid_token(ws_client):
    client, _ = ws_client
    # Starlette's TestClient raises WebSocketDisconnect when the server
    # closes the connection before accept (1008 policy violation here).
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/ws?token=not-a-real-jwt"),
    ):
        pass


def test_ws_rejects_refresh_token(ws_client, user, tenant):
    from app.core.security import create_refresh_token

    client, _ = ws_client
    refresh = create_refresh_token(str(user.id), str(tenant.id))
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(f"/api/ws?token={refresh}"),
    ):
        pass


def test_ws_accepts_valid_jwt_and_pong(ws_client):
    client, token = ws_client
    with client.websocket_connect(f"/api/ws?token={token}") as ws:
        ws.send_text(json.dumps({"type": "ping"}))
        msg = ws.receive_text()
        assert json.loads(msg) == {"type": "pong"}


def test_ws_disconnect_cleans_up_manager(ws_client, user):
    from app.core.websocket import manager

    client, token = ws_client
    user_id = str(user.id)
    tenant_id = str(user.tenant_id)
    with client.websocket_connect(f"/api/ws?token={token}") as ws:
        ws.send_text(json.dumps({"type": "ping"}))
        ws.receive_text()
        # Connection is registered while the socket is open.
        assert (tenant_id, user_id) in manager._user_sockets

    # On exit, TestClient closes the socket; the endpoint's finally-block
    # runs disconnect() which removes the empty bucket.
    assert (tenant_id, user_id) not in manager._user_sockets


# ---------------------------------------------------------------------------
# 3. Integration with notification_service.send_notification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_notification_publishes_to_user(db, user, tenant):
    from app.modules.notification import service as notification_service
    from app.modules.notification.models import NotificationTemplate

    db.add(
        NotificationTemplate(
            code="cr12_test_template",
            subject_template="Hello {{ recipient_name }}",
            body_template="Body for {{ recipient_name }}",
        )
    )
    await db.commit()

    with patch(
        "app.core.websocket.manager.publish_to_user",
        new=AsyncMock(),
    ) as pub:
        await notification_service.send_notification(
            db,
            tenant.id,
            "cr12_test_template",
            user.id,
            user.email,
            {"recipient_name": user.first_name or user.email},
            event_type="general",
        )

    assert pub.await_count == 1
    args, _ = pub.call_args
    assert args[0] == str(tenant.id)
    assert args[1] == str(user.id)
    payload = args[2]
    assert payload["type"] == "notification.new"
    assert payload["payload"]["template_code"] == "cr12_test_template"


# ---------------------------------------------------------------------------
# 4. Integration with execute_session — broadcast for running / ready
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_execute_session_broadcasts_running_and_ready(db, user, tenant):
    """Drive a `competence_indicators` session through pending → ready and
    verify the manager received `running` and `ready` events.

    LLM is mocked: `_generate_with_retries` returns a minimal valid model.
    """
    from app.modules.ai_competence_generation import tasks
    from app.modules.ai_competence_generation.models import (
        CompetenceGenerationSession,
    )
    from app.modules.ai_competence_generation.schemas import (
        GeneratedIndicator,
        GeneratedIndicatorsSchema,
    )
    from app.modules.competence.models import (
        Competence,
        CompetenceGroup,
        SkillLevel,
    )
    from sqlalchemy.ext.asyncio import async_sessionmaker

    group = CompetenceGroup(tenant_id=tenant.id, title="G")
    db.add(group)
    await db.commit()
    await db.refresh(group)

    comp = Competence(tenant_id=tenant.id, title="C", group_id=group.id)
    db.add(comp)
    db.add(SkillLevel(tenant_id=tenant.id, title="basic", sort_index=1))
    await db.commit()
    await db.refresh(comp)

    sess = CompetenceGenerationSession(
        tenant_id=tenant.id,
        user_id=user.id,
        scope="competence_indicators",
        target_id=comp.id,
        params={"with_indicators": True},
        base_snapshot={"competence": {"indicators": []}},
        status="pending",
    )
    db.add(sess)
    await db.commit()
    await db.refresh(sess)

    fake_result = GeneratedIndicatorsSchema(
        indicators=[GeneratedIndicator(title="ind1", skill_level="basic")]
    )

    bind = db.bind  # AsyncEngine bound to the test DB

    factory = async_sessionmaker(bind, expire_on_commit=False)

    with (
        patch.object(
            tasks,
            "_generate_with_retries",
            new=AsyncMock(return_value=(fake_result, None)),
        ),
        patch(
            "app.core.websocket.manager.publish_to_user",
            new=AsyncMock(),
        ) as pub,
    ):
        result = await tasks.execute_session(factory, sess.id)

    assert result["status"] == "ready"

    # HRP-71 phase 4 mixes `compgen.progress` events into the same publisher;
    # only `compgen.session.updated` carries `status`, so filter before reading.
    statuses = [
        call.args[2]["payload"]["status"]
        for call in pub.call_args_list
        if call.args[2].get("type") == "compgen.session.updated"
    ]
    assert "running" in statuses
    assert "ready" in statuses
    types = {call.args[2]["type"] for call in pub.call_args_list}
    assert "compgen.session.updated" in types


@pytest.mark.asyncio
async def test_execute_session_broadcasts_error(db, user, tenant):
    """A bogus target_id triggers `_terminate` which should still broadcast."""
    from app.modules.ai_competence_generation import tasks
    from app.modules.ai_competence_generation.models import (
        CompetenceGenerationSession,
    )
    from sqlalchemy.ext.asyncio import async_sessionmaker

    sess = CompetenceGenerationSession(
        tenant_id=tenant.id,
        user_id=user.id,
        scope="group",  # but target_id is None below → insufficient_data
        target_id=None,
        params={},
        base_snapshot={},
        status="pending",
    )
    db.add(sess)
    await db.commit()
    await db.refresh(sess)

    factory = async_sessionmaker(db.bind, expire_on_commit=False)

    with patch(
        "app.core.websocket.manager.publish_to_user",
        new=AsyncMock(),
    ) as pub:
        result = await tasks.execute_session(factory, sess.id)

    assert result["status"] == "error"
    assert result["error_code"] == "insufficient_data"

    statuses = [
        call.args[2]["payload"]["status"]
        for call in pub.call_args_list
        if call.args[2].get("type") == "compgen.session.updated"
    ]
    assert "running" in statuses
    assert "error" in statuses


def test_ws_rejects_token_minted_before_the_current_epoch(ws_client, user, tenant):
    """Review B7: the socket used to skip the ``ver`` check that every HTTP
    request makes, so a token revoked by a password change kept streaming."""
    from app.core.security import create_access_token

    client, _ = ws_client
    stale = create_access_token(
        str(user.id), str(tenant.id), token_version=user.token_version + 1
    )
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(f"/api/ws?token={stale}"),
    ):
        pass
