import logging
import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from functools import lru_cache
from html import unescape

from jinja2 import Template
from sqlalchemy import Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.config import settings
from app.core.email import enqueue_email
from app.modules.notification.models import (
    EmailLog,
    Notification,
    NotificationPreference,
    NotificationTemplate,
)

logger = logging.getLogger(__name__)


def _serialize_notification(notif: Notification, template_code: str) -> dict:
    return {
        "id": str(notif.id),
        "template_code": template_code,
        "status": notif.status,
        "context": notif.context,
        "is_read": notif.is_read,
        "created_at": notif.created_at.isoformat() if notif.created_at else None,
    }


async def resolve_recipient_locale(db: AsyncSession, user_id: uuid.UUID) -> str:
    """Effective interface locale of an email/notification recipient.

    User.language > Tenant.default_locale > deployment default — the
    recipient's own chain (i18n F4), never the sender's request locale.
    Safe in Celery/event contexts: no request object involved.
    """
    from app.core.i18n import resolve_locale
    from app.modules.auth.models import User
    from app.modules.company.models import Tenant

    user = await db.get(User, user_id)
    tenant = await db.get(Tenant, user.tenant_id) if user and user.tenant_id else None
    return resolve_locale(
        user_language=user.language if user else None,
        tenant_default=tenant.default_locale if tenant else None,
    )


@lru_cache(maxsize=256)
def _compiled(source: str) -> Template:
    """Compiled Jinja template keyed by its source string.

    NotificationTemplate rows change only via alembic (there is no
    update API), so a process-lifetime cache cannot serve stale content
    — and the dispatch loops render the same template once per
    recipient, where compiling dominates rendering ~46x.
    """
    return Template(source)


@lru_cache(maxsize=256)
def _compiled_html(source: str) -> Template:
    """Body variant of :func:`_compiled` with autoescape (HRP-568).

    Seeded markup in the template source stays literal; every
    interpolated context value — recipient names, vacancy and
    assessment titles, error strings — is HTML-escaped, so free-text
    user data cannot inject live markup into the branded email.
    """
    return Template(source, autoescape=True)


def render_db_template(
    template: NotificationTemplate, context: dict
) -> tuple[str, str]:
    """Render a DB template's subject and body with the standard context.

    Injects ``brand_name`` from the installation settings (HRP-515) so
    seeded templates can reference ``{{ brand_name }}`` instead of a
    hardcoded product name — branded instances render their own brand.
    Mirrors the email-layer escaping split (HRP-393,
    ``app/core/email_templates.py``): the HTML body escapes every
    interpolated value via autoescape (brand, names, titles — HRP-568
    closes the injection the old verbatim interpolation allowed), the
    plain-text subject renders raw. A caller-provided ``brand_name``
    wins in both (escaped in the body like any other value). The
    caller's dict is not mutated: persisted notification contexts stay
    free of the injected key.

    The rendered body is wrapped into the shared branded email layout
    (HRP-568) — logo header, accent color, localized footer — so
    DB-template emails match the ``render_*`` family instead of going
    out as bare HTML fragments. The footer locale is the template row's
    locale (the language the email itself is written in). In-app
    notifications are unaffected: they persist and render ``context``,
    never this body.
    """
    from app.core.email_templates import _render

    values = {"brand_name": settings.brand_name, **context}
    subject = _compiled(template.subject_template).render(values)
    body = _compiled_html(template.body_template).render(values)
    return subject, _render(subject, body, locale=template.locale or "en")


def render_db_template_preview(
    template: NotificationTemplate, context: dict
) -> tuple[str, str]:
    """Subject plus the body as plain text, for the in-app bell.

    The bell renders ``context.title`` / ``context.message`` as text, so
    it needs the letter's own words — :func:`render_db_template` wraps
    its body in the branded email layout, which is markup the bell would
    show raw. Callers that want the click-through omitted from the text
    (the row is already a link) render with ``link_url`` unset.
    """
    values = {"brand_name": settings.brand_name, **context}
    subject = _compiled(template.subject_template).render(values)
    body = _compiled_html(template.body_template).render(values)
    text = unescape(re.sub(r"<[^>]+>", " ", body))
    # Every tag becomes a space, so "<b>Card</b>." collapsed to "Card ." —
    # visible in the bell on any template that punctuates right after a tag.
    # Drop the space the stripping introduced before closing punctuation.
    return subject, re.sub(r"\s+([,.;:!?)»])", r"\1", " ".join(text.split()))


