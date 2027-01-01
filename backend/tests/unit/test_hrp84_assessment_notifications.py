"""HRP-84: lifecycle email notifications for assessments.

Covers the MVP matrix:
  1. Draft → Sent fires the per-role `Evaluate ...` email for every
     participant with an email (self / manager / peer / subordinate).
  2. Late add to a Sent assessment fires a single targeted Evaluate email.
  3. On Review → Done fires `completed` emails (self + manager).
  4. Sent → Cancelled fires `cancelled` emails (self + manager).
  5. Draft → Cancelled stays silent — there was no announcement, so no
     cancellation needs to land in anyone's inbox.

Tests capture the dispatch by monkeypatching ``_dispatch_lifecycle_emails``
so they don't actually try to send mail.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, date, datetime

import pytest
from app.core.security import hash_password
from app.modules.assessment import service
from app.modules.assessment.schemas import (
    AssessmentCreate,
    ParticipantAdd,
)

from tests.unit._send_prereqs import advance_to_done, seed_send_prereqs


async def _make_user_employee(db, tenant, suffix: str):
    from app.modules.auth.models import User as AuthUser
    from app.modules.employee.models import Employee
    from app.modules.position.models import Position

    pos = Position(tenant_id=tenant.id, title=f"Pos-{suffix}", source="manual")
    db.add(pos)
    await db.commit()
    await db.refresh(pos)
    u = AuthUser(
        email=f"hrp84-{suffix}-{uuid.uuid4().hex[:6]}@test.com",
        password_hash=hash_password("p"),
        first_name=f"F{suffix}",
        last_name=f"L{suffix}",
        tenant_id=tenant.id,
        email_verified_at=datetime.now(UTC),
    )
    db.add(u)
    await db.commit()
    await db.refresh(u)
    emp = Employee(
        user_id=u.id,
        tenant_id=tenant.id,
        position_id=pos.id,
        position_title=pos.title,
        hire_date=date(2024, 1, 15),
    )
    db.add(emp)
    await db.commit()
    await db.refresh(emp)
    return u, emp


def _community(func):
    """The service function without the enterprise billing wrapper, whose own
    commit would save the bell rows (HRP-1422)."""
    return inspect.unwrap(func)


def _patch_dispatch(monkeypatch):
    """Replace _dispatch_lifecycle_emails with a recorder. Returns the
    captured ``calls`` list — each entry is ``{assessment_id, event,
    only_participant_id}``."""
    calls: list[dict] = []

    async def fake_dispatch(
        db, assessment, event, *, only_participant_id=None
    ):
        calls.append(
            {
                "assessment_id": assessment.id,
                "event": event,
                "only_participant_id": only_participant_id,
            }
        )

    monkeypatch.setattr(service, "_dispatch_lifecycle_emails", fake_dispatch)
    return calls


@pytest.mark.asyncio
async def test_draft_to_sent_dispatches_evaluate(
    db, tenant, user, employee, assessment_statuses, assessment_types, monkeypatch
):
    calls = _patch_dispatch(monkeypatch)
    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="N1", employee_id=employee.id, type_code="self"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.change_status(db, tenant.id, created["id"], "sent")

    events = [c for c in calls if c["assessment_id"] == created["id"]]
    assert any(c["event"] == "evaluate" for c in events)


@pytest.mark.asyncio
async def test_late_add_dispatches_targeted_evaluate(
    db, tenant, user, employee, assessment_statuses, assessment_types, monkeypatch
):
    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="N2", employee_id=employee.id, type_code="360"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.change_status(db, tenant.id, created["id"], "sent")

    _patched_after_send = _patch_dispatch(monkeypatch)
    _, peer = await _make_user_employee(db, tenant, "late")
    added = await service.add_participant(
        db,
        tenant.id,
        uuid.UUID(str(created["id"])),
        ParticipantAdd(employee_id=peer.id, role="peer"),
    )
    targeted = [
        c
        for c in _patched_after_send
        if c["event"] == "evaluate" and c["only_participant_id"] == added["id"]
    ]
    assert targeted, "Late add must trigger a participant-scoped evaluate email"


@pytest.mark.asyncio
async def test_done_dispatches_completed(
    db, tenant, user, employee, assessment_statuses, assessment_types, monkeypatch
):
    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="N3", employee_id=employee.id, type_code="self"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.change_status(db, tenant.id, created["id"], "sent")
    # HRP-192 removed manual Sent → In progress — advance_to_done bridges
    # through on_review on its own, so the in_progress stopover is no
    # longer needed (and would now fail with a 400).
    calls = _patch_dispatch(monkeypatch)
    await advance_to_done(db, tenant.id, created["id"])
    assert any(c["event"] == "completed" for c in calls)


@pytest.mark.asyncio
async def test_sent_to_cancelled_dispatches_cancelled(
    db, tenant, user, employee, assessment_statuses, assessment_types, monkeypatch
):
    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="N4", employee_id=employee.id, type_code="self"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.change_status(db, tenant.id, created["id"], "sent")
    calls = _patch_dispatch(monkeypatch)
    await service.change_status(db, tenant.id, created["id"], "cancelled")
    assert any(c["event"] == "cancelled" for c in calls)


@pytest.mark.asyncio
async def test_draft_to_cancelled_is_silent(
    db, tenant, user, employee, assessment_statuses, assessment_types, monkeypatch
):
    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="N5", employee_id=employee.id, type_code="self"),
    )
    # No transition to sent before cancelling — nobody was told the
    # assessment was live, so no cancellation email goes out.
    calls = _patch_dispatch(monkeypatch)
    await service.change_status(db, tenant.id, created["id"], "cancelled")
    assert not any(
        c["assessment_id"] == created["id"] and c["event"] == "cancelled"
        for c in calls
    )


@pytest.mark.asyncio
async def test_in_app_notification_row_written_on_send(
    db,
    session_factory,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
):
    """HRP-84 REDO: bell sees the same event the email did."""
    from app.modules.notification.models import (
        Notification,
        NotificationTemplate,
    )
    from sqlalchemy import select

    # The seed migration (hrp84inappnotif) ships these templates in prod;
    # the unit suite skips migrations so we insert the template inline.
    tmpl = NotificationTemplate(
        code="assessment.self_evaluate",
        subject_template="Evaluate yourself",
        body_template="Please complete your assessment.",
        notification_type="assessment",
    )
    db.add(tmpl)
    await db.commit()
    await db.refresh(tmpl)

    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="Bell-Send", employee_id=employee.id, type_code="self"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])

    before = (
        await db.execute(
            select(Notification.id).where(Notification.recipient_id == user.id)
        )
    ).all()

    await _community(service.change_status)(db, tenant.id, created["id"], "sent")

    async with session_factory() as other:
        after = (
            await other.execute(
                select(Notification.template_id, Notification.context)
                .where(Notification.recipient_id == user.id)
                .order_by(Notification.created_at.desc())
                .limit(1)
            )
        ).all()
    assert len(after) > len(before)
    template_id, context = after[0]
    assert template_id == tmpl.id
    assert context["event"] == "evaluate"
    assert context["role"] == "self"


# ---------- HRP-84 REDO ----------


@pytest.mark.asyncio
async def test_evaluate_email_links_to_assessment_detail_page(
    db, tenant, user, employee, assessment_statuses, assessment_types
):
    """HRP-84 REDO: the Evaluate-yourself email CTA points at
    /assessments/{id} so the participant lands on the assessment they
    were just invited to instead of the generic list."""
    from unittest.mock import patch

    from app.core.email import enqueue_email

    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="Deeplink", employee_id=employee.id, type_code="self"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])

    captured: list[tuple[str, str, str]] = []

    def fake_enqueue(to, subject, body, **kwargs):
        captured.append((to, subject, body))

    with patch.object(service, "enqueue_email", fake_enqueue, create=True):
        # service._send_role_email imports enqueue_email lazily inside the
        # function — patch the source module so the lazy import resolves
        # to our spy.
        import app.core.email as email_mod

        with patch.object(email_mod, "enqueue_email", fake_enqueue):
            await service.change_status(db, tenant.id, created["id"], "sent")

    assert captured, "Expected at least one email"
    # Find the self-evaluate email (sent to the user who owns the assessment).
    self_emails = [(_, s, b) for _, s, b in captured if s.startswith("Evaluate yourself")]
    assert self_emails, f"No self-evaluate email captured: subjects={[s for _,s,_ in captured]}"
    _, _, body = self_emails[0]
    assert f"/assessments/{created['id']}" in body, (
        f"Email body must deep-link to the assessment detail page; got\n{body}"
    )
    _ = enqueue_email  # silence "unused import"


@pytest.mark.asyncio
async def test_evaluate_emails_render_in_each_recipient_locale(
    db, tenant, user, employee, assessment_statuses, assessment_types, monkeypatch
):
    """i18n F4 (HRP-478): a lifecycle batch renders per recipient, not per
    sender — the assessee's own ``User.language`` wins over the tenant
    default, while a participant without a preference inherits it."""
    from unittest.mock import patch

    from app.config import settings

    monkeypatch.setattr(settings, "available_locales", "de,en")
    monkeypatch.setattr(settings, "default_locale", "en")

    peer_user, peer_emp = await _make_user_employee(db, tenant, "locale")
    tenant.default_locale = "de"
    user.language = "en"
    await db.commit()

    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="Locale", employee_id=employee.id, type_code="360"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.add_participant(
        db,
        tenant.id,
        created["id"],
        ParticipantAdd(employee_id=peer_emp.id, role="peer"),
    )

    captured: dict[str, str] = {}

    def fake_enqueue(to, subject, body, **kwargs):
        captured[to] = body

    import app.core.email as email_mod

    with patch.object(email_mod, "enqueue_email", fake_enqueue):
        await service.change_status(db, tenant.id, created["id"], "sent")

    assert '<html lang="en">' in captured[user.email], (
        "User.language must beat the tenant default for the assessee's "
        "own email"
    )
    assert '<html lang="de">' in captured[peer_user.email], (
        "A participant without a language preference falls back to the "
        "tenant default"
    )


@pytest.mark.asyncio
async def test_cancelled_dispatches_to_peer_when_pending(
    db, tenant, user, employee, assessment_statuses, assessment_types
):
    """HRP-84 REDO: cancellation now notifies pending peer / subordinate
    participants too — they're mid-flight reviewers whose work just got
    pulled. Already-completed reviewers stay silent."""
    from unittest.mock import patch

    from app.core.email import enqueue_email
    from app.modules.assessment.models import AssessmentParticipant
    from sqlalchemy import select

    peer_user, peer_emp = await _make_user_employee(db, tenant, "peer-cancel")
    completed_user, completed_emp = await _make_user_employee(db, tenant, "peer-done")

    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="Cancel-Peer", employee_id=employee.id, type_code="360"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.add_participant(
        db,
        tenant.id,
        created["id"],
        ParticipantAdd(employee_id=peer_emp.id, role="peer"),
    )
    await service.add_participant(
        db,
        tenant.id,
        created["id"],
        ParticipantAdd(employee_id=completed_emp.id, role="subordinate"),
    )
    await service.change_status(db, tenant.id, created["id"], "sent")

    # Flag the subordinate as already-completed; they should NOT receive
    # the cancellation email (their work is done).
    parts = (
        await db.execute(
            select(AssessmentParticipant).where(
                AssessmentParticipant.assessment_id == created["id"]
            )
        )
    ).scalars().all()
    for p in parts:
        if p.user_id == completed_user.id:
            p.is_completed = True
    await db.commit()

    captured: list[tuple[str, str]] = []

    def fake_enqueue(to, subject, body, **kwargs):
        captured.append((to, subject))

    import app.core.email as email_mod

    with patch.object(email_mod, "enqueue_email", fake_enqueue):
        await service.change_status(db, tenant.id, created["id"], "cancelled")

    targeted_subjects = {subject for _, subject in captured}
    peer_emails = [c for c in captured if c[0] == peer_user.email]
    completed_emails = [c for c in captured if c[0] == completed_user.email]
    assert peer_emails, (
        "Pending peer participant must receive the cancellation email "
        f"(captured: {targeted_subjects})"
    )
    assert not completed_emails, (
        "Already-completed reviewer must stay silent on cancellation "
        f"(captured for completed user: {completed_emails})"
    )

    _ = enqueue_email  # silence "unused import"


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
async def test_cancelled_writes_a_bell_row_for_every_pending_reviewer(
    db,
    session_factory,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    monkeypatch,
    bulk,
):
    """HRP-1422: a peer and a subordinate see the cancellation in the bell, as
    the assessee and the manager do. Whoever finished is left alone, and an
    external reviewer without an account gets the letter only."""
    import app.core.email as email_mod
    from app.config import settings
    from app.modules.assessment.models import (
        Assessment,
        AssessmentGroup,
        AssessmentParticipant,
    )
    from app.modules.notification.models import Notification, NotificationTemplate
    from sqlalchemy import select, update

    # A Russian reader of an install that seeds no ``ru`` row gets the en one.
    monkeypatch.setattr(settings, "available_locales", "de,en,ru")
    monkeypatch.setattr(settings, "default_locale", "en")
    # Seeded by migrations in a real install; the suite does not run them.
    templates = {}
    for code, locale in (
        ("assessment.self_cancelled", "en"),
        ("assessment.manager_cancelled", "en"),
        ("assessment.peer_cancelled", "en"),
        ("assessment.peer_cancelled", "de"),
    ):
        row = (
            await db.execute(
                select(NotificationTemplate).where(
                    NotificationTemplate.code == code,
                    NotificationTemplate.locale == locale,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = NotificationTemplate(
                code=code,
                locale=locale,
                subject_template="Cancelled",
                body_template="Cancelled.",
                notification_type="assessment",
            )
            db.add(row)
            await db.flush()
        templates[code, locale] = row.id
    await db.commit()

    people = {}
    for name, language in (
        ("manager", "en"),
        ("peer", "de"),
        ("subordinate", "ru"),
        ("finished", "en"),
    ):
        account, card = await _make_user_employee(db, tenant, name)
        account.language = language
        people[name] = (account, card)
    user.language = "en"
    await db.commit()

    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title="Q3 review", employee_id=employee.id, type_code="360"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    for name, role in (
        ("manager", "manager"),
        ("peer", "peer"),
        ("subordinate", "subordinate"),
        ("finished", "peer"),
    ):
        await service.add_participant(
            db,
            tenant.id,
            created["id"],
            ParticipantAdd(employee_id=people[name][1].id, role=role),
        )
    letters: list[str] = []
    monkeypatch.setattr(
        email_mod, "enqueue_email", lambda to, *args, **kwargs: letters.append(to)
    )
    outside = f"outside-{uuid.uuid4().hex[:6]}@test.com"
    await service.create_external_reviewer(
        db, tenant.id, created["id"], name="Out", email=outside
    )
    await service.change_status(db, tenant.id, created["id"], "sent")
    await db.execute(
        update(AssessmentParticipant)
        .where(
            AssessmentParticipant.assessment_id == created["id"],
            AssessmentParticipant.user_id == people["finished"][0].id,
        )
        .values(is_completed=True)
    )
    await db.commit()

    letters.clear()
    if bulk:
        group = AssessmentGroup(
            title="Q3 review", initiator_id=user.id, tenant_id=tenant.id
        )
        db.add(group)
        await db.flush()
        await db.execute(
            update(Assessment)
            .where(Assessment.id == created["id"])
            .values(group_id=group.id)
        )
        await db.commit()
        result = await _community(service.bulk_change_status)(
            db, tenant.id, group.id, "cancelled"
        )
        assert result["changed"] == 1
    else:
        await _community(service.change_status)(
            db, tenant.id, created["id"], "cancelled"
        )

    # Another session: a row that was only flushed is not in the bell.
    async with session_factory() as other:
        rows = (
            await other.scalars(
                select(Notification).where(
                    Notification.tenant_id == tenant.id,
                    Notification.template_id.in_(templates.values()),
                )
            )
        ).all()
    got = sorted(
        (str(n.recipient_id), str(n.template_id), n.context["role"], n.context["title"])
        for n in rows
    )
    assert got == sorted(
        (str(recipient), str(templates[code, locale]), role, "Q3 review")
        for recipient, code, locale, role in (
            (user.id, "assessment.self_cancelled", "en", "self"),
            (people["manager"][0].id, "assessment.manager_cancelled", "en", "manager"),
            (people["peer"][0].id, "assessment.peer_cancelled", "de", "peer"),
            (
                people["subordinate"][0].id,
                "assessment.peer_cancelled",
                "en",
                "subordinate",
            ),
        )
    )
    assert sorted(letters) == sorted(
        [
            user.email,
            people["manager"][0].email,
            people["peer"][0].email,
            people["subordinate"][0].email,
            outside,
        ]
    )


async def _ensure_templates(db, *codes: str) -> None:
    from app.modules.notification.models import NotificationTemplate
    from sqlalchemy import select

    for code in codes:
        known = await db.scalar(
            select(NotificationTemplate.id).where(
                NotificationTemplate.code == code,
                NotificationTemplate.locale == "en",
            )
        )
        if known is None:
            db.add(
                NotificationTemplate(code=code, subject_template="S", body_template="B")
            )
    await db.commit()


async def _saved_bell(session_factory, tenant_id) -> list[tuple[uuid.UUID, str]]:
    """What another session sees: (recipient, event)."""
    from app.modules.notification.models import Notification
    from sqlalchemy import select

    async with session_factory() as other:
        rows = await other.scalars(
            select(Notification)
            .where(Notification.tenant_id == tenant_id)
            .order_by(Notification.created_at)
        )
        return [(n.recipient_id, n.context["event"]) for n in rows]


async def _live_assessment(db, tenant, user, employee, title: str) -> uuid.UUID:
    created = await service.create_assessment(
        db,
        tenant.id,
        user.id,
        AssessmentCreate(title=title, employee_id=employee.id, type_code="360"),
    )
    await seed_send_prereqs(db, tenant.id, created["id"])
    await service.change_status(db, tenant.id, created["id"], "sent")
    return created["id"]


@pytest.mark.asyncio
async def test_completed_and_late_add_bell_rows_are_saved(
    db,
    session_factory,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    monkeypatch,
):
    """HRP-1422: the two other callers keep their rows without billing too."""
    assessment_id = await _live_assessment(db, tenant, user, employee, "Saved")
    await _ensure_templates(
        db, "assessment.evaluate_employee", "assessment.self_completed"
    )
    peer, card = await _make_user_employee(db, tenant, "late-bell")

    await _community(service.add_participant)(
        db, tenant.id, assessment_id, ParticipantAdd(employee_id=card.id, role="peer")
    )
    assert (peer.id, "evaluate") in await _saved_bell(session_factory, tenant.id)

    monkeypatch.setattr(service, "change_status", _community(service.change_status))
    await advance_to_done(db, tenant.id, assessment_id)
    assert (user.id, "completed") in await _saved_bell(session_factory, tenant.id)


def _refused_by_the_database(original, db, session_factory):
    """One recipient's row points at a template that does not exist."""
    from types import SimpleNamespace

    calls = 0

    async def lookup(session, code, locale, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return SimpleNamespace(id=uuid.uuid4())
        return await original(session, code, locale, *args, **kwargs)

    return lookup


def _connection_lost(original, db, session_factory):
    """The server drops the connection while the first row is being written."""
    from sqlalchemy import text

    calls = 0

    async def lookup(session, code, locale, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            pid = await db.scalar(text("SELECT pg_backend_pid()"))
            async with session_factory() as other:
                await other.execute(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": pid}
                )
        return await original(session, code, locale, *args, **kwargs)

    return lookup


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["single", "bulk", "late_add"])
@pytest.mark.parametrize("failure", [_refused_by_the_database, _connection_lost])
async def test_a_failed_bell_row_does_not_fail_the_change(
    db,
    session_factory,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    monkeypatch,
    path,
    failure,
):
    """HRP-1422: the change is saved by then, so the caller answers as usual
    and the assessments after the failed one still get their rows."""
    from app.modules.assessment.models import Assessment, AssessmentGroup
    from app.modules.notification import service as notification_service
    from sqlalchemy import update

    await _ensure_templates(
        db, "assessment.self_cancelled", "assessment.evaluate_employee"
    )
    other_user, other_card = await _make_user_employee(db, tenant, "second")
    first = await _live_assessment(db, tenant, user, employee, "First")
    second = await _live_assessment(db, tenant, other_user, other_card, "Second")
    group = AssessmentGroup(title="G", initiator_id=user.id, tenant_id=tenant.id)
    db.add(group)
    await db.flush()
    await db.execute(
        update(Assessment)
        .where(Assessment.id.in_([first, second]))
        .values(group_id=group.id)
    )
    await db.commit()
    tenant_id, group_id, card_id = tenant.id, group.id, other_card.id
    before = await _saved_bell(session_factory, tenant_id)
    monkeypatch.setattr(
        notification_service,
        "get_template_for_locale",
        failure(notification_service.get_template_for_locale, db, session_factory),
    )

    if path == "single":
        result = await _community(service.change_status)(
            db, tenant_id, first, "cancelled"
        )
        assert result["status_code"] == "cancelled"
    elif path == "bulk":
        result = await _community(service.bulk_change_status)(
            db, tenant_id, group_id, "cancelled"
        )
        assert result["changed"] == 2
    else:
        result = await _community(service.add_participant)(
            db, tenant_id, first, ParticipantAdd(employee_id=card_id, role="peer")
        )
        assert result["role"] == "peer"

    new = (await _saved_bell(session_factory, tenant_id))[len(before) :]
    assert [event for _, event in new] == (["cancelled"] if path == "bulk" else [])


@pytest.fixture
def live(monkeypatch, session_factory) -> list[tuple[uuid.UUID, dict, bool]]:
    """(recipient, message, whether another session already sees the row) of
    every live event."""
    from app.core.websocket import manager
    from app.modules.notification.models import Notification

    seen: list[tuple[uuid.UUID, dict, bool]] = []

    async def to_user(tenant_id, user_id, payload, **_kwargs):
        async with session_factory() as other:
            row = await other.get(Notification, uuid.UUID(payload["payload"]["id"]))
        seen.append((uuid.UUID(user_id), payload, row is not None))

    monkeypatch.setattr(manager, "publish_to_user", to_user)
    return seen


@pytest.mark.asyncio
async def test_every_saved_bell_row_is_announced_after_the_commit(
    db,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    live,
):
    """HRP-1422: the unread count moves at once, not at the next poll."""
    await _ensure_templates(db, "assessment.self_evaluate", "assessment.self_cancelled")
    assessment_id = await _live_assessment(db, tenant, user, employee, "Live")
    await service.change_status(db, tenant.id, assessment_id, "cancelled")

    mine = [(message, saved) for who, message, saved in live if who == user.id]
    assert [(m["type"], m["payload"]["template_code"], s) for m, s in mine] == [
        ("notification.new", "assessment.self_evaluate", True),
        ("notification.new", "assessment.self_cancelled", True),
    ]
    assert mine[0][0]["payload"]["context"]["title"] == "Live"


@pytest.mark.asyncio
async def test_no_live_event_when_the_bell_rows_are_not_saved(
    db,
    session_factory,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    live,
    monkeypatch,
):
    from app.modules.assessment.models import Assessment

    await _ensure_templates(db, "assessment.self_cancelled")
    assessment_id = await _live_assessment(db, tenant, user, employee, "Lost")
    tenant_id = tenant.id
    before = await _saved_bell(session_factory, tenant_id)
    assessment = await db.get(Assessment, assessment_id)
    live.clear()

    async def refused():
        raise RuntimeError("commit refused")

    monkeypatch.setattr(db, "commit", refused)
    await service._dispatch_lifecycle_emails(db, assessment, "cancelled")
    assert live == []
    assert await _saved_bell(session_factory, tenant_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["in_app", "email"])
async def test_the_bell_setting_of_the_recipient(
    db,
    session_factory,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    live,
    channel,
):
    """HRP-1422: the in-app switch of an assigned assessment stops its row and
    its live event. The settings have no switch for a cancelled assessment, so
    that row is written either way."""
    from app.modules.notification.models import NotificationPreference

    await _ensure_templates(db, "assessment.self_evaluate", "assessment.self_cancelled")
    db.add(
        NotificationPreference(
            user_id=user.id,
            event_type="assessment_assigned",
            channel=channel,
            enabled=False,
        )
    )
    await db.commit()

    assessment_id = await _live_assessment(db, tenant, user, employee, "Quiet")
    await service.change_status(db, tenant.id, assessment_id, "cancelled")

    expected = ["cancelled"] if channel == "in_app" else ["evaluate", "cancelled"]
    bell = await _saved_bell(session_factory, tenant.id)
    assert [event for who, event in bell if who == user.id] == expected
    assert [
        m["payload"]["context"]["event"] for who, m, _ in live if who == user.id
    ] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("language", "title"), [("de", "Bewertung"), ("en", "Assessment")]
)
async def test_an_untitled_assessment_is_named_in_the_recipient_language(
    db,
    tenant,
    user,
    employee,
    assessment_statuses,
    assessment_types,
    live,
    monkeypatch,
    language,
    title,
):
    """HRP-1422: the bell and the letter called it "Assessment" to everyone."""
    import app.core.email as email_mod
    from app.config import settings
    from app.modules.assessment.models import Assessment

    monkeypatch.setattr(settings, "available_locales", "de,en")
    await _ensure_templates(db, "assessment.self_cancelled")
    assessment_id = await _live_assessment(db, tenant, user, employee, "Titled")
    user.language = language
    assessment = await db.get(Assessment, assessment_id)
    assessment.title = None
    await db.commit()
    live.clear()
    letters: list[tuple[str, str]] = []
    monkeypatch.setattr(
        email_mod,
        "enqueue_email",
        lambda to, subject, body, **kwargs: letters.append((to, subject)),
    )

    await service.change_status(db, tenant.id, assessment_id, "cancelled")

    shown = [m["payload"]["context"]["title"] for who, m, _ in live if who == user.id]
    assert shown == [title]
    assert title in next(subject for to, subject in letters if to == user.email)
