import os
import uuid

# Disable Sentry in tests — must be set before app.main import triggers init_sentry()
os.environ["SENTRY_DSN"] = ""
# Force onprem mode so billing wrappers don't activate (avoids FK issues with mock user IDs)
os.environ["DEPLOYMENT_MODE"] = "onprem"
# HRP-391: DEMO_ENABLED=true is rejected outside SaaS at Settings() time.
# The suite runs onprem (above) regardless of the operator's .env, so pin
# the flag off too — demo tests opt in via monkeypatch on settings.
os.environ["DEMO_ENABLED"] = "false"
# HRP-576: the per-recipient invitation cap counts in real Redis, which
# outlives a test run — fixture emails like ext@example.com would pile up
# across runs and start refusing unrelated invites. Off by default; the
# tests that cover the cap turn it back on via monkeypatch.
os.environ["INVITE_MAIL_CAP_PER_RECIPIENT_PER_HOUR"] = "0"
# Same story for the per-user feedback cap (HRP-586): real Redis outlives
# a run, so fixture users would pile up 429s across runs.
os.environ["FEEDBACK_RATE_LIMIT_PER_USER_PER_HOUR"] = "0"
# HRP-816: a real provider in the operator's .env would let any test that
# reaches send_email unmocked deliver real mail. Tests that need a provider
# patch settings; test_no_email_provider_in_tests guards this block.
os.environ["RESEND_API_KEY"] = ""
os.environ["SMTP_HOST"] = ""
# The repo .env ships the placeholder JWT_SECRET, which Settings now refuses
# outside DEBUG/E2E — pin the same value CI uses so the suite still boots.
os.environ.setdefault("JWT_SECRET", "test-secret")

from datetime import UTC

import bcrypt
import pytest
import pytest_asyncio
from app.config import settings