def _template_query(template_code: str, locale: str) -> Select:
    return select(NotificationTemplate).where(
        NotificationTemplate.code == template_code,
        NotificationTemplate.locale.in_([locale, "en"]),
    )


def _pick_template(
    rows: Iterable[NotificationTemplate],
    template_code: str,
    locale: str,
    tenant_id: uuid.UUID | None,
) -> NotificationTemplate | None:
    """The locale's row, else the en row.

    A code with neither is called but was never seeded by a migration. The
    error for that is logged here and nowhere else, so callers only decide
    what to do without the template.
    """
    by_locale = {t.locale: t for t in rows}
    template = by_locale.get(locale) or by_locale.get("en")
    if template is None:
        logger.error(
            "notification template not found: %s (locale %s, tenant %s)",
            template_code,
            locale,
            tenant_id,
        )
    return template


async def get_template_for_locale(
    db: AsyncSession,
    template_code: str,
    locale: str,
    tenant_id: uuid.UUID | None = None,
) -> NotificationTemplate | None:
    """Fetch the template row for a locale, falling back to the en row.

    The en row always exists for shipped codes (migrations seed en first),
    so the fallback only misses when the code itself is unknown - logged as
    an error; ``tenant_id`` is there for that line only.
    """
    rows = (await db.execute(_template_query(template_code, locale))).scalars().all()
    return _pick_template(rows, template_code, locale, tenant_id)


def get_template_for_locale_sync(
    db: Session,
    template_code: str,
    locale: str,
    tenant_id: uuid.UUID | None = None,
) -> NotificationTemplate | None:
    """Sync twin of :func:`get_template_for_locale` for Celery tasks."""
    rows = db.execute(_template_query(template_code, locale)).scalars().all()
    return _pick_template(rows, template_code, locale, tenant_id)


# Default event types with all channels enabled
DEFAULT_EVENT_TYPES = [
    "assessment_assigned",
    "assessment_deadline",
    "pdp_sent",
    "pdp_deadline",
    "exam_assigned",
    "invitation_received",
    "general",
]


def _preference_query(user_id: uuid.UUID, event_type: str, channel: str) -> Select:
    return select(NotificationPreference.enabled).where(
        NotificationPreference.user_id == user_id,
        NotificationPreference.event_type == event_type,
        NotificationPreference.channel == channel,
    )


async def is_channel_enabled(
    db: AsyncSession, user_id: uuid.UUID, event_type: str, channel: str
) -> bool:
    """Check if a notification channel is enabled for a user. Default: enabled."""
    result = await db.execute(_preference_query(user_id, event_type, channel))
    return result.scalar_one_or_none() is not False


def _is_channel_enabled_sync(
    db: Session, user_id: uuid.UUID, event_type: str, channel: str
) -> bool:
    """Sync twin of :func:`is_channel_enabled`."""
    result = db.execute(_preference_query(user_id, event_type, channel))
    return result.scalar_one_or_none() is not False


def _deliver(
    db: AsyncSession | Session,
    template: NotificationTemplate,
    *,
    tenant_id: uuid.UUID,
    recipient_id: uuid.UUID,
    recipient_email: str,
    context: dict,
    in_app: bool,
    email: bool,
) -> tuple[Notification | None, int]:
    """Render, add the in-app row and queue the letter for one recipient.

    The part both send functions share; it awaits nothing, the caller
    commits. Returns the row (``None`` when there is none) and what the
    caller answers with: 1 when either channel took it, else 0.

    A template that does not render is logged and reaches nobody - the other
    recipients of the same event still get theirs. A letter that could not be
    queued leaves its row without the ``sent`` status.
    """
    try:
        subject, body = render_db_template(template, context)
    except Exception:
        logger.exception("notification render failed: %s", template.code)
        return None, 0

    notif: Notification | None = None
    if in_app:
        # The bell and the toast show ``title or message``: without either the
        # entry has no name, so it takes the letter's subject. In a copy - the
        # caller may reuse the dict for a recipient with another language.
        if not (context.get("title") or context.get("message")):
            context = {**context, "title": subject}
        notif = Notification(
            tenant_id=tenant_id,
            template_id=template.id,
            recipient_id=recipient_id,
            context=context,
        )
        db.add(notif)

    # An account without an address has no letter to wait for.
    queued = False
    failed = False
    if email and recipient_email:
        try:
            enqueue_email(
                recipient_email,
                subject,
                body,
                tenant_id=str(tenant_id),
                template_code=template.code,
            )
            queued = True
        except Exception:
            failed = True
            logger.exception("notification email enqueue failed: %s", template.code)

    if notif is not None and not failed:
        notif.status = "sent"
        notif.sent_at = datetime.now(UTC)
    return notif, int(notif is not None or queued)


