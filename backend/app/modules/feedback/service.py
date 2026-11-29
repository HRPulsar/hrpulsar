"""In-product feedback: validate, then publish a neutral domain event.

Nothing is persisted — feedback is a notification, not a record: the
team reads it in a chat channel and acts on it there. Core therefore
only publishes ``feedback.submitted`` on the in-process bus; the
enterprise Slack handler (``ee/slack_notifications.py``) subscribes and
fans it out. Core stays chat-agnostic, and a community build simply has
no subscriber — the endpoint still accepts the submission (HRP-586).
"""

from __future__ import annotations

import logging
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError
from app.core.events import publish
from app.core.redis import bump_counter
from app.modules.auth.models import User
from app.modules.company.models import Tenant
from app.modules.feedback.schemas import FeedbackCreate

logger = logging.getLogger(__name__)


async def _enforce_rate_limit(user_id: uuid.UUID) -> None:
    """Per-user hourly cap on submissions.

    The endpoint fans straight out to the operators' chat, and public
    demo sandboxes hand any visitor a valid token — without a cap five
    demo tokens buy unlimited 2000-char pings. Fails closed, like signup
    and demo start (HRP-596): with the store down the cap is unknowable,
    and an unthrottled path into the operators' chat is worse than a
    convenience channel that is briefly unavailable.
    """
    limit = settings.feedback_rate_limit_per_user_per_hour
    if limit <= 0:
        return
    try:
        # The helper anchors the window at the first submission, so
        # refused retries can't hold the user over cap forever.
        if await bump_counter(f"feedback:rl:{user_id}", 3600) > limit:
            raise AppError("feedback_rate_limited", status.HTTP_429_TOO_MANY_REQUESTS)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "feedback rate-limit unavailable — refusing the submission",
            exc_info=True,
        )
        raise AppError(
            "feedback_rate_limited", status.HTTP_429_TOO_MANY_REQUESTS
        ) from e


async def submit_feedback(
    db: AsyncSession, user: User, payload: FeedbackCreate
) -> None:
    """Publish a user's feedback. Empty submissions are rejected.

    A bare email or phone is not empty: it is a demo visitor asking to be
    called back from the banner's "Talk to us" button. Feedback from a demo
    sandbox needs an email in any case (HRP-1130): the visitor is anonymous,
    and an answer nobody can reply to is a dead end for sales. The tenant
    decides, not the client's ``source`` — the header's "?" sends
    ``platform`` from a sandbox too.
    """
    message = (payload.message or "").strip()
    phone = (payload.contact_phone or "").strip()
    tenant_name, tenant_is_demo = "", False
    if user.tenant_id:
        row = (
            await db.execute(
                select(Tenant.name, Tenant.is_demo).where(Tenant.id == user.tenant_id)
            )
        ).first()
        if row:
            tenant_name, tenant_is_demo = row[0] or "", bool(row[1])
    if tenant_is_demo and not payload.contact_email:
        raise AppError("feedback_email_required", status.HTTP_400_BAD_REQUEST)
    if not (
        payload.rating
        or message
        or payload.clarity
        or payload.answer
        or payload.contact_email
        or phone
    ):
        raise AppError("feedback_empty", status.HTTP_400_BAD_REQUEST)
    await _enforce_rate_limit(user.id)

    await publish(
        "feedback.submitted",
        {
            "source": payload.source,
            "rating": payload.rating,
            "message": message,
            "clarity": payload.clarity,
            "context": payload.context,
            "context_title": (payload.context_title or "").strip(),
            "answer": payload.answer,
            "contact_email": payload.contact_email,
            "contact_name": (payload.contact_name or "").strip(),
            "contact_phone": phone,
            "user_email": user.email,
            "user_name": " ".join(
                p for p in (user.first_name, user.last_name) if p
            ).strip(),
            "tenant_name": tenant_name,
            "tenant_is_demo": tenant_is_demo,
        },
    )