# app.main:register_core_extensions() subscribes the notification handlers to
# the in-process event bus at import time (this wiring used to live in the app
# lifespan, which ASGITransport never runs, so historically the suite ran with
# these handlers unsubscribed). The handlers open their own
# ``app.database.async_session()`` — the dev database, not hrpulsar_test — so
# leaving them subscribed would let every event published by the suite reach
# the dev DB. Strip exactly those subscriptions; dedicated suites
# (test_recruitment_notifications) re-register handlers against a patched
# session factory themselves. A ValueError here means the import-time
# registration in app.main changed — update this block alongside it.
from app.core import ai_usage_hooks
from app.core import events as _events
from app.core.celery_app import celery as _celery
from app.core.event_notifications import (
    on_employee_event as _on_employee_event,
)
from app.core.security import create_access_token, hash_password
from app.database import Base, get_db
from app.main import app
from app.modules.recruitment.notifications import (
    HANDLERS as _RECRUITMENT_HANDLERS,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_events._handlers.get("employee.event_created", []).remove(_on_employee_event)
for _event, _handler in _RECRUITMENT_HANDLERS.items():
    _events._handlers.get(_event, []).remove(_handler)

# HRP-779: tasks the suite enqueues (enqueue_task or a bare .delay()) used to
# land in the dev Redis from .env, where the next worker started for a manual
# smoke sent their emails, Slack posts and LLM calls for real. An in-memory
# broker keeps them in this process; nothing ever runs them. Not eager mode:
# that would run every task inside the tests, against the dev database.
# test_no_real_celery_broker_in_tests guards this block.
_celery.conf.broker_url = "memory://"
_celery.conf.result_backend = "cache+memory://"

# The production bcrypt cost (12 rounds, ~0.3 s a hash) was about half the
# suite's runtime: the ``user`` fixture alone hashes a password per test.
# The cost is stored in the hash, so verify_password gets cheap too.
_real_gensalt = bcrypt.gensalt
bcrypt.gensalt = lambda rounds=4, prefix=b"2b": _real_gensalt(rounds, prefix)

# Use a separate test database to avoid clobbering alembic_version in dev DB.
# ``make_url`` keeps query parameters (``?sslmode=require``) that string
# surgery on the last path segment would drop.
TEST_DB_URL = (
    make_url(settings.database_url)
    .set(database="hrpulsar_test")
    .render_as_string(hide_password=False)
)

_tables_created = False


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest_asyncio.fixture
async def db():
    """Provide a fresh DB session for each test."""
    global _tables_created
    _engine = create_async_engine(TEST_DB_URL, echo=False)
    if not _tables_created:
        # Safety: refuse to DROP SCHEMA on the dev database
        from sqlalchemy import text

        async with _engine.begin() as conn:
            row = await conn.execute(text("SELECT current_database()"))
            db_name = row.scalar()
            if db_name != "hrpulsar_test":
                raise RuntimeError(
                    f"Tests must run against hrpulsar_test, got '{db_name}'. "
                    f"Check DATABASE_URL / TEST_DB_URL."
                )
            # DROP SCHEMA needs an exclusive lock; a connection lingering in a
            # pool from a prior test intermittently deadlocked here in the ee
            # suite (asyncpg DeadlockDetectedError). Fail fast instead of
            # blocking, and evict other backends on this test DB so the drop
            # can take its lock cleanly.
            await conn.execute(text("SET lock_timeout = '15s'"))
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND pid <> pg_backend_pid()"
                )
            )
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            await conn.run_sync(Base.metadata.create_all)
            # HRP-305: mirror prod DELETE guards on tenants/users so tests
            # exercise the same row-level barrier as production.
            await conn.execute(text("""
                    CREATE OR REPLACE FUNCTION prevent_non_demo_tenant_delete()
                    RETURNS TRIGGER AS $$
                    BEGIN
                        IF OLD.is_demo IS NOT TRUE THEN
                            RAISE EXCEPTION
                                'refusing to DELETE non-demo tenant %', OLD.id
                                USING ERRCODE = 'P0001';
                        END IF;
                        RETURN OLD;
                    END;
                    $$ LANGUAGE plpgsql;
                    """))
            await conn.execute(text("""
                    CREATE OR REPLACE FUNCTION prevent_non_demo_user_delete()
                    RETURNS TRIGGER AS $$
                    DECLARE
                        tenant_is_demo BOOLEAN;
                    BEGIN
                        IF OLD.tenant_id IS NULL THEN
                            RAISE EXCEPTION
                                'refusing to DELETE user % with NULL tenant_id',
                                OLD.id
                                USING ERRCODE = 'P0001';
                        END IF;
                        SELECT is_demo INTO tenant_is_demo
                          FROM tenants WHERE id = OLD.tenant_id;
                        IF NOT FOUND THEN
                            RETURN OLD;
                        END IF;
                        IF tenant_is_demo IS NOT TRUE THEN
                            RAISE EXCEPTION
                                'refusing to DELETE user % from non-demo tenant %',
                                OLD.id, OLD.tenant_id
                                USING ERRCODE = 'P0001';
                        END IF;
                        RETURN OLD;
                    END;
                    $$ LANGUAGE plpgsql;
                    """))
            await conn.execute(
                text(
                    "CREATE TRIGGER prevent_non_demo_tenant_delete_trg "
                    "BEFORE DELETE ON tenants FOR EACH ROW "
                    "EXECUTE FUNCTION prevent_non_demo_tenant_delete();"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE tenants ENABLE ALWAYS TRIGGER "
                    "prevent_non_demo_tenant_delete_trg;"
                )
            )
            await conn.execute(
                text(
                    "CREATE TRIGGER prevent_non_demo_user_delete_trg "
                    "BEFORE DELETE ON users FOR EACH ROW "
                    "EXECUTE FUNCTION prevent_non_demo_user_delete();"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE users ENABLE ALWAYS TRIGGER "
                    "prevent_non_demo_user_delete_trg;"
                )
            )
        _tables_created = True

    _factory = async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False)
    session = _factory()
    yield session
    await session.close()
    await _engine.dispose()


