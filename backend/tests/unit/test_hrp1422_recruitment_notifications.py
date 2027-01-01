"""HRP-1422: recruitment sends through the notification service.

One test per state of the recipient or the template. Most run twice: over
``_async_dispatch`` (requests) and over ``notify_sync`` in a session of its
own, as a Celery task holds one - rows expire on every commit there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from app.config import settings
from app.core import celery_signals, events
from app.core.redis import LIVE_EVENT_TIMEOUT_S
from app.core.websocket import manager
from app.modules.auth.models import User
from app.modules.company.models import Tenant
from app.modules.notification import service as notification_service
from app.modules.notification.models import (
    Notification,
    NotificationPreference,
    NotificationTemplate,
)
from app.modules.recruitment import notifications
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from tests.conftest import TEST_DB_URL

EVENT = "recruitment.interview.transcript_ready"
Send = Callable[..., Awaitable[int]]


@pytest.fixture(autouse=True)
def _locales(monkeypatch):
    monkeypatch.setattr(settings, "available_locales", "de,en")
    monkeypatch.setattr(settings, "default_locale", "en")


@pytest_asyncio.fixture
async def code(db: AsyncSession, monkeypatch) -> str:
    """A template of its own (en and de) behind ``EVENT``."""
    code = f"t1422.{uuid.uuid4().hex[:8]}"
    for locale, subject in (
        ("en", "Transcript ready: {{ candidate_name }}"),
        ("de", "Transkript bereit: {{ candidate_name }}"),
    ):
        db.add(
            NotificationTemplate(
                code=code, locale=locale, subject_template=subject, body_template="x"
            )
        )
    await db.commit()
    monkeypatch.setitem(notifications.EVENT_TEMPLATE, EVENT, code)
    return code


@pytest.fixture
def letters(monkeypatch) -> list[tuple[str, str]]:
    """``(address, subject)`` of every letter handed to the mailer."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        notification_service,
        "enqueue_email",
        lambda to, subject, *a, **k: sent.append((to, subject)),
    )
    return sent


@pytest.fixture
def live(monkeypatch) -> list[tuple[str, dict]]:
    """``(user id, message)`` of every live event, from either path."""
    seen: list[tuple[str, dict]] = []

    async def _to_user(tenant_id, user_id, payload):
        json.dumps(payload)
        seen.append((user_id, payload))

    def _publish(channel, raw):
        seen.append((channel.rsplit(":", 1)[1], json.loads(raw)))

    monkeypatch.setattr(manager, "publish_to_user", _to_user)
    monkeypatch.setattr(
        celery_signals, "_get_publisher", lambda: SimpleNamespace(publish=_publish)
    )
    return seen


async def _send_async(db: AsyncSession, tenant_id, users, context) -> int:
    return await notifications._async_dispatch(
        db,
        tenant_id=tenant_id,
        template_code=notifications.EVENT_TEMPLATE[EVENT],
        event_type=EVENT,
        recipients=users,
        context=context,
    )


async def _send_sync(db: AsyncSession, tenant_id, users, context, **kwargs) -> int:
    ids = [u.id for u in users]

    def _task() -> int:
        engine = create_engine(TEST_DB_URL.replace("+asyncpg", "+psycopg2"))
        try:
            with Session(engine) as own:
                return notifications.notify_sync(
                    own,
                    event=EVENT,
                    tenant_id=tenant_id,
                    recipient_ids=ids,
                    context=context,
                    **kwargs,
                )
        finally:
            engine.dispose()

    return await asyncio.to_thread(_task)


@pytest.fixture(params=[_send_async, _send_sync], ids=["request", "celery"])
def send(request) -> Send:
    return request.param


async def _colleague(db: AsyncSession, tenant, **fields: Any) -> User:
    defaults = {
        "email": f"c-{uuid.uuid4().hex[:8]}@test.com",
        "first_name": "Col",
        "last_name": "League",
    }
    other = User(password_hash="x", tenant_id=tenant.id, **(defaults | fields))
    db.add(other)
    await db.commit()
    return other


