"""Service layer for the moderated signup flow (HRP-259 — M1).

Handles three transitions plus the Slack moderation side effects:

* ``create_signup_request``  — landing form submit, sends verify email.
* ``verify_signup_request``  — visitor clicks emailed link, flips to
  ``pending_moderation`` and emits ``signup.email_verified`` so the
  enterprise Slack handler can post the moderation card. A repeat
  submit / re-click for a request already in the queue emits a
  Redis-throttled ``signup.moderation_reminder`` instead (HRP-538).
* ``approve_signup`` / ``reject_signup`` — invoked by the EE Slack
  Bolt listener (see ``ee.slack_signup_actions``); approve provisions
  a real Tenant + User pair and emails a one-time magic-login link.

Anti-abuse: per-IP rate limit + Cloudflare Turnstile on create, same
shape as the demo bootstrap. Both fail closed so a Redis flake or
empty bot-guard secret in prod cannot widen the funnel.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from jwt import PyJWTError as JWTError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError
from app.core.i18n import resolve_locale
from app.core.redis import bump_counter, redis_client
from app.core.security import (
    create_magic_login_token,
    create_signup_verify_token,
    decode_token,
    hash_password,
)
from app.modules.signup.models import SignupRequest
from app.modules.signup.schemas import SignupRequestFields

logger = logging.getLogger(__name__)


_TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

_turnstile_bypass_warned = False


def _warn_signup_turnstile_bypass_once() -> None:
    """One-shot warning when SIGNUP_TURNSTILE_SECRET is empty.

    Production validator below refuses to start a deployed tier
    without it; this covers dev / staging without a secret while
    still leaving a single audit line in the logs.
    """
    global _turnstile_bypass_warned
    if _turnstile_bypass_warned:
        return
    _turnstile_bypass_warned = True
    logger.warning(
        "signup turnstile: SIGNUP_TURNSTILE_SECRET is empty — bot "
        "guard is BYPASSED. Set the secret before opening the public "
        "/register form."
    )


async def _verify_turnstile(token: str | None, *, remote_ip: str | None) -> bool:
    """Cloudflare Turnstile verifier — mirror of demo.turnstile.

    A dedicated copy keeps both flows independently configurable (one
    can ship Turnstile before the other) without coupling secrets.
    """
    secret = settings.signup_turnstile_secret
    if not secret:
        _warn_signup_turnstile_bypass_once()
        return True
    if not token:
        return False
    import httpx

    payload: dict[str, str] = {"secret": secret, "response": token}
    if remote_ip:
        payload["remoteip"] = remote_ip
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(_TURNSTILE_VERIFY_URL, data=payload)
        if resp.status_code != 200:
            logger.warning(
                "signup turnstile: siteverify returned HTTP %s",
                resp.status_code,
            )
            return False
        body = resp.json()
        return bool(body.get("success"))
    except Exception:  # noqa: BLE001
        logger.exception("signup turnstile: verification failed")
        return False


async def _enforce_rate_limit(remote_ip: str | None) -> None:
    """Per-IP per-hour throttle, counted by ``core.redis.bump_counter``.

    The counting is shared with the other throttles (HRP-596); the policy
    is not. Redis failure fails closed here — a transient flake is
    preferable to opening the funnel.

    The window the helper keeps is anchored at the first attempt. This
    call site used to re-arm the TTL on every attempt, refused ones
    included, so a throttled IP could hold itself over the cap forever by
    retrying — the same defect HRP-645 fixed on the demo throttle.
    """
    limit = settings.signup_rate_limit_per_ip_per_hour
    if remote_ip is None or limit <= 0:
        return
    try:
        if await bump_counter(f"signup:rl:{remote_ip}", 3600) > limit:
            raise AppError("signup_rate_limited", status.HTTP_429_TOO_MANY_REQUESTS)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("signup rate-limit: redis unavailable, refusing request")
        raise AppError(
            "signup_temporarily_unavailable",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc


async def _find_by_email(db: AsyncSession, email: str) -> SignupRequest | None:
    """Case-insensitive lookup. Mirrors the DB unique index."""
    result = await db.execute(
        select(SignupRequest).where(func.lower(SignupRequest.email) == email.lower())
    )
    return result.scalar_one_or_none()


async def create_signup_request(
    db: AsyncSession,
    data: SignupRequestFields,
    *,
    remote_ip: str | None,
    source: str = "landing",
    demo_tenant_id_snapshot: uuid.UUID | None = None,
    keep_demo_data: bool = False,
    request_locale: str | None = None,
) -> SignupRequest:
    """Create a fresh SignupRequest and email a verification link.

    ``request_locale`` is the visitor's resolved interface locale
    (X-Locale / NEXT_LOCALE / Accept-Language, HRP-513): the landing form
    carries a language switcher, so the browser header alone would send
    the verification email in the wrong language.

    Idempotency: a repeat submit for a still-pending row re-issues a
    verify email but does not reset the timestamps. A submit for an
    already-approved/rejected email returns 409 — the email belongs
    to someone we either let in or actively blocked, so we don't let
    the form quietly reopen the queue. ``email`` is stored as the
    visitor typed it for display; uniqueness is enforced on
    ``lower(email)`` via a Postgres unique index.
    """
    if not await _verify_turnstile(data.turnstile_token, remote_ip=remote_ip):
        raise AppError("signup_bot_guard_failed", status.HTTP_400_BAD_REQUEST)
    await _enforce_rate_limit(remote_ip)

    email_norm = data.email.lower().strip()
    locale = resolve_locale(accept_language=request_locale)

    existing = await _find_by_email(db, email_norm)
    if existing is not None:
        if existing.status in ("approved", "rejected"):
            # Neutral 409 — don't leak whether the address was let in
            # or rejected (avoids handing an enumeration oracle to a
            # scripted scraper).
            raise AppError("signup_request_already_exists", status.HTTP_409_CONFLICT)
        # Pending row: re-send the verify email but keep the existing
        # created_at + id. ``status`` stays whatever it was — a click
        # on the old link must still flip a pending_email_verify row
        # to pending_moderation; a click on the new link is harmless.
        #
        # The verify email below is re-sent in *this* request's locale
        # (the visitor may have used the language switcher since), so the
        # stored locale follows it. Keeping the original would let the
        # later decision email contradict the last email they received.
        # Same latest-submit-wins rule for keep_demo_data and the demo
        # tenant snapshot — the visitor may have re-opened the save-access
        # modal (possibly from a *newer* sandbox after the first one was
        # purged) and changed their mind. A stale snapshot would convert
        # the wrong sandbox on approve; a NULL one from an earlier landing
        # submit would silently drop the checkbox. Only the demo save-access
        # path supplies a snapshot, so never downgrade one to None here.
        if (
            existing.locale != locale
            or existing.keep_demo_data != keep_demo_data
            or (
                demo_tenant_id_snapshot is not None
                and existing.demo_tenant_id_snapshot != demo_tenant_id_snapshot
            )
        ):
            existing.locale = locale
            existing.keep_demo_data = keep_demo_data
            if demo_tenant_id_snapshot is not None:
                existing.demo_tenant_id_snapshot = demo_tenant_id_snapshot
            await db.commit()
            await db.refresh(existing)
        await _send_signup_verify_email(existing, request_locale=request_locale)
        if existing.status == "pending_moderation":
            # The visitor came back and re-submitted the form while their
            # request is still sitting in the moderation queue — the
            # strongest signal we have that the original moderation card
            # was lost or forgotten (HRP-538).
            await _maybe_publish_moderation_reminder(existing)
        return existing

    row = SignupRequest(
        email=email_norm,
        first_name=(data.first_name or "").strip() or None,
        last_name=(data.last_name or "").strip() or None,
        company_name=(data.company_name or "").strip() or None,
        role=(data.role or "").strip() or None,
        status="pending_email_verify",
        source=source,
        locale=locale,
        demo_tenant_id_snapshot=demo_tenant_id_snapshot,
        keep_demo_data=keep_demo_data,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    await _send_signup_verify_email(row, request_locale=request_locale)
    return row


async def _send_signup_verify_email(
    row: SignupRequest, *, request_locale: str | None = None
) -> None:
    """Best-effort send of the verify-email link. Never raises.

    i18n F4: a landing-form visitor has neither an account nor a tenant,
    so the browser's Accept-Language is the whole chain — it falls
    through to the deployment default when the header is absent or names
    no supported locale.
    """
    try:
        from app.core.email import send_signup_verify_email

        token = create_signup_verify_token(str(row.id))
        send_signup_verify_email(
            row.email,
            token,
            locale=resolve_locale(accept_language=request_locale),
        )
    except Exception:
        logger.exception("signup: failed to send verify email for request %s", row.id)


async def verify_signup_request(
    db: AsyncSession, token: str
) -> tuple[SignupRequest, bool]:
    """Validate a verify token; flip pending_email_verify → pending_moderation.

    Returns ``(row, already_verified)``. ``already_verified`` is True
    for a repeat click (idempotent — the SPA shows the same waiting
    screen). Approved / rejected / expired rows raise 409 so we don't
    walk a finalized request back into the moderation queue.
    """
    try:
        payload = decode_token(token)
    except JWTError as exc:
        raise AppError(
            "signup_verify_link_invalid_or_expired", status.HTTP_401_UNAUTHORIZED
        ) from exc
    if payload.get("type") != "signup_verify":
        raise AppError("signup_verify_link_invalid", status.HTTP_401_UNAUTHORIZED)
    sub = payload.get("sub")
    if not sub:
        raise AppError("signup_verify_link_invalid", status.HTTP_401_UNAUTHORIZED)
    try:
        request_id = uuid.UUID(str(sub))
    except (TypeError, ValueError) as exc:
        raise AppError(
            "signup_verify_link_invalid", status.HTTP_401_UNAUTHORIZED
        ) from exc

    # SELECT ... FOR UPDATE + populate_existing is the standard remedy for
    # async cross-request TOCTOU in this codebase (see memory
    # ``feedback_sqlalchemy_race_fix``). Without it, two concurrent verify
    # clicks (Outlook SafeLinks / Gmail link-preview prefetch + the
    # visitor's own click) would both observe pending_email_verify, both
    # flip to pending_moderation, and the signup.email_verified event
    # would publish twice — double Slack moderation cards + duplicate
    # analytics conversion beacons.
    row = (
        await db.execute(
            select(SignupRequest)
            .where(SignupRequest.id == request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("signup_request_not_found", status.HTTP_404_NOT_FOUND)

    if row.status == "pending_email_verify":
        row.email_verified_at = datetime.now(UTC)
        row.status = "pending_moderation"
        await db.commit()
        await db.refresh(row)
        await _publish_email_verified(row)
        return row, False

    if row.status == "pending_moderation":
        # Visitor clicked the verify link twice — already in the queue.
        # The row was locked by the first call, so we observe the
        # post-transition state without re-publishing the original
        # event. A genuinely later re-click is a stuck-request signal,
        # so fire the throttled reminder instead (HRP-538).
        # Commit FIRST to release the FOR UPDATE lock: the EE reminder
        # handler may persist slack_message_ts on this very row from
        # its own session, and publishing while still holding the lock
        # would self-deadlock until idle_in_transaction_session_timeout
        # kills the connection. Nothing was written in this branch —
        # the commit only ends the transaction (expire_on_commit=False
        # keeps ``row`` readable).
        await db.commit()
        await _maybe_publish_moderation_reminder(row)
        return row, True

    # approved / rejected / expired — the request is no longer pending.
    raise AppError("signup_request_already_processed", status.HTTP_409_CONFLICT)


def _event_payload(row: SignupRequest) -> dict[str, Any]:
    """Shared payload for signup.* events — keyed by the request row."""
    return {
        "signup_request_id": str(row.id),
        "email": row.email,
        "first_name": row.first_name,
        "last_name": row.last_name,
        "company_name": row.company_name,
        "role": row.role,
        "source": row.source,
    }


async def _publish_email_verified(row: SignupRequest) -> None:
    """Emit ``signup.email_verified`` so EE handlers can fan out.

    Slack moderation message is the canonical subscriber but the event
    is generic — analytics or any future audit hook can subscribe
    without touching this module.
    """
    try:
        from app.core.events import publish

        await publish("signup.email_verified", _event_payload(row))
    except Exception:
        logger.exception(
            "signup: failed to publish signup.email_verified for %s", row.id
        )


_REMINDER_MIN_AGE = timedelta(minutes=15)


async def _maybe_publish_moderation_reminder(row: SignupRequest) -> None:
    """Emit ``signup.moderation_reminder`` for a stuck request (HRP-538).

    Fired when the visitor re-submits the landing form or re-clicks the
    verify link while their request is still ``pending_moderation`` —
    evidence the original moderation card was lost or forgotten.

    Two guards keep the moderation channel quiet:

    * Age gate — no reminder within ``_REMINDER_MIN_AGE`` of the email
      being verified. A mail-scanner prefetch (Outlook SafeLinks,
      Gmail) routinely flips the row seconds before the visitor's own
      click; without the gate that second click would produce a false
      "still awaiting moderation" ping right after the original card
      (and could race the card's ``slack_message_ts`` persist into a
      duplicate card). Redis-independent, so it holds across restarts.
    * Redis throttle — at most one event per request per hour
      (``SET NX EX``), so repeated clicks past the age gate can't spam.

    Best-effort on both legs: a Redis or bus failure is logged and
    swallowed — a reminder must never break the visitor-facing flow,
    and unlike the anti-abuse rate limit there is nothing to fail
    closed over.
    """
    verified_at = row.email_verified_at
    if verified_at is None:
        return
    if verified_at.tzinfo is None:
        verified_at = verified_at.replace(tzinfo=UTC)
    if datetime.now(UTC) - verified_at < _REMINDER_MIN_AGE:
        return

    try:
        async with redis_client() as client:
            first = await client.set(f"signup:remind:{row.id}", "1", nx=True, ex=3600)
            if not first:
                return
    except Exception:  # noqa: BLE001
        logger.warning(
            "signup: reminder throttle unavailable — skipping reminder for %s",
            row.id,
            exc_info=True,
        )
        return

    try:
        from app.core.events import publish

        await publish("signup.moderation_reminder", _event_payload(row))
    except Exception:
        logger.exception(
            "signup: failed to publish signup.moderation_reminder for %s",
            row.id,
        )


def _slugify(name: str) -> str:
    """Mirror ``auth.service._slugify`` — kept private so the two
    modules can evolve independently."""
    import re

    slug = (name or "").lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return slug[:255] or "tenant"


async def _get_pending_for_moderation(
    db: AsyncSession, signup_request_id: uuid.UUID
) -> SignupRequest:
    """Load a signup row for a moderation decision, locked FOR UPDATE.

    Moderation now has two channels — the Slack buttons and the
    platform-admin UI (HRP-457) — so two moderators can genuinely race
    on the same row. FOR UPDATE + populate_existing (memory
    ``feedback_sqlalchemy_race_fix``) serialises them: the loser blocks
    until the winner commits, then observes the final status and gets
    the 409 instead of double-provisioning a tenant / double-emailing.
    """
    row = (
        await db.execute(
            select(SignupRequest)
            .where(SignupRequest.id == signup_request_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("signup_request_not_found", status.HTTP_404_NOT_FOUND)
    if row.status != "pending_moderation":
        raise AppError(
            "signup_request_not_awaiting_moderation", status.HTTP_409_CONFLICT
        )
    return row


async def _convert_demo_tenant(db: AsyncSession, row: SignupRequest) -> Any:
    """Convert the visitor's demo sandbox into their real workspace.

    Returns the converted ``Tenant`` or ``None`` when the sandbox no
    longer exists (TTL purge won the race) — the caller then falls back
    to provisioning a fresh empty tenant.

    FOR UPDATE serialises against ``purge_expired_demo_tenants``: its
    DELETE is guarded by ``is_demo IS TRUE``, so once we flip the flag
    under the row lock the purge becomes a no-op for this tenant (the
    task already logs and skips that case). The demo slug is kept — it
    is an internal identifier and renaming would add a uniqueness race
    for no user-visible gain.

    All existing logins are deactivated: the throw-away demo admin and
    the seeded employee accounts share well-known demo credentials that
    must not survive into a real workspace. Data (employees, vacancies,
    assessments) stays.
    """
    from app.modules.auth.models import User
    from app.modules.company.models import Tenant

    tenant = (
        await db.execute(
            select(Tenant)
            .where(
                Tenant.id == row.demo_tenant_id_snapshot,
                Tenant.is_demo.is_(True),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if tenant is None:
        logger.info(
            "signup-approve: demo tenant %s for request %s already purged — "
            "provisioning a fresh tenant instead",
            row.demo_tenant_id_snapshot,
            row.id,
        )
        return None

    tenant.is_demo = False
    tenant.expires_at = None
    tenant.name = row.company_name or row.email

    await db.execute(
        update(User).where(User.tenant_id == tenant.id).values(is_active=False)
    )

    # Demo tenants start with zero free credits (only the demo bonus), so
    # reset the free pool to the standard monthly allotment a fresh tenant
    # would get. Point-wise lazy EE import (open-core mechanism 3):
    # community builds have no billing and skip silently.
    try:
        from ee.credits import refill_free_credits
        from ee.pricing import FREE_CREDITS_MONTHLY

        await refill_free_credits(db, tenant.id, FREE_CREDITS_MONTHLY)
    except ImportError:
        pass

    logger.info(
        "signup-approve: converted demo tenant %s into a real workspace for request %s",
        tenant.id,
        row.id,
    )
    return tenant


async def approve_signup(
    db: AsyncSession,
    signup_request_id: uuid.UUID,
    *,
    moderator_slack_user_id: str | None = None,
    moderator_user_id: uuid.UUID | None = None,
) -> tuple[SignupRequest, str, dict[str, Any]]:
    """Approve a pending_moderation row, provision Tenant + User + role.

    Returns ``(row, magic_login_token, tenant_user_payload)``. The
    caller (Slack Bolt handler or the platform-admin endpoint, HRP-457)
    is responsible for emailing the magic link and updating the Slack
    moderation card. Re-approval of a finalised row raises 409 —
    moderators see an "already processed" reply instead. Exactly one of
    the moderator identities is expected: the Slack path passes the
    Slack user id, the admin path the platform admin's user id.
    """
    from app.modules.auth.models import Role, User, user_roles
    from app.modules.auth.roles import ensure_baseline_employee_role
    from app.modules.company.models import Tenant

    row = await _get_pending_for_moderation(db, signup_request_id)

    # ── Tenant ----------------------------------------------------------
    # A demo visitor who checked "keep my demo data" gets their sandbox
    # converted into the real workspace instead of a fresh empty tenant.
    # Falls through to fresh provisioning when the sandbox was already
    # purged (the TTL beat runs every 5 minutes; moderation can take days).
    tenant: Tenant | None = None
    if row.keep_demo_data and row.demo_tenant_id_snapshot is not None:
        tenant = await _convert_demo_tenant(db, row)

    if tenant is None:
        # The slug uniqueness check is best-effort — two concurrent approves
        # with the same company_name would both observe base_slug as free
        # and race on the unique index. Wrap the insert in a small retry so
        # the collision triggers the suffix path instead of bubbling a 500
        # back to the moderator.
        from sqlalchemy.exc import IntegrityError

        base_slug = _slugify(row.company_name or row.email.split("@", 1)[0])
        candidate_slugs = [base_slug] + [
            f"{base_slug}-{uuid.uuid4().hex[:6]}" for _ in range(4)
        ]
        last_error: Exception | None = None
        for slug in candidate_slugs:
            if (
                await db.execute(select(Tenant).where(Tenant.slug == slug))
            ).scalar_one_or_none():
                continue
            attempt = Tenant(name=row.company_name or row.email, slug=slug)
            db.add(attempt)
            try:
                await db.flush()
                tenant = attempt
                break
            except IntegrityError as exc:
                last_error = exc
                await db.rollback()
                # The rollback released the FOR UPDATE lock and discarded the
                # transaction — re-acquire the locked row so the next attempt
                # keeps the same race protection (a concurrent moderator may
                # have finalised the row in the gap, which raises the 409).
                row = await _get_pending_for_moderation(db, signup_request_id)
        if tenant is None:
            raise AppError(
                "signup_tenant_slug_unavailable", status.HTTP_409_CONFLICT
            ) from last_error

    # HRP-181 REDO mirror: seed the canonical 9-stage recruitment funnel,
    # but isolate failures via SAVEPOINT so a half-applied chain doesn't
    # block account creation. Runs for converted demo tenants too — the
    # demo seed never creates VacancyStage rows, and the seeder is
    # idempotent for tenants that somehow already have them.
    try:
        from app.modules.recruitment.vacancy_service import (
            seed_default_recruitment_stages,
        )

        async with db.begin_nested():
            await seed_default_recruitment_stages(db, tenant.id)
    except Exception:
        logger.exception(
            "signup-approve: failed to seed default recruitment stages for tenant %s",
            tenant.id,
        )

    # ── User ------------------------------------------------------------
    # Random password until the first entry: the magic link in the
    # approval letter asks for the account's own one then (HRP-1161).
    user = User(
        email=row.email,
        password_hash=hash_password(secrets.token_urlsafe(32)),
        first_name=row.first_name or "",
        last_name=row.last_name or "",
        tenant_id=tenant.id,
        email_verified_at=datetime.now(UTC),
        # HRP-575: the applicant chose this locale on the landing form —
        # carrying it onto the account keeps the UI and every later
        # email in that language, not just the moderation decision.
        language=row.locale,
    )
    db.add(user)
    await db.flush()

    admin_role = (
        await db.execute(
            select(Role).where(Role.code == "admin", Role.is_system.is_(True))
        )
    ).scalar_one_or_none()
    if admin_role is not None:
        await db.execute(
            user_roles.insert().values(user_id=user.id, role_id=admin_role.id)
        )
    await ensure_baseline_employee_role(db, user.id)

    # ── Mark signup approved -------------------------------------------
    now = datetime.now(UTC)
    row.status = "approved"
    row.moderated_at = now
    row.moderated_by_slack_user_id = moderator_slack_user_id
    row.moderated_by_user_id = moderator_user_id

    await db.commit()
    await db.refresh(row)
    await db.refresh(user)
    await db.refresh(tenant)
    # HRP-927 (a): the applicant's saved public checks; never fails here.
    from app.modules.public_check.move import move_after_signup

    await move_after_signup(db, user)

    token = create_magic_login_token(str(user.id), str(tenant.id))

    payload = {
        "tenant_id": str(tenant.id),
        "tenant_name": tenant.name,
        # The applicant's own company, None when the form left it blank:
        # the tenant name falls back to the email, which is no company
        # (HRP-1161). Every approval path emails this one.
        "company_name": row.company_name,
        "user_id": str(user.id),
        "user_email": user.email,
    }
    return row, token, payload


async def reject_signup(
    db: AsyncSession,
    signup_request_id: uuid.UUID,
    *,
    moderator_slack_user_id: str | None = None,
    moderator_user_id: uuid.UUID | None = None,
    reason: str | None = None,
) -> SignupRequest:
    """Reject a pending_moderation row.

    No Tenant / User is created — the row stays around as an audit
    trail and the verified email is permanently barred from being
    re-submitted via the landing form (the next /signup-request POST
    for the same address returns 409).
    """
    row = await _get_pending_for_moderation(db, signup_request_id)

    reason_clean = (reason or "").strip() or None

    row.status = "rejected"
    row.moderated_at = datetime.now(UTC)
    row.moderated_by_slack_user_id = moderator_slack_user_id
    row.moderated_by_user_id = moderator_user_id
    row.reject_reason = reason_clean

    await db.commit()
    await db.refresh(row)

    # Best-effort notification to the visitor — never blocks reject.
    # The locale is the applicant's, captured at submit time (HRP-575):
    # Slack moderation has no HTTP request behind it and a rejected
    # visitor never got a tenant, so the stored value is the only signal
    # for their language. Passed through ``resolve_locale`` so a locale
    # the site has since dropped falls back instead of reaching the
    # renderer.
    try:
        from app.core.email import send_signup_rejected_email

        send_signup_rejected_email(
            row.email, reason_clean, locale=resolve_locale(user_language=row.locale)
        )
    except Exception:
        logger.exception(
            "signup: failed to send rejection email for request %s", row.id
        )

    return row