@pytest_asyncio.fixture
async def session_factory(db: AsyncSession):
    """A real ``async_sessionmaker`` against the test DB.

    Worker code paths (``execute_session`` and friends) open their own
    ``async with session_factory() as session`` context instead of taking a
    session, so they need a factory rather than the ``db`` session itself.
    Requesting ``db`` first guarantees the schema is set up.
    """
    engine = create_async_engine(TEST_DB_URL, echo=False)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def _pin_database_url_to_test_db(monkeypatch):
    """Engines built from settings inside tests (Celery-style sync engines,
    the HRP-964 call-log writer) must hit hrpulsar_test, never the dev DB."""
    monkeypatch.setattr(settings, "database_url", TEST_DB_URL)


@pytest_asyncio.fixture(autouse=True)
async def _dispose_app_engine():
    """Close the app engine's pooled connections in the loop that opened them.

    Every authenticated request touches demo activity through the global
    ``app.database.engine`` (not the overridden ``get_db``). Each test runs
    in its own event loop, so a pooled connection reused by the next test
    fails and is left ``idle in transaction``; a long run exhausted
    max_connections in CI.
    """
    yield
    from app.database import engine

    await engine.dispose()


@pytest.fixture(autouse=True)
def _disable_auth_rate_limit():
    """Neutralise the per-IP auth throttle for the bulk of the suite.

    Many tests hammer /auth/login and /auth/magic-login over the shared
    ``testclient`` peer and would trip the 10/5/3-per-minute limits added in
    the P0-5 fix. The dedicated coverage lives in ``test_auth_rate_limit.py``,
    which re-enables the limiter explicitly.
    """
    from app.modules.auth.router import auth_limiter

    previous = auth_limiter.enabled
    auth_limiter.enabled = False
    auth_limiter.reset()
    yield
    auth_limiter.enabled = previous


@pytest.fixture(autouse=True)
def _no_fit_run(monkeypatch):
    """HRP-1278: a manager's coverage read that matches anyone enqueues a
    model run over the (step, competence) pairs; the suite has no worker
    and pays for no model. ``test_coverage_subject_fit.py`` drives the
    trigger and the run itself."""
    from unittest.mock import AsyncMock

    from app.modules.work import fit_service

    monkeypatch.setattr(fit_service, "schedule", AsyncMock(return_value=False))


@pytest.fixture(autouse=True)
def _clear_ai_call_context():
    """Celery-style code binds the AI call context without unbinding
    (prerun/postrun pairs, task bodies); a test that stops half-way must
    not leak that context into the next test."""
    yield
    ai_usage_hooks._context.set(None)


@pytest.fixture(autouse=True, scope="session")
def _disable_shared_ip_rate_limits():
    """Same story for the two throttles keyed by the shared ``testclient``
    peer / API key. Since M15 these count in real Redis, which outlives a
    run — a suite re-run inside the same minute would inherit the previous
    run's counters. The dedicated coverage lives in
    ``test_public_assessment_limits.py``, which re-enables and resets the
    recruitment limiter explicitly.
    """
    from app.modules.public_api.router import limiter as public_api_limiter
    from app.modules.recruitment.routers.common import recruitment_public_limiter

    for limiter in (public_api_limiter, recruitment_public_limiter):
        limiter.enabled = False
    yield


@pytest_asyncio.fixture
async def client(db: AsyncSession):
    """Provide an async HTTP client with test DB session injected."""

    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


# ---------- Data factories ----------


@pytest_asyncio.fixture
async def tenant(db: AsyncSession):
    from app.modules.company.models import Tenant

    t = Tenant(
        name=f"Test Corp {uuid.uuid4().hex[:6]}", slug=f"test-{uuid.uuid4().hex[:8]}"
    )
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return t


