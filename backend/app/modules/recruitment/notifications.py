"""Recruitment notifications dispatcher (R4c, §8.5, SCR-03).

The recruitment service publishes high-level events
(``recruitment.vacancy.assigned`` etc.); this module subscribes the
matching handlers at app startup. Each handler resolves the recipient
user(s) from the payload and decides their language and the context;
:mod:`app.modules.notification.service` does the rest - the in-app row,
the email, the live event, the per-user channel preferences.

Two execution paths:

* **Async path** — service-layer mutations publish via
  :func:`app.core.events.publish`. Handlers open their own
  :func:`app.database.async_session` because the originating request's
  session may already be closed.
* **Sync path** — Celery tasks fire on their own thread / process with
  a sync :class:`sqlalchemy.orm.Session`. They use :func:`notify_sync`,
  which goes through the service's sync twin (no event-bus round trip).

Cross-tenant leakage is impossible because every payload carries an
explicit ``tenant_id`` and queries filter on it.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.i18n import resolve_locale
from app.core.sections import ROLE_CODES, SECTIONS_BY_CODE, Level, role_level
from app.modules.auth.models import Role, User, user_roles
from app.modules.company.models import Tenant
from app.modules.notification.service import (
    get_template_for_locale,
    get_template_for_locale_sync,
    send_notification,
    send_notification_sync,
)
from app.modules.recruitment.models import CandidateVacancy, Interview
from app.modules.recruitment.scope import (
    UNRESTRICTED_ROLE_CODES,
    fenced_off_vacancy,
    fenced_off_vacancy_sync,
)

log = logging.getLogger(__name__)


# Stable mapping: event name → notification template code.
EVENT_TEMPLATE: dict[str, str] = {
    "recruitment.vacancy.assigned": "recruitment.vacancy_assigned",
    "recruitment.candidate.attached": "recruitment.candidate_attached",
    "recruitment.candidate.stage_changed": "recruitment.candidate_stage_changed",
    "recruitment.interview.scheduled": "recruitment.interview_scheduled",
    # HRP-699: the rest of the scheduling lifecycle — the time moved, an
    # attendee was dropped, or the interview was archived altogether.
    "recruitment.interview.rescheduled": "recruitment.interview_rescheduled",
    "recruitment.interview.interviewer_removed": (
        "recruitment.interview_interviewer_removed"
    ),
    "recruitment.interview.cancelled": "recruitment.interview_cancelled",
    "recruitment.interview.transcript_ready": "recruitment.interview_transcript_ready",
    "recruitment.interview.analysis_ready": "recruitment.interview_analysis_ready",
    # HRP-494: AI Insights analyses report under their own codes so the
    # subject names the mode the recruiter paid for and the body can
    # deep-link into the AI Insights block of the right vacancy. The
    # legacy ``interview_analysis_ready`` code above stays for the
    # interview-page cache-hit path, which has no candidate context.
    "recruitment.candidate.resume_analysis_ready": (
        "recruitment.resume_analysis_ready"
    ),
    "recruitment.candidate.resume_analysis_failed": (
        "recruitment.resume_analysis_failed"
    ),
    "recruitment.candidate.full_analysis_ready": ("recruitment.full_analysis_ready"),
    "recruitment.candidate.full_analysis_failed": ("recruitment.full_analysis_failed"),
    "recruitment.report.generated": "recruitment.report_generated",
    "recruitment.consent.signed": "recruitment.consent_signed",
    "recruitment.ai.task_failed": "recruitment.ai_task_failed",
    "recruitment.question_set.ready": "recruitment.question_set_ready",
    "recruitment.question_set.failed": "recruitment.question_set_failed",
    # HRP-373: a colleague was added as an evaluator on an assessment round.
    "recruitment.assessment.evaluator_invited": (
        "recruitment.assessment_evaluator_invited"
    ),
    # HRP-379: an external evaluator submitted their sheet — the vacancy
    # owner the page promised would be notified finally is.
    "recruitment.assessment.evaluator_submitted": (
        "recruitment.assessment_evaluator_submitted"
    ),
}

_RECRUITMENT = SECTIONS_BY_CODE["recruitment"]


def _hiring_roles(overrides: dict[tuple[str, str], Level], hidden: set[str]) -> list[str]:
    """Roles that receive fan-out notifications for events without an
    explicit user recipient (e.g. consent signed when the requester is
    gone, AI task failures that need attention): the ones the tenant's
    matrix gives ``manage`` on recruitment (HRP-830) - admin, hr and
    recruiter by default, the list this used to be - so a role the tenant
    closes the section for stops receiving candidate names.

    HRP-830 REDO: and only roles that see the whole workspace
    (``UNRESTRICTED_ROLE_CODES``). A manager or hiring manager at ``manage``
    runs hiring on their own vacancies only; a fan-out names a candidate on
    any vacancy and links to a page they could not open."""
    return [
        r
        for r in ROLE_CODES
        if r in UNRESTRICTED_ROLE_CODES
        and role_level(_RECRUITMENT, r, overrides, hidden) == "manage"
    ]


def _coerce_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except (TypeError, ValueError):
            return None
    return None


def _add_absolute_link(ctx: dict[str, Any]) -> None:
    """Expose ``link_url`` for templates that render a click-through.

    Event payloads carry ``link`` as a site-relative path — that is what
    the in-app bell needs. Email leaves the app, so the same target has
    to be absolute; the base comes from ``FRONTEND_URL`` (falling back to
    the deployment's canonical host).
    """
    link = ctx.get("link")
    if not link or ctx.get("link_url"):
        return
    if str(link).startswith(("http://", "https://")):
        ctx["link_url"] = link
        return
    from app.core.email_templates import frontend_url

    ctx["link_url"] = f"{frontend_url()}{link}"


def _dedupe(ids: Iterable[uuid.UUID | None]) -> list[uuid.UUID]:
    seen: set[uuid.UUID] = set()
    out: list[uuid.UUID] = []
    for uid in ids:
        if uid is None or uid in seen:
            continue
        seen.add(uid)
        out.append(uid)
    return out


# ---------------------------------------------------------------------------
# Async path — service layer
# ---------------------------------------------------------------------------


async def _async_resolve_users_by_ids(
    db: AsyncSession, tenant_id: uuid.UUID, user_ids: list[uuid.UUID]
) -> list[User]:
    if not user_ids:
        return []
    rows = (
        (
            await db.execute(
                select(User).where(
                    User.id.in_(user_ids),
                    User.tenant_id == tenant_id,
                    User.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def _async_resolve_admins(db: AsyncSession, tenant_id: uuid.UUID) -> list[User]:
    from app.modules.company.service import get_section_overrides

    roles = _hiring_roles(*await get_section_overrides(db, tenant_id))
    rows = (
        (
            await db.execute(
                select(User)
                .join(user_roles, user_roles.c.user_id == User.id)
                .join(Role, Role.id == user_roles.c.role_id)
                .where(
                    User.tenant_id == tenant_id,
                    User.is_active.is_(True),
                    Role.code.in_(roles),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


def _recipient_locales(
    recipients: list[User], tenant_default: str | None
) -> dict[uuid.UUID, str]:
    """Per-recipient interface locale (i18n F4).

    ``User.language > Tenant.default_locale > deployment default`` —
    the *recipient's* chain, never the acting user's request locale.
    """
    return {
        user.id: resolve_locale(
            user_language=user.language, tenant_default=tenant_default
        )
        for user in recipients
    }


def _letters(
    recipients: list[User], tenant_default: str | None, context: dict[str, Any]
) -> list[tuple[uuid.UUID, str, str, dict[str, Any]]]:
    """``(user id, email, locale, context)`` per recipient.

    What the event says, in each recipient's own words. Built for all of them
    before the first one is sent: every send commits, and a commit expires the
    ``User`` rows of a Celery task's session.
    """
    from app.modules.recruitment.common import stage_display_name

    locales = _recipient_locales(recipients, tenant_default)
    letters = []
    for user in recipients:
        ctx = dict(context)
        # HRP-1357: a default stage nobody renamed, in the recipient's
        # language - the payload carries the stored name and the code.
        if ctx.get("stage_name"):
            ctx["stage_name"] = stage_display_name(
                ctx.get("stage_code"), ctx["stage_name"], locales[user.id]
            )
        ctx.setdefault("recipient_name", f"{user.first_name} {user.last_name}".strip())
        # HRP-442/460: payloads carry a relative ``link`` so in-app
        # notifications can route on it; email needs it absolute.
        _add_absolute_link(ctx)
        letters.append((user.id, user.email or "", locales[user.id], ctx))
    return letters


async def _async_dispatch(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    template_code: str,
    event_type: str,
    recipients: list[User],
    context: dict[str, Any],
) -> int:
    """Send the event to each recipient through the notification service.

    Returns how many recipients it reached, by either channel. Each send
    commits: a database failure on one leaves the earlier ones delivered.
    """
    if not recipients:
        return 0
    tenant = await db.get(Tenant, tenant_id)
    letters = _letters(recipients, tenant.default_locale if tenant else None, context)
    # Asked once up front, so a code nobody seeded is one error, not one per
    # recipient. The en row answers for every locale.
    if not await get_template_for_locale(db, template_code, letters[0][2], tenant_id):
        return 0
    reached = 0
    for user_id, email, locale, ctx in letters:
        reached += await send_notification(
            db,
            tenant_id,
            template_code,
            user_id,
            email,
            ctx,
            event_type=event_type,
            locale=locale,
        )
    return reached


def _vacancy_of_interview(data: dict[str, Any]) -> Select:
    """The vacancy an interview event is about, for events whose payload
    names the interview only (HRP-971). Selects nothing without one."""
    return (
        select(CandidateVacancy.vacancy_id)
        .join(Interview, Interview.candidate_vacancy_id == CandidateVacancy.id)
        .where(Interview.id == _coerce_uuid(data.get("interview_id")))
    )


async def _async_handle(
    event: str,
    data: dict[str, Any],
    *,
    resolve_recipients,
    db: AsyncSession | None = None,
) -> None:
    """Top-level helper used by each per-event handler. ``db`` delivers in
    the caller's session (``publish_in_session``); without it the handler
    opens its own, as the event bus calls it."""
    tenant_id = _coerce_uuid(data.get("tenant_id"))
    if tenant_id is None:
        log.debug("recruitment notification missing tenant_id: %s", event)
        return

    template_code = EVENT_TEMPLATE.get(event)
    if not template_code:
        log.warning("no template mapping for event %s", event)
        return

    if db is None:
        from app.database import async_session

        async with async_session() as own:
            await _handle_in(own, event, template_code, tenant_id, data, resolve_recipients)
        return
    await _handle_in(db, event, template_code, tenant_id, data, resolve_recipients)


async def _handle_in(
    db: AsyncSession,
    event: str,
    template_code: str,
    tenant_id: uuid.UUID,
    data: dict[str, Any],
    resolve_recipients,
) -> None:
    event_type = event  # used for per-user channel preferences
    try:
        recipients = await resolve_recipients(db, tenant_id, data)
    except Exception:
        log.exception("recruitment notification recipient lookup failed: %s", event)
        return
    # HRP-971: a vacancy the recipient is a candidate on is out of their
    # reach, and so is its mail - the owner who applied to their own
    # vacancy does not hear about their rivals.
    vacancy_id = _coerce_uuid(data.get("vacancy_id"))
    if vacancy_id is None and data.get("interview_id"):
        vacancy_id = await db.scalar(_vacancy_of_interview(data))
    if vacancy_id is not None:
        recipients = [
            u for u in recipients if not await fenced_off_vacancy(db, u, vacancy_id)
        ]
    if not recipients:
        return
    await _async_dispatch(
        db,
        tenant_id=tenant_id,
        template_code=template_code,
        event_type=event_type,
        recipients=recipients,
        context=dict(data),
    )


# ---------------------------------------------------------------------------
# Per-event recipient resolvers
# ---------------------------------------------------------------------------


async def _resolve_vacancy_assigned(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    new_owner = _coerce_uuid(data.get("new_owner_id"))
    if not new_owner:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, [new_owner])


async def _others_by_ids(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any], *keys: str
) -> list[User]:
    """The people the payload names under ``keys``, without ``actor_id``: nobody
    is told about what they did themselves (HRP-1422)."""
    actor = _coerce_uuid(data.get("actor_id"))
    ids = _dedupe([_coerce_uuid(data.get(key)) for key in keys])
    return await _async_resolve_users_by_ids(
        db, tenant_id, [uid for uid in ids if uid != actor]
    )


async def _resolve_candidate_attached(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    return await _others_by_ids(db, tenant_id, data, "owner_id")


async def _resolve_candidate_stage(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    # HRP-982: ``actor_id`` names who moved the candidate; the recipients are
    # the owner and the recruiter who attached them.
    return await _others_by_ids(db, tenant_id, data, "owner_id", "attached_by_id")


async def _resolve_interview_user(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    ids = _dedupe(
        [
            _coerce_uuid(data.get("interviewer_id")),
            _coerce_uuid(data.get("owner_id")),
        ]
    )
    return await _async_resolve_users_by_ids(db, tenant_id, ids)


async def _resolve_interview_scheduled(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    """HRP-419: only the assigned interviewers, only for future interviews.

    Deliberately narrower than :func:`_resolve_interview_user` (still used
    by the transcript / analysis events): the vacancy owner and the person
    who filled in the Schedule modal are not automatically attendees, and
    an interview backfilled after the fact must not page anyone.
    """

    when = data.get("interview_date_iso")
    if isinstance(when, str) and when:
        try:
            moment = datetime.fromisoformat(when)
        except ValueError:
            moment = None
        if moment is not None:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            if moment < datetime.now(UTC):
                return []

    raw_ids = data.get("interviewer_ids")
    ids = _dedupe(
        [_coerce_uuid(v) for v in raw_ids]
        if isinstance(raw_ids, list)
        else [_coerce_uuid(data.get("interviewer_id"))]
    )
    if not ids:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, ids)


async def _resolve_interview_attendees(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    """HRP-699: exactly the ids the service put in the payload.

    The service already decided who the change affects (added / kept /
    removed / all), so this resolver must not widen the audience — and,
    unlike :func:`_resolve_interview_scheduled`, must not drop a past
    interview either: a cancellation is worth sending late.
    """

    raw_ids = data.get("interviewer_ids")
    ids = _dedupe(
        [_coerce_uuid(v) for v in raw_ids] if isinstance(raw_ids, list) else []
    )
    if not ids:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, ids)


async def _resolve_report_user(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    uid = _coerce_uuid(data.get("generated_by"))
    if not uid:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, [uid])


async def _resolve_consent_signed(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    uid = _coerce_uuid(data.get("requested_by"))
    if uid:
        return await _async_resolve_users_by_ids(db, tenant_id, [uid])
    return await _async_resolve_admins(db, tenant_id)


async def _resolve_ai_failed(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    return await _async_resolve_admins(db, tenant_id)


async def _resolve_assessment_evaluator(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    """HRP-373: the invited evaluator is the only recipient."""
    uid = _coerce_uuid(data.get("evaluator_user_id"))
    if not uid:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, [uid])


async def _resolve_assessment_submitted(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    """HRP-379: the vacancy owner, resolved by the publisher."""
    uid = _coerce_uuid(data.get("owner_user_id"))
    if not uid:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, [uid])


async def _resolve_question_set_user(
    db: AsyncSession, tenant_id: uuid.UUID, data: dict[str, Any]
) -> list[User]:
    """HRP-205: route to whoever requested the generation."""
    uid = _coerce_uuid(data.get("requested_by"))
    if not uid:
        return []
    return await _async_resolve_users_by_ids(db, tenant_id, [uid])


# ---------------------------------------------------------------------------
# Async handlers (registered in main.py lifespan)
# ---------------------------------------------------------------------------


async def on_vacancy_assigned(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.vacancy.assigned",
        data,
        resolve_recipients=_resolve_vacancy_assigned,
        db=db,
    )


async def on_candidate_attached(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.candidate.attached",
        data,
        resolve_recipients=_resolve_candidate_attached,
        db=db,
    )


async def on_candidate_stage_changed(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.candidate.stage_changed",
        data,
        resolve_recipients=_resolve_candidate_stage,
        db=db,
    )


async def on_interview_scheduled(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.interview.scheduled",
        data,
        resolve_recipients=_resolve_interview_scheduled,
        db=db,
    )


async def on_interview_rescheduled(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.interview.rescheduled",
        data,
        resolve_recipients=_resolve_interview_attendees,
        db=db,
    )


async def on_interview_interviewer_removed(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.interview.interviewer_removed",
        data,
        resolve_recipients=_resolve_interview_attendees,
        db=db,
    )


async def on_interview_cancelled(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.interview.cancelled",
        data,
        resolve_recipients=_resolve_interview_attendees,
        db=db,
    )


async def on_interview_transcript_ready(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.interview.transcript_ready",
        data,
        resolve_recipients=_resolve_interview_user,
        db=db,
    )


async def on_interview_analysis_ready(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.interview.analysis_ready",
        data,
        resolve_recipients=_resolve_interview_user,
        db=db,
    )


async def on_report_generated(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.report.generated", data, resolve_recipients=_resolve_report_user,
        db=db,
    )


async def on_consent_signed(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.consent.signed", data, resolve_recipients=_resolve_consent_signed,
        db=db,
    )


async def on_ai_task_failed(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.ai.task_failed", data, resolve_recipients=_resolve_ai_failed,
        db=db,
    )


async def on_question_set_ready(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.question_set.ready",
        data,
        resolve_recipients=_resolve_question_set_user,
        db=db,
    )


async def on_assessment_evaluator_invited(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.assessment.evaluator_invited",
        data,
        resolve_recipients=_resolve_assessment_evaluator,
        db=db,
    )


async def on_assessment_evaluator_submitted(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.assessment.evaluator_submitted",
        data,
        resolve_recipients=_resolve_assessment_submitted,
        db=db,
    )


async def on_question_set_failed(data: dict[str, Any], db: AsyncSession | None = None) -> None:
    await _async_handle(
        "recruitment.question_set.failed",
        data,
        resolve_recipients=_resolve_question_set_user,
        db=db,
    )


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


HANDLERS: dict[str, Any] = {
    "recruitment.vacancy.assigned": on_vacancy_assigned,
    "recruitment.candidate.attached": on_candidate_attached,
    "recruitment.candidate.stage_changed": on_candidate_stage_changed,
    "recruitment.interview.scheduled": on_interview_scheduled,
    "recruitment.interview.rescheduled": on_interview_rescheduled,
    "recruitment.interview.interviewer_removed": on_interview_interviewer_removed,
    "recruitment.interview.cancelled": on_interview_cancelled,
    "recruitment.interview.transcript_ready": on_interview_transcript_ready,
    "recruitment.interview.analysis_ready": on_interview_analysis_ready,
    "recruitment.report.generated": on_report_generated,
    "recruitment.consent.signed": on_consent_signed,
    "recruitment.ai.task_failed": on_ai_task_failed,
    "recruitment.question_set.ready": on_question_set_ready,
    "recruitment.question_set.failed": on_question_set_failed,
    "recruitment.assessment.evaluator_invited": on_assessment_evaluator_invited,
    "recruitment.assessment.evaluator_submitted": on_assessment_evaluator_submitted,
}


def register() -> None:
    """Subscribe all recruitment handlers to the in-process event bus."""
    from app.core.events import subscribe

    for event, handler in HANDLERS.items():
        subscribe(event, handler)


async def publish_in_session(db: AsyncSession, event: str, data: dict[str, Any]) -> None:
    """Deliver a recruitment event in ``db`` instead of over the event bus.

    The bus has subscribers only in the API process (``register`` runs from
    ``app.main``); inside a Celery worker ``publish`` reaches nobody, so
    code that may run there hands its own session in. Not ``register()`` in
    the worker: the handlers' own sessions come from the global engine,
    which each task's ``asyncio.run`` loop would reuse across loops.
    """
    handler = HANDLERS.get(event)
    if handler is not None:
        await handler(data, db=db)


# ---------------------------------------------------------------------------
# Sync path — used by Celery tasks
# ---------------------------------------------------------------------------


def _sync_resolve_admins(db: Session, tenant_id: uuid.UUID) -> list[User]:
    from app.modules.company.service import get_section_overrides_sync

    roles = _hiring_roles(*get_section_overrides_sync(db, tenant_id))
    rows = (
        (
            db.execute(
                select(User)
                .join(user_roles, user_roles.c.user_id == User.id)
                .join(Role, Role.id == user_roles.c.role_id)
                .where(
                    User.tenant_id == tenant_id,
                    User.is_active.is_(True),
                    Role.code.in_(roles),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


def _sync_resolve_users(
    db: Session, tenant_id: uuid.UUID, ids: list[uuid.UUID]
) -> list[User]:
    if not ids:
        return []
    rows = (
        (
            db.execute(
                select(User).where(
                    User.id.in_(ids),
                    User.tenant_id == tenant_id,
                    User.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


def notify_sync(
    db: Session,
    *,
    event: str,
    tenant_id: uuid.UUID,
    context: dict[str, Any],
    recipient_ids: list[uuid.UUID] | None = None,
    fallback_admins: bool = False,
) -> int:
    """Synchronous notification dispatch used by Celery tasks.

    Resolves ``recipient_ids`` to user rows (filtered by tenant) and sends
    to each through the notification service. Returns the number of
    recipients reached, by either channel.

    When ``fallback_admins`` is True and no recipients are supplied, the
    tenant's hiring users (``manage`` on recruitment) receive it —
    used for AI-task-failed events without a known initiator.
    """
    template_code = EVENT_TEMPLATE.get(event)
    if not template_code:
        log.warning("notify_sync: no template mapping for %s", event)
        return 0

    ids = _dedupe(recipient_ids or [])
    recipients = _sync_resolve_users(db, tenant_id, ids)
    # HRP-971: same fence as ``_async_handle``; a recipient it drops leaves
    # the notice to the hiring users when the event falls back to them.
    vacancy_id = _coerce_uuid(context.get("vacancy_id"))
    if vacancy_id is None and context.get("interview_id"):
        vacancy_id = db.scalar(_vacancy_of_interview(context))
    if vacancy_id is not None:
        recipients = [
            u for u in recipients if not fenced_off_vacancy_sync(db, u, vacancy_id)
        ]
    if not recipients and fallback_admins:
        recipients = _sync_resolve_admins(db, tenant_id)

    if not recipients:
        return 0

    tenant = db.get(Tenant, tenant_id)
    letters = _letters(recipients, tenant.default_locale if tenant else None, context)
    # Once up front, as in ``_async_dispatch``.
    if not get_template_for_locale_sync(db, template_code, letters[0][2], tenant_id):
        return 0
    reached = 0
    for user_id, email, locale, ctx in letters:
        reached += send_notification_sync(
            db,
            tenant_id,
            template_code,
            user_id,
            email,
            ctx,
            event_type=event,
            locale=locale,
        )
    # Every send has committed its row; this ends the transaction the last
    # one's re-read opened, so the task does not hold it while it goes on.
    db.commit()
    return reached