def _new_notification_event(notif: Notification, template_code: str) -> dict:
    return {
        "type": "notification.new",
        "payload": _serialize_notification(notif, template_code),
    }


async def publish_new_notification(
    db: AsyncSession, notif: Notification, template_code: str
) -> None:
    """The live event of a committed bell row; best-effort (CR12)."""
    try:
        from app.core.websocket import manager

        await db.refresh(notif)
        await manager.publish_to_user(
            str(notif.tenant_id),
            str(notif.recipient_id),
            _new_notification_event(notif, template_code),
        )
    except Exception:
        logger.exception("notification ws broadcast failed")


async def send_notification(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    template_code: str,
    recipient_id: uuid.UUID,
    recipient_email: str,
    context: dict,
    event_type: str = "general",
    locale: str | None = None,
) -> int:
    """Send a notification using a template.

    Checks user preferences before sending. Email is dispatched via
    enqueue_email — Celery task with inline fallback for self-hosted
    builds without a broker. The template row is picked by the
    recipient's locale (resolved from the recipient when not passed),
    falling back to the en row.

    Returns the number of recipients this call dispatched to: 1 when an
    in-app row was written or the email was handed to enqueue_email
    (either channel counts, both still count once), 0 when neither
    happened: the recipient has both channels switched off, only email is
    on and there is no address, the template is missing or does not
    render. The email is only queued - delivery is not checked, so 1 does
    not mean it arrived. The last two are errors and are logged as such.
    """
    if locale is None:
        locale = await resolve_recipient_locale(db, recipient_id)
    template = await get_template_for_locale(db, template_code, locale, tenant_id)
    if not template:
        return 0

    notif, reached = _deliver(
        db,
        template,
        tenant_id=tenant_id,
        recipient_id=recipient_id,
        recipient_email=recipient_email,
        context=context,
        in_app=await is_channel_enabled(db, recipient_id, event_type, "in_app"),
        email=await is_channel_enabled(db, recipient_id, event_type, "email"),
    )
    await db.commit()

    if notif is not None:
        await publish_new_notification(db, notif, template_code)

    return reached


def send_notification_sync(
    db: Session,
    tenant_id: uuid.UUID,
    template_code: str,
    recipient_id: uuid.UUID,
    recipient_email: str,
    context: dict,
    event_type: str = "general",
    *,
    locale: str,
) -> int:
    """:func:`send_notification` for Celery tasks, which have no event loop.

    Same rules and the same answer. The caller resolves the recipient's
    ``locale``; the live event goes through the worker's sync Redis client.
    """
    template = get_template_for_locale_sync(db, template_code, locale, tenant_id)
    if not template:
        return 0

    notif, reached = _deliver(
        db,
        template,
        tenant_id=tenant_id,
        recipient_id=recipient_id,
        recipient_email=recipient_email,
        context=context,
        in_app=_is_channel_enabled_sync(db, recipient_id, event_type, "in_app"),
        email=_is_channel_enabled_sync(db, recipient_id, event_type, "email"),
    )
    db.commit()

    if notif is not None:
        try:
            from app.core.celery_signals import publish_to_user

            db.refresh(notif)
            publish_to_user(
                str(tenant_id),
                str(recipient_id),
                _new_notification_event(notif, template_code),
            )
        except Exception:
            logger.exception("notification ws broadcast failed")

    return reached