@pytest_asyncio.fixture
async def admin_role(db: AsyncSession):
    from app.modules.auth.models import Role
    from sqlalchemy import select

    result = await db.execute(
        select(Role).where(Role.code == "admin", Role.is_system == True)  # noqa: E712
    )
    # ``.first()`` not ``scalar_one_or_none()``: the shared test DB accumulates
    # system roles created by other tests' tenant seeding, so an exact-one
    # query intermittently raised MultipleResultsFound (order-dependent flake,
    # review P0-2). Any matching system role serves the fixture's purpose.
    role = result.scalars().first()
    if not role:
        role = Role(name="Admin", code="admin", is_system=True)
        db.add(role)
        await db.commit()
        await db.refresh(role)
    return role


@pytest_asyncio.fixture
async def user(db: AsyncSession, tenant, admin_role):
    from datetime import datetime

    from app.modules.auth.models import User, user_roles

    u = User(
        email=f"test-{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password("testpass123"),
        first_name="Test",
        last_name="User",
        tenant_id=tenant.id,
        email_verified_at=datetime.now(UTC),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    await db.execute(user_roles.insert().values(user_id=u.id, role_id=admin_role.id))
    await db.commit()
    # Re-fetch with eager-loaded roles so callers iterating `user.roles` get the
    # same shape as production `get_current_user` (selectinload on User.roles).
    db.expunge(u)
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == u.id)
    )
    return result.scalar_one()


def bare_request(headers: dict[str, str] | None = None):
    """Minimal ASGI ``Request`` for dependencies called outside a route.

    ``get_current_user`` takes the Request to read X-Tab-Hidden (see the
    note on its signature); tests that call the dependency directly
    rather than through the app need something to hand it.
    """
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [
                (name.lower().encode(), value.encode())
                for name, value in (headers or {}).items()
            ],
        }
    )


@pytest_asyncio.fixture
def access_token(user, tenant) -> str:
    return create_access_token(str(user.id), str(tenant.id))


@pytest_asyncio.fixture
async def auth_client(client: AsyncClient, access_token: str):
    client.headers["Authorization"] = f"Bearer {access_token}"
    return client


@pytest_asyncio.fixture
async def position(db: AsyncSession, tenant):
    from app.modules.position.models import Position

    pos = Position(
        tenant_id=tenant.id,
        title="Software Engineer",
        source="manual",
    )
    db.add(pos)
    await db.commit()
    await db.refresh(pos)
    return pos


@pytest_asyncio.fixture
async def employee(db: AsyncSession, user, tenant, position):
    from datetime import date

    from app.modules.employee.models import Employee

    emp = Employee(
        user_id=user.id,
        tenant_id=tenant.id,
        position_id=position.id,
        position_title=position.title,
        hire_date=date(2024, 1, 15),
    )
    db.add(emp)
    await db.commit()
    await db.refresh(emp)
    return emp


@pytest_asyncio.fixture
async def skill_levels(db: AsyncSession):
    """Origin SkillLevels (tenant_id IS NULL): Basic / Intermediate /
    Advanced. Mirrors migration ``aca1005a8e45``; the unit test DB
    starts empty so tests that exercise the demo seed need this fixture
    to satisfy the HRP-299 origin-binding path. Uses ``.first()`` because
    other tests in the suite (test_material_overrides, test_pdp_service,
    test_competence_generation_session, etc.) insert their own
    SkillLevel(tenant_id=None) rows without rolling them back — the
    shared test DB can carry duplicates of the same title and the demo
    seed binds to any one of them."""
    from app.modules.competence.models import SkillLevel
    from sqlalchemy import select

    rows = [("Basic", 0), ("Intermediate", 1), ("Advanced", 2)]
    levels = {}
    for title, sort_index in rows:
        result = await db.execute(
            select(SkillLevel).where(
                SkillLevel.tenant_id.is_(None),
                SkillLevel.title == title,
            )
        )
        lvl = result.scalars().first()
        if not lvl:
            lvl = SkillLevel(
                tenant_id=None, title=title, sort_index=sort_index, is_active=True
            )
            db.add(lvl)
        levels[title] = lvl
    await db.commit()
    return levels