async def _mute(db: AsyncSession, user, *channels: str) -> None:
    for channel in channels:
        db.add(
            NotificationPreference(
                user_id=user.id, event_type=EVENT, channel=channel, enabled=False
            )
        )
    await db.commit()


async def _rows(db: AsyncSession, *users) -> dict[uuid.UUID, list[Notification]]:
    found: dict[uuid.UUID, list[Notification]] = {u.id: [] for u in users}
    for row in await db.scalars(
        select(Notification)
        .where(Notification.recipient_id.in_(found))
        .execution_options(populate_existing=True)
    ):
        found[row.recipient_id].append(row)
    return found


async def test_both_channels_give_a_row_a_letter_and_a_live_event(
    db, tenant, user, code, letters, live, send
):
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann Lee"}) == 1

    (row,) = (await _rows(db, user))[user.id]
    assert row.status == "sent" and row.sent_at is not None
    assert row.context["title"] == "Transcript ready: Ann Lee"
    assert row.context["recipient_name"] == f"{user.first_name} {user.last_name}"
    assert letters == [(user.email, "Transcript ready: Ann Lee")]
    ((user_id, message),) = live
    assert user_id == str(user.id)
    assert message["type"] == "notification.new"
    assert message["payload"]["id"] == str(row.id)
    assert message["payload"]["template_code"] == code
    assert message["payload"]["context"] == row.context
    assert message["payload"]["created_at"]


async def test_in_app_off_leaves_the_letter_only(
    db, tenant, user, code, letters, live, send
):
    await _mute(db, user, "in_app")
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 1
    assert (await _rows(db, user))[user.id] == []
    assert len(letters) == 1
    assert live == []


@pytest.mark.parametrize("reason", ["email off", "no address"])
async def test_no_letter_still_gives_a_sent_row(
    db, tenant, user, code, letters, live, send, reason
):
    if reason == "email off":
        await _mute(db, user, "email")
    else:
        user = await _colleague(db, tenant, email="")
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 1
    (row,) = (await _rows(db, user))[user.id]
    assert row.status == "sent"
    assert letters == []
    assert len(live) == 1


async def test_both_channels_off_is_zero(db, tenant, user, code, letters, live, send):
    await _mute(db, user, "in_app", "email")
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 0
    assert (await _rows(db, user))[user.id] == []
    assert letters == live == []


async def test_each_recipient_reads_the_title_in_their_language(
    db, tenant, user, code, letters, live, send
):
    german = await _colleague(db, tenant, language="de", first_name="Dora")
    context = {"candidate_name": "Ann", "link": "/recruitment/x"}

    assert await send(db, tenant.id, [user, german], context) == 2

    rows = await _rows(db, user, german)
    assert rows[user.id][0].context["title"] == "Transcript ready: Ann"
    assert rows[german.id][0].context["title"] == "Transkript bereit: Ann"
    assert rows[german.id][0].context["recipient_name"] == "Dora League"
    assert rows[german.id][0].context["link_url"].endswith("/recruitment/x")
    assert sorted(letters) == sorted(
        [
            (user.email, "Transcript ready: Ann"),
            (german.email, "Transkript bereit: Ann"),
        ]
    )
    # The caller's dict goes on to the next event as it came.
    assert context == {"candidate_name": "Ann", "link": "/recruitment/x"}


async def test_a_language_without_a_row_reads_english(
    db, tenant, code, letters, live, send
):
    german = await _colleague(db, tenant, language="de")
    row = await db.scalar(
        select(NotificationTemplate).where(
            NotificationTemplate.code == code, NotificationTemplate.locale == "de"
        )
    )
    await db.delete(row)
    await db.commit()
    assert await send(db, tenant.id, [german], {"candidate_name": "Ann"}) == 1
    assert letters == [(german.email, "Transcript ready: Ann")]