async def list_notifications(
    db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> list[dict]:
    result = await db.execute(
        select(Notification)
        .where(
            Notification.tenant_id == tenant_id, Notification.recipient_id == user_id
        )
        .order_by(Notification.created_at.desc())
        .limit(50)
    )
    return [
        {
            "id": n.id,
            "template_id": n.template_id,
            "status": n.status,
            "context": n.context,
            "is_read": n.is_read,
            "sent_at": n.sent_at,
            "created_at": n.created_at,
        }
        for n in result.scalars().all()
    ]


async def get_unread_count(
    db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> int:
    result = await db.execute(
        select(func.count(Notification.id)).where(
            Notification.tenant_id == tenant_id,
            Notification.recipient_id == user_id,
            Notification.is_read == False,  # noqa: E712
        )
    )
    return result.scalar() or 0


async def mark_as_read(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    notification_ids: list[uuid.UUID] | None = None,
) -> int:
    """Mark notifications as read. If notification_ids is None, mark all as read."""
    stmt = (
        update(Notification)
        .where(
            Notification.tenant_id == tenant_id,
            Notification.recipient_id == user_id,
            Notification.is_read == False,  # noqa: E712
        )
        .values(is_read=True)
    )
    if notification_ids:
        stmt = stmt.where(Notification.id.in_(notification_ids))

    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# GF10: Notification Preferences
# ---------------------------------------------------------------------------


async def get_preferences(db: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    """Get all notification preferences for a user.

    Returns saved preferences merged with defaults (all enabled).
    """
    result = await db.execute(
        select(NotificationPreference).where(NotificationPreference.user_id == user_id)
    )
    saved = {(p.event_type, p.channel): p for p in result.scalars().all()}

    prefs = []
    for event_type in DEFAULT_EVENT_TYPES:
        for channel in ("email", "in_app"):
            key = (event_type, channel)
            if key in saved:
                p = saved[key]
                prefs.append(
                    {
                        "id": p.id,
                        "event_type": p.event_type,
                        "channel": p.channel,
                        "enabled": p.enabled,
                    }
                )
            else:
                prefs.append(
                    {
                        "id": None,
                        "event_type": event_type,
                        "channel": channel,
                        "enabled": True,
                    }
                )
    return prefs


async def update_preferences(
    db: AsyncSession, user_id: uuid.UUID, items: list
) -> list[dict]:
    """Upsert notification preferences for a user."""
    for item in items:
        result = await db.execute(
            select(NotificationPreference).where(
                NotificationPreference.user_id == user_id,
                NotificationPreference.event_type == item.event_type,
                NotificationPreference.channel == item.channel,
            )
        )
        pref = result.scalar_one_or_none()
        if pref:
            pref.enabled = item.enabled
        else:
            db.add(
                NotificationPreference(
                    user_id=user_id,
                    event_type=item.event_type,
                    channel=item.channel,
                    enabled=item.enabled,
                )
            )
    await db.commit()
    return await get_preferences(db, user_id)


# ---------------------------------------------------------------------------
# I3: Email delivery logs
# ---------------------------------------------------------------------------


async def list_email_logs(
    db: AsyncSession,
    tenant_id: uuid.UUID | None = None,
    skip: int = 0,
    limit: int = 50,
    status_filter: str | None = None,
    recipient_filter: str | None = None,
) -> tuple[list[dict], int]:
    """List email delivery logs. For admin/platform admin use."""
    query = select(EmailLog)
    count_query = select(func.count(EmailLog.id))

    if tenant_id is not None:
        query = query.where(EmailLog.tenant_id == tenant_id)
        count_query = count_query.where(EmailLog.tenant_id == tenant_id)
    if status_filter:
        query = query.where(EmailLog.status == status_filter)
        count_query = count_query.where(EmailLog.status == status_filter)
    if recipient_filter:
        by_recipient = EmailLog.recipient.icontains(recipient_filter, autoescape=True)
        query = query.where(by_recipient)
        count_query = count_query.where(by_recipient)

    total = (await db.execute(count_query)).scalar() or 0
    result = await db.execute(
        query.order_by(EmailLog.created_at.desc()).offset(skip).limit(limit)
    )
    logs = [
        {
            "id": log.id,
            "tenant_id": log.tenant_id,
            "recipient": log.recipient,
            "subject": log.subject,
            "template_code": log.template_code,
            "status": log.status,
            "message_id": log.message_id,
            "error": log.error,
            "attempts": log.attempts,
            "delivered_at": log.delivered_at,
            "created_at": log.created_at,
        }
        for log in result.scalars().all()
    ]
    return logs, total


async def update_email_log_status(
    db: AsyncSession,
    message_id: str,
    new_status: str,
    timestamp: datetime | None = None,
) -> bool:
    """Update email log status from webhook event. Returns True if found."""
    result = await db.execute(select(EmailLog).where(EmailLog.message_id == message_id))
    log = result.scalar_one_or_none()
    if not log:
        return False

    log.status = new_status
    if new_status == "delivered" and timestamp:
        log.delivered_at = timestamp
    await db.commit()
    return True