@pytest_asyncio.fixture
async def origin_grades(db: AsyncSession):
    """Origin DictionaryItems for the grade ladder (HRP-302). Mirrors
    migration ``aca1005a8e45``. ``.first()`` for the same reason as
    ``skill_levels`` above."""
    from app.modules.dictionary.models import DictionaryItem
    from sqlalchemy import select

    rows = [
        ("Junior", 0),
        ("Middle", 1),
        ("Senior", 2),
        ("Lead", 3),
        ("Principal", 4),
    ]
    grades = {}
    for title, sort_index in rows:
        result = await db.execute(
            select(DictionaryItem).where(
                DictionaryItem.tenant_id.is_(None),
                DictionaryItem.type == "grade",
                DictionaryItem.title == title,
            )
        )
        item = result.scalars().first()
        if not item:
            item = DictionaryItem(
                tenant_id=None,
                type="grade",
                title=title,
                sort_index=sort_index,
                is_active=True,
            )
            db.add(item)
        grades[title] = item
    await db.commit()
    return grades


@pytest_asyncio.fixture
async def assessment_statuses(db: AsyncSession):
    from app.modules.assessment.models import AssessmentStatus
    from sqlalchemy import select

    statuses_data = [
        ("draft", "Draft", 0),
        ("sent", "Sent", 1),
        ("in_progress", "In progress", 2),
        ("on_review", "On review", 3),
        ("done", "Done", 6),
        ("cancelled", "Cancelled", 99),
    ]
    statuses = {}
    for code, title, seq in statuses_data:
        result = await db.execute(
            select(AssessmentStatus).where(AssessmentStatus.code == code)
        )
        s = result.scalar_one_or_none()
        if not s:
            s = AssessmentStatus(code=code, title=title, sequence=seq)
            db.add(s)
        statuses[code] = s
    await db.commit()
    return statuses


@pytest_asyncio.fixture
async def assessment_types(db: AsyncSession):
    from app.modules.assessment.models import AssessmentType
    from sqlalchemy import select

    types_data = [("self", "Self assessment"), ("180", "180°"), ("360", "360°")]
    types = {}
    for code, title in types_data:
        result = await db.execute(
            select(AssessmentType).where(AssessmentType.code == code)
        )
        t = result.scalar_one_or_none()
        if not t:
            t = AssessmentType(code=code, title=title)
            db.add(t)
        types[code] = t
    await db.commit()
    return types