async def test_a_missing_template_is_one_error_for_the_whole_dispatch(
    db, tenant, user, letters, live, send, monkeypatch, caplog
):
    missing = f"missing.{uuid.uuid4().hex[:8]}"
    monkeypatch.setitem(notifications.EVENT_TEMPLATE, EVENT, missing)
    other = await _colleague(db, tenant)
    with caplog.at_level(logging.WARNING):
        assert await send(db, tenant.id, [user, other], {}) == 0
    said = [r for r in caplog.records if missing in r.getMessage()]
    assert [(r.levelname, r.name) for r in said] == [
        ("ERROR", notification_service.__name__)
    ]
    assert (await _rows(db, user))[user.id] == []
    assert letters == live == []


async def test_a_letter_that_does_not_render_costs_one_recipient(
    db, tenant, user, code, letters, live, send, caplog
):
    broken = await _colleague(db, tenant, first_name="Bro", last_name="Ken")
    row = await db.scalar(
        select(NotificationTemplate).where(
            NotificationTemplate.code == code, NotificationTemplate.locale == "en"
        )
    )
    # Divides by zero for "Bro Ken" alone.
    row.body_template = "{{ 1 / (recipient_name | replace('Bro Ken', '') | length) }}"
    await db.commit()

    assert await send(db, tenant.id, [broken, user], {"candidate_name": "Ann"}) == 1

    rows = await _rows(db, user, broken)
    assert (len(rows[user.id]), len(rows[broken.id])) == (1, 0)
    assert [to for to, _ in letters] == [user.email]
    failed = [r for r in caplog.records if "render failed" in r.getMessage()]
    assert len(failed) == 1 and failed[0].exc_info


async def test_a_letter_that_could_not_be_queued_leaves_the_row_unsent(
    db, tenant, user, code, live, send, monkeypatch, caplog
):
    def _down(*_a, **_k):
        raise RuntimeError("mailer down")

    monkeypatch.setattr(notification_service, "enqueue_email", _down)
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 1
    (row,) = (await _rows(db, user))[user.id]
    assert row.status != "sent" and row.sent_at is None
    assert len([r for r in caplog.records if "enqueue failed" in r.getMessage()]) == 1

    # Without the row there is nothing that reached them.
    await _mute(db, user, "in_app")
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 0


async def test_a_database_failure_keeps_what_was_sent_before_it(
    db, tenant, user, code, letters, live, send, monkeypatch
):
    other = await _colleague(db, tenant)
    by_address = {u.email: SimpleNamespace(id=u.id) for u in (user, other)}
    real = notification_service._deliver

    def _second_fails(*args, **kwargs):
        if letters:
            raise ConnectionError("database gone")
        return real(*args, **kwargs)

    monkeypatch.setattr(notification_service, "_deliver", _second_fails)
    with pytest.raises(ConnectionError):
        await send(db, tenant.id, [user, other], {"candidate_name": "Ann"})
    await db.rollback()

    ((address, _),) = letters
    rows = await _rows(db, *by_address.values())
    assert {a: len(rows[u.id]) for a, u in by_address.items()} == {
        a: int(a == address) for a in by_address
    }


async def test_the_failure_stops_at_the_event_bus(
    db, tenant, user, code, letters, monkeypatch, caplog
):
    async def _gone(*_a, **_k):
        raise ConnectionError("database gone")

    async def _handler(data):
        await notifications.on_interview_transcript_ready(data, db=db)

    monkeypatch.setattr(notifications, "send_notification", _gone)
    monkeypatch.setitem(events._handlers, "t1422", [_handler])
    await events.publish(
        "t1422", {"tenant_id": str(tenant.id), "interviewer_id": str(user.id)}
    )
    assert "Event handler error for t1422" in caplog.text


async def test_a_bulk_action_is_announced_live_one_by_one(
    db, tenant, user, code, letters, live, monkeypatch
):
    monkeypatch.setitem(
        notifications.EVENT_TEMPLATE, "recruitment.candidate.attached", code
    )
    # Three candidates in one bulk action: three rows, letters and toasts.
    for name in ("Ann", "Bea", "Cid"):
        await notifications.on_candidate_attached(
            {
                "tenant_id": str(tenant.id),
                "candidate_name": name,
                "owner_id": str(user.id),
                "actor_id": str(uuid.uuid4()),
            },
            db=db,
        )
    expected = [f"Transcript ready: {name}" for name in ("Ann", "Bea", "Cid")]
    assert len((await _rows(db, user))[user.id]) == 3
    assert [subject for _, subject in letters] == expected
    assert [m["payload"]["context"]["title"] for _, m in live] == expected


async def test_a_demo_sandbox_gets_the_row_and_the_live_event(
    db, tenant, user, code, live, send, monkeypatch
):
    """The letter is dropped by the mailer, which reads the tenant it is
    given (``test_demo_email_gate.py``)."""
    (await db.get(Tenant, tenant.id)).is_demo = True
    await db.commit()
    gated: list[str] = []
    monkeypatch.setattr(
        notification_service,
        "enqueue_email",
        lambda *a, tenant_id, **k: gated.append(tenant_id),
    )
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 1
    assert len((await _rows(db, user))[user.id]) == 1
    assert len(live) == 1
    assert gated == [str(tenant.id)]


async def test_a_repeated_task_sends_again(db, tenant, user, code, letters, live):
    for _ in range(2):
        assert await _send_sync(db, tenant.id, [user], {"candidate_name": "Ann"}) == 1
    assert len((await _rows(db, user))[user.id]) == 2
    assert len(letters) == len(live) == 2


async def test_redis_down_costs_the_live_event_only(
    db, tenant, user, code, letters, send, monkeypatch, caplog
):
    def _down(*_a, **_k):
        raise ConnectionError("redis down")

    monkeypatch.setattr("app.core.websocket.redis_client", _down)
    monkeypatch.setattr(celery_signals, "_get_publisher", _down)
    assert await send(db, tenant.id, [user], {"candidate_name": "Ann"}) == 1
    assert len((await _rows(db, user))[user.id]) == 1
    assert len(letters) == 1
    assert "redis down" in caplog.text


@pytest.mark.parametrize("answers", [False, True], ids=["refuses", "hangs"])
async def test_redis_down_costs_one_wait_for_all_recipients(
    db, tenant, user, code, letters, send, monkeypatch, answers
):
    """``hangs``: the host takes the connection and says nothing."""
    people = [user, *[await _colleague(db, tenant) for _ in range(3)]]
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        if answers:
            server.listen()
        port = server.getsockname()[1]
        monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:{port}/0")
        monkeypatch.setattr(manager, "_redis", None)
        monkeypatch.setattr(celery_signals, "_PUBLISHER", None)
        started = time.monotonic()
        assert await send(db, tenant.id, people, {"candidate_name": "Ann"}) == 4
        spent = time.monotonic() - started
    assert spent < 2 * LIVE_EVENT_TIMEOUT_S
    assert [len((await _rows(db, u))[u.id]) for u in people] == [1] * 4
    assert len(letters) == 4


async def test_nobody_named_goes_to_the_hiring_users(
    db, tenant, user, code, letters, live
):
    # ``user`` is the tenant's admin.
    context = {"candidate_name": "Ann"}
    assert await _send_sync(db, tenant.id, [], context) == 0
    assert await _send_sync(db, tenant.id, [], context, fallback_admins=True) == 1
    assert letters == [(user.email, "Transcript ready: Ann")]


async def test_another_tenants_user_is_not_reached(
    db, tenant, user, code, letters, live
):
    foreign = Tenant(name="Other", slug=f"o-{uuid.uuid4().hex[:8]}")
    db.add(foreign)
    await db.commit()
    stranger = await _colleague(db, foreign)
    sent = await _send_sync(db, tenant.id, [stranger, user], {"candidate_name": "Ann"})
    assert sent == 1
    assert (await _rows(db, stranger))[stranger.id] == []
    assert [to for to, _ in letters] == [user.email]
    assert [to for to, _ in live] == [str(user.id)]