async def ensure_default_answer_scale(db: AsyncSession):
    """Origin default answer scale + options + level bands, for tests.

    A stand-in for the production default, not a copy of it: the migration
    (``c3fc300775f8``) ships five options N/A..Outstanding on weights 0..4
    with no neutral one, and bands 0-50 / 51-75 / 76-100
    (``d1e2f3a4b5c6``); this has the same weights 0..4 behind a neutral
    "Not observed", and bands 0-39 / 40-69 / 70-100. The demo seed needs it
    to materialise ``AssessmentAnswer`` rows (without options the seed
    silently skips per-indicator answers).

    An origin default another suite committed is reused (the partial unique
    index forbids a second one) — but not bare: ``TestListScales`` used to
    commit one with no options when the database had none, and handing that
    back left every seeded assessment without answers whenever the two files
    shared a process (HRP-1171 gate). A bare default gets the options and
    level bands here; one that has options is returned as is.
    """
    from app.modules.assessment.models import (
        AnswerOption,
        AnswerScale,
        AnswerScaleLevel,
    )
    from sqlalchemy import select

    scale = (
        await db.execute(
            select(AnswerScale).where(
                AnswerScale.is_default.is_(True),
                AnswerScale.tenant_id.is_(None),
                AnswerScale.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if scale is None:
        scale = AnswerScale(
            title="Default 5-point",
            tenant_id=None,
            is_default=True,
        )
        db.add(scale)
        await db.flush()
    elif await db.scalar(
        select(AnswerOption.id).where(AnswerOption.scale_id == scale.id).limit(1)
    ):
        return scale
    has_levels = await db.scalar(
        select(AnswerScaleLevel.id)
        .where(AnswerScaleLevel.scale_id == scale.id)
        .limit(1)
    )

    options = [
        ("not_observed", "Not observed", None, 0, True),
        ("never", "Never", 0, 1, False),
        ("rarely", "Rarely", 1, 2, False),
        ("sometimes", "Sometimes", 2, 3, False),
        ("often", "Often", 3, 4, False),
        ("always", "Always", 4, 5, False),
    ]
    for code, title, weight, sort_index, is_neutral in options:
        db.add(
            AnswerOption(
                scale_id=scale.id,
                title=title,
                code=code,
                weight=weight,
                sort_index=sort_index,
                is_neutral=is_neutral,
            )
        )

    levels = [
        ("basic", 0, 39, 0),
        ("intermediate", 40, 69, 1),
        ("advanced", 70, 100, 2),
    ]
    if not has_levels:
        for code, p_from, p_to, sort_index in levels:
            db.add(
                AnswerScaleLevel(
                    scale_id=scale.id,
                    percent_from=p_from,
                    percent_to=p_to,
                    system_code=code,
                    sort_index=sort_index,
                )
            )
    await db.commit()
    await db.refresh(scale)
    return scale


@pytest_asyncio.fixture
async def default_answer_scale(db: AsyncSession):
    """Origin default 5-point answer scale + options + level bands — see
    :func:`ensure_default_answer_scale`."""
    return await ensure_default_answer_scale(db)


@pytest_asyncio.fixture
async def notification_templates(db: AsyncSession):
    """Origin notification_templates rows (HRP-281).

    Mirrors the subset of migration ``c3fc300775f8`` codes the demo
    seed references — enough to keep ``_seed_misc`` from silently
    skipping every Notification insert in the unit suite.
    """
    from app.modules.notification.models import NotificationTemplate
    from sqlalchemy import select

    rows = [
        ("assessment.sent", "Assessment assigned"),
        ("assessment.done", "Assessment completed"),
        ("pdp.sent", "Development plan assigned"),
        ("pdp.approved", "Development plan approved"),
        ("pdp.returned", "Development plan returned"),
        ("exam.assigned", "Exam assigned"),
        ("exam.done", "Exam results"),
    ]
    templates = {}
    for code, subject in rows:
        existing = (
            await db.execute(
                select(NotificationTemplate).where(
                    NotificationTemplate.code == code,
                    # Templates are per-locale rows (i18n F4); without the
                    # filter a de row added by any test breaks this probe
                    # with MultipleResultsFound for the rest of the session.
                    NotificationTemplate.locale == "en",
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            existing = NotificationTemplate(
                code=code,
                subject_template=subject,
                body_template="Body",
                notification_type="email",
            )
            db.add(existing)
        templates[code] = existing
    await db.commit()
    return templates


@pytest.fixture
def fake_openai_factory():
    """Factory for a fake AsyncOpenAI client recording chat.completions
    kwargs into the dict you pass in.

    HRP-599 review: four inline copies of this fake had drifted across the
    llm_client dispatch tests; any change to the fields the client reads
    must land in one place.
    """
    from types import SimpleNamespace

    def _make(captured: dict, content: str = "ok"):
        class _Completions:
            async def create(self, **kwargs):
                captured.clear()
                captured.update(kwargs)
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            finish_reason="stop",
                            message=SimpleNamespace(content=content),
                        )
                    ]
                )

        return SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))

    return _make
