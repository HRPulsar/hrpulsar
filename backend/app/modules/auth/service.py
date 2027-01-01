import asyncio
import contextlib
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import rbac_hooks
from app.core.access_scope import can_see_position_grades
from app.core.email import (
    email_provider_configured,
    send_account_created_email,
    send_invitation_email,
    send_invitation_reminder_email,
    send_verification_email,
)
from app.core.errors import AppError
from app.core.i18n import resolve_locale
from app.core.s3 import get_presigned_url
from app.core.security import (
    create_access_token,
    create_email_verification_token,
    create_refresh_token,
    create_reset_token,
    hash_password,
    verify_password,
)
from app.modules.auth.models import Invitation, Role, User, user_roles
from app.modules.auth.roles import ensure_baseline_employee_role
from app.modules.auth.schemas import (
    AcceptInvitationRequest,
    ChangePasswordRequest,
    InvitationCreate,
    InvitationEmailUpdate,
    InvitationUpdate,
    RegisterRequest,
    RoleCreate,
    RoleUpdate,
    UserUpdate,
)
from app.modules.company.models import Division, Tenant
from app.modules.demo.utils import (
    demo_persona_for_email,
    is_demo_cast_email,
    is_demo_tenant,
)
from app.modules.position.models import Position
from app.modules.storage.models import File


def _slugify(name: str) -> str:
    import re

    slug = name.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return slug[:255]


def _make_tokens(user: User) -> dict[str, str]:
    return {
        "access_token": create_access_token(
            str(user.id),
            str(user.tenant_id),
            user.token_version,
            language=user.language,
        ),
        "refresh_token": create_refresh_token(
            str(user.id), str(user.tenant_id), user.token_version
        ),
    }


# Statuses that revoke system access for users with an Employee card.
BLOCKED_EMPLOYEE_STATUSES = ("terminated", "inactive")


async def assert_employee_active(db: AsyncSession, user: User) -> None:
    """Raise 401 if the user has an Employee card with a blocking status.

    Users without an Employee record (e.g. tenant admins, platform admins)
    pass through. The check runs on every authenticated request and on every
    token-issuance path so terminated/inactive accounts cannot obtain or
    refresh credentials.
    """
    from app.modules.employee.models import Employee

    result = await db.execute(
        select(Employee.status).where(Employee.user_id == user.id)
    )
    status_value = result.scalar_one_or_none()
    if status_value in BLOCKED_EMPLOYEE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error_code": "employee_status_blocked",
                "status": status_value,
            },
            headers={"WWW-Authenticate": "Bearer"},
        )


def _user_to_dict(user: User, avatar_url: str | None = None) -> dict[str, Any]:
    from app.config import settings

    role_codes = [r.code for r in user.roles]
    return {
        "id": user.id,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_active": user.is_active,
        "tenant_id": user.tenant_id,
        "created_at": user.created_at,
        "email_verified_at": user.email_verified_at,
        "roles": role_codes,
        "avatar_url": avatar_url,
        "language": user.language,
        "deployment_mode": settings.deployment_mode,
        # Enterprise adds e.g. ``is_platform_admin`` here; community keeps
        # the UserRead schema defaults (seam is a no-op).
        **rbac_hooks.user_read_extras(role_codes),
    }


async def _resolve_file_url(db: AsyncSession, file_id: uuid.UUID | None) -> str | None:
    if not file_id:
        return None
    f = await db.get(File, file_id)
    if not f:
        return None
    return get_presigned_url(f.path)


# --- Auth ---


def _log_link_for_operator(title: str, message: str, path: str) -> None:
    """Self-hosted rescue hatch (HRP-390): print a link an email could not
    carry to the backend log, so the operator can hand it over. Never fires
    in SaaS — these tokens must not land in multi-tenant logs."""
    from app.config import settings

    if settings.deployment_mode != "onprem":
        return
    from app.core.email_templates import frontend_url

    logger.warning(
        "\n================= %s =================\n"
        "%s\n"
        "%s%s\n"
        "===========================================================",
        title,
        message,
        frontend_url(),
        path,
    )


def _log_verification_link(email: str, token: str) -> None:
    """When the verification email cannot be delivered, the operator can
    finish the signup by hand with the logged link."""
    _log_link_for_operator(
        "EMAIL VERIFICATION LINK",
        f"Verification email to {email} could not be delivered.\n"
        "Open this link to verify the account:",
        f"/verify-email?token={token}",
    )


async def _tenant_locale(db: AsyncSession, tenant_id: uuid.UUID) -> str:
    """Locale for a recipient who has no account yet (i18n F4).

    Invitations and other pre-account emails have no ``User.language`` and
    no request headers worth trusting (they are dispatched on behalf of
    the inviter, not the recipient), so the tenant default is the only
    honest signal; it falls through to the deployment default.
    """
    tenant = await db.get(Tenant, tenant_id)
    return resolve_locale(tenant_default=tenant.default_locale if tenant else None)


def _send_verification_or_log(email: str, user_id: str, *, locale: str = "en") -> None:
    """Best-effort verification email with the HRP-390 log fallback.

    Nothing may escape: the caller has already committed the user, and on
    the resend path a raised error would leak email existence through the
    response differential. Token creation stays inside the guard for the
    same reason.
    """
    token: str | None = None
    sent = False
    try:
        token = create_email_verification_token(user_id)
        sent = send_verification_email(email, token, locale=locale)
    except Exception:  # noqa: BLE001 - email failure must not block or leak
        logger.warning("Verification email delivery failed", exc_info=True)
    if not sent and token:
        _log_verification_link(email, token)


async def register(
    db: AsyncSession, data: RegisterRequest, *, request_locale: str | None = None
) -> dict[str, Any]:
    """Create the tenant + first user and send the verification email.

    ``request_locale`` is the caller's interface locale as resolved by
    :func:`app.core.i18n.resolve_locale_from_request` — X-Locale header,
    NEXT_LOCALE cookie, token claim, then Accept-Language (HRP-513). It
    ranks below the account/tenant preference and above nothing: a
    signed-out visitor who switched the language of the form must get the
    email in that language, not in whatever their browser advertises.
    """
    from app.config import settings

    # Managed installs close self-serve workspace creation (HRP-1039);
    # accounts then only arrive through invitations.
    if not settings.signup_enabled:
        raise AppError("signup_disabled", status.HTTP_403_FORBIDDEN)

    # Check email uniqueness (global, since tenant doesn't exist yet)
    existing = await db.execute(select(User).where(User.email == data.email))
    if existing.scalars().first():
        raise AppError("email_already_registered", status.HTTP_409_CONFLICT)

    # Create tenant
    slug = _slugify(data.company_name)
    existing_slug = await db.execute(select(Tenant).where(Tenant.slug == slug))
    if existing_slug.scalar_one_or_none():
        slug = f"{slug}-{uuid.uuid4().hex[:6]}"

    tenant = Tenant(name=data.company_name, slug=slug)
    db.add(tenant)
    await db.flush()

    # HRP-181 REDO: seed the canonical 9-stage recruitment funnel for
    # the new tenant. Soft-import + best-effort because the recruitment
    # module may legitimately be absent in non-recruitment builds (e.g.
    # the talent-market-only deployment shape), and an HR-funnel seed
    # error must not block account creation.
    #
    # Wrap the seed in a SAVEPOINT so an IntegrityError / ProgrammingError
    # inside ``seed_default_recruitment_stages`` (e.g. half-applied alembic
    # chain, race with a concurrent registration) only rolls back the
    # savepoint — the outer transaction stays usable for the User insert
    # below. Without the savepoint, AsyncSession enters PendingRollbackError
    # and the next ``db.flush()`` 500s.
    try:
        from app.modules.recruitment.vacancy_service import (
            seed_default_recruitment_stages,
        )

        async with db.begin_nested():
            await seed_default_recruitment_stages(db, tenant.id)
    except Exception:
        logger.exception(
            "Failed to seed default recruitment stages for tenant %s", tenant.id
        )

    # HRP-390: self-hosted installs without an email provider can never
    # deliver the verification email, and login is blocked until verified —
    # a guaranteed dead end. Verify at creation time instead; SaaS (and any
    # install with a provider) keeps the normal email verification flow.
    from app.config import settings
    from app.core.email import email_provider_configured

    auto_verify = (
        settings.deployment_mode == "onprem" and not email_provider_configured()
    )

    # Create user
    user = User(
        email=data.email,
        password_hash=hash_password(data.password),
        first_name=data.first_name,
        last_name=data.last_name,
        tenant_id=tenant.id,
        email_verified_at=datetime.now(UTC) if auto_verify else None,
    )
    db.add(user)
    await db.flush()

    # Assign admin role via direct insert to avoid lazy loading
    admin_role = await db.execute(
        select(Role).where(Role.code == "admin", Role.is_system == True)  # noqa: E712
    )
    role = admin_role.scalar_one_or_none()
    if role:
        await db.execute(user_roles.insert().values(user_id=user.id, role_id=role.id))
    await ensure_baseline_employee_role(db, user.id)

    await db.commit()

    if auto_verify:
        logger.info(
            "No email provider configured — auto-verified %s at registration "
            "(self-hosted self-serve signup, HRP-390)",
            data.email,
        )
        # HRP-927 (b): verified now - the saved public checks follow.
        from app.modules.public_check.move import move_after_signup

        await move_after_signup(db, user)
    else:
        # Self-serve signup: both the tenant and the user were just created
        # in this call, so neither carries a stored preference yet — the
        # browser's Accept-Language is the only recipient signal available.
        _send_verification_or_log(
            data.email,
            str(user.id),
            locale=resolve_locale(
                user_language=user.language,
                tenant_default=tenant.default_locale,
                accept_language=request_locale,
            ),
        )

    # Best-effort domain event — subscribers (e.g. the enterprise Slack
    # notifier) fan it out. Fires on account creation, before email
    # verification; a handler failure must never block registration.
    try:
        from app.core.events import publish

        await publish(
            "auth.registered",
            {
                "email": data.email,
                "company_name": data.company_name,
                "first_name": data.first_name,
                "last_name": data.last_name,
            },
        )
    except Exception:
        logger.exception("Failed to publish auth.registered event")

    return {
        "pending_verification": not auto_verify,
        "email": data.email,
        "auto_verified": auto_verify,
    }


async def dev_auto_register(
    db: AsyncSession, data: RegisterRequest, *, system_role: str | None = None
) -> dict[str, Any]:
    """Register + auto-verify in one step. For E2E tests only.

    ``system_role`` optionally grants an existing system role by code on top
    of the default admin role (e.g. the enterprise platform-admin role in
    ``DEPLOYMENT_MODE=saas`` E2E runs). The endpoint is E2E_MODE-gated.
    """
    # Reuse normal register logic (creates tenant, user, role)
    await register(db, data)

    # Auto-verify the user
    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.email == data.email)
    )
    user = result.scalar_one()
    user.email_verified_at = datetime.now(UTC)

    # Optionally grant an extra system role
    if system_role:
        extra_role = await db.execute(
            select(Role).where(
                Role.code == system_role,
                Role.is_system == True,  # noqa: E712
            )
        )
        role = extra_role.scalar_one_or_none()
        if not role:
            raise ValueError(f"system role {system_role!r} not found in database")
        await db.execute(user_roles.insert().values(user_id=user.id, role_id=role.id))

    await db.commit()
    await db.refresh(user)

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user.id)
    )
    user = result.scalar_one()
    await _stamp_first_login(db, user)

    tokens = _make_tokens(user)
    return {"user": _user_to_dict(user), **tokens, "token_type": "bearer"}


async def verify_email(db: AsyncSession, token: str) -> dict[str, Any]:
    """Verify email using JWT token. Returns auth tokens on success."""
    from jwt import PyJWTError as JWTError

    from app.core.security import decode_token

    try:
        payload = decode_token(token)
        if payload.get("type") != "email_verify":
            raise AppError("invalid_verification_token", status.HTTP_400_BAD_REQUEST)
        user_id = payload.get("sub")
    except JWTError:
        raise AppError(
            "invalid_or_expired_verification_token", status.HTTP_400_BAD_REQUEST
        )

    result = await db.execute(
        select(User)
        .options(selectinload(User.roles))
        .where(User.id == uuid.UUID(user_id))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AppError("invalid_verification_token", status.HTTP_400_BAD_REQUEST)

    # HRP-1035: a verification link in the inbox of a deactivated account —
    # a deleted employee's, say — is not a way back in. Same guards as
    # login and magic login; this path minted tokens with neither.
    if not user.is_active:
        raise AppError("account_deactivated", status.HTTP_403_FORBIDDEN)
    await assert_employee_active(db, user)

    if user.email_verified_at:
        # Already verified — just return tokens
        await _stamp_first_login(db, user)
        tokens = _make_tokens(user)
        return {"user": _user_to_dict(user), **tokens, "token_type": "bearer"}

    user.email_verified_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(user)
    # HRP-927 (b): the saved public checks of the address follow the user.
    from app.modules.public_check.move import move_after_signup

    await move_after_signup(db, user)

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user.id)
    )
    user = result.scalar_one()
    await _stamp_first_login(db, user)

    tokens = _make_tokens(user)
    return {"user": _user_to_dict(user), **tokens, "token_type": "bearer"}


# A demo sandbox mails only the few people its visitor added (HRP-806,
# HRP-813). Signed-out mail keyed on an address alone skips its accounts, or
# the visitor could mail every address they imported, one request at a time.
_OUTSIDE_DEMO = User.tenant_id.not_in(select(Tenant.id).where(Tenant.is_demo))


async def resend_verification(
    db: AsyncSession, email: str, *, request_locale: str | None = None
) -> None:
    """Resend verification email. Always returns success to prevent email enumeration.

    ``request_locale`` is the caller's interface locale as resolved by
    :func:`app.core.i18n.resolve_locale_from_request` — X-Locale header,
    NEXT_LOCALE cookie, token claim, then Accept-Language (HRP-513). It
    ranks below the account/tenant preference and above nothing: a
    signed-out visitor who switched the language of the form must get the
    email in that language, not in whatever their browser advertises.
    """
    # HRP-815: the address may hold accounts in several tenants.
    user = (
        await db.scalars(
            select(User)
            .where(
                User.email == email, User.email_verified_at.is_(None), _OUTSIDE_DEMO
            )
            .order_by(User.created_at)
        )
    ).first()

    if user:
        # The account exists here, so the full chain is available. The
        # tenant lookup stays inside the guard: an unknown email must not
        # cost an extra query (timing differential = enumeration oracle).
        tenant = await db.get(Tenant, user.tenant_id)
        locale = resolve_locale(
            user_language=user.language,
            tenant_default=tenant.default_locale if tenant else None,
            accept_language=request_locale,
        )
        _send_verification_or_log(email, str(user.id), locale=locale)


async def magic_login(
    db: AsyncSession, token: str, new_password: str | None = None
) -> dict[str, Any]:
    """Consume a one-time magic-login token (HRP-262 — M4).

    Token shape (see ``app.core.security.create_magic_login_token``):
      ``sub`` = ``User.id``, ``tenant_id`` = approved tenant id,
      ``type`` = ``magic_login``, ``jti`` = random uuid.

    HRP-1161: the account's first entry sets its password. The approval
    makes the account with a random one and this link works once, so
    without a password of their own the applicant could come back only
    through "Forgot password". ``magic_login_password_required`` is raised
    before the link is burnt - the page shows its form and sends the same
    link again, with the password. An account that signed in before keeps
    the password it has. That rests on ``first_login_at``, which is right
    while these links are minted for a just-made account only
    (``signup.service.approve_signup``).

    Replay guard: ``SETNX magic-login:used:<jti> ex=86400`` so a
    stolen link cannot be re-used and a double-click in a slow webmail
    client doesn't accidentally invalidate the visitor's session.
    Redis failure here fails *closed* (``_consume_magic_jti``): a link
    that cannot be marked used is not let through.
    """
    from jwt import PyJWTError as JWTError

    from app.core.security import decode_token

    try:
        payload = decode_token(token)
    except JWTError as exc:
        raise AppError(
            "magic_login_link_invalid_or_expired", status.HTTP_401_UNAUTHORIZED
        ) from exc
    if payload.get("type") != "magic_login":
        raise AppError("magic_login_link_invalid", status.HTTP_401_UNAUTHORIZED)
    jti = payload.get("jti")
    user_id_raw = payload.get("sub")
    if not jti or not user_id_raw:
        raise AppError("magic_login_link_invalid", status.HTTP_401_UNAUTHORIZED)

    try:
        user_id = uuid.UUID(str(user_id_raw))
    except (TypeError, ValueError) as exc:
        raise AppError(
            "magic_login_link_invalid", status.HTTP_401_UNAUTHORIZED
        ) from exc

    # Load + validate the user BEFORE burning the JTI. A transient DB
    # error or an account-status guard tripping must not strand the
    # link as "already used" — the visitor would then have no recovery
    # path other than asking a moderator to re-approve.
    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise AppError("account_not_available", status.HTTP_401_UNAUTHORIZED)

    # Verify the JWT's tenant_id claim matches the user's current
    # tenant. If a moderator re-tenants the user between approve and
    # click, the token must NOT silently issue access to whichever
    # tenant the user happens to be on now.
    token_tenant_id = payload.get("tenant_id")
    if token_tenant_id and str(user.tenant_id) != str(token_tenant_id):
        raise AppError("magic_login_link_invalid", status.HTTP_401_UNAUTHORIZED)

    await assert_employee_active(db, user)

    # Everything that can refuse the password runs before the link is
    # burnt: a refusal after it would leave no link and no password.
    password_hash = None
    if user.first_login_at is None:
        if new_password is None:
            raise AppError("magic_login_password_required", status.HTTP_409_CONFLICT)
        # Refuses a password over bcrypt's 72 bytes.
        password_hash = hash_password(new_password)

    # Replay guard now — at this point any failure means the JWT was
    # genuinely valid and the user was reachable, so burning the JTI
    # is the correct decision.
    await _consume_magic_jti(jti)

    # After the guard: a replayed link must not set a password. Committed
    # with the first-login stamp below. The version moves as on a reset,
    # so a reset link issued before this entry no longer works.
    if password_hash is not None:
        user.password_hash = password_hash
        user.token_version += 1

    await _stamp_first_login(db, user)

    tokens = _make_tokens(user)
    return {"user": _user_to_dict(user), **tokens, "token_type": "bearer"}


async def _consume_magic_jti(jti: str) -> None:
    """One-time JTI guard backed by Redis ``SET NX EX``.

    Falls *closed* on Redis errors — see the handler below for why. The
    docstring claimed the opposite until HRP-596: the fail-open wording
    survived the review fix (P3-46) that inverted the behaviour, so the
    two halves of this function had been contradicting each other since.
    The replay window is the JTI TTL — pinned to the JWT TTL so a deploy
    that later raises the JWT lifetime can't open a replay window beyond
    it.
    """
    from app.config import settings
    from app.core.redis import redis_client

    ttl_seconds = max(1, settings.magic_login_token_ttl_hours * 3600)
    try:
        # Inside the ``try``: ``from_url`` raises synchronously on a
        # malformed URL, and that has to reach the fail-closed branch
        # below like any other Redis failure.
        async with redis_client() as client:
            ok = await client.set(
                f"magic-login:used:{jti}",
                "1",
                nx=True,
                ex=ttl_seconds,
            )
        if not ok:
            raise AppError(
                "magic_login_link_already_used", status.HTTP_401_UNAUTHORIZED
            )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        # Fail CLOSED (review P3-46): the replay guard is the only thing
        # stopping a captured one-time link from minting multiple sessions,
        # so a Redis outage must block sign-in, not wave it through. Redis
        # outages are rare and transient; the user can retry or use password
        # login. Previously this fell open.
        logger.exception("magic-login: redis unavailable, refusing jti=%s", jti)
        raise AppError(
            "sign_in_temporarily_unavailable", status.HTTP_503_SERVICE_UNAVAILABLE
        ) from None


async def _get_tenant_info(db: AsyncSession, user: User) -> dict[str, Any]:
    """Build tenant info dict for a user (includes tenant name/slug and user roles)."""
    tenant = await db.get(Tenant, user.tenant_id)
    return {
        "id": user.tenant_id,
        "name": tenant.name if tenant else "Unknown",
        "slug": tenant.slug if tenant else "",
        "roles": [r.code for r in user.roles],
    }


async def _stamp_first_login(db: AsyncSession, user: User) -> None:
    """HRP-246: stamp ``users.first_login_at`` on the first successful login.

    Called from every successful login path (single-tenant `login`,
    multi-tenant `select_tenant`, and the impersonation entry point
    below) and, since HRP-806, from every other path that hands out a
    session (`verify_email`, `accept_invitation`, `dev_auto_register`).
    Idempotent — once set, the timestamp never moves.
    """
    if user.first_login_at is not None:
        return
    user.first_login_at = datetime.now(UTC)
    await db.commit()


async def login(db: AsyncSession, email: str, password: str) -> dict[str, Any]:
    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.email == email)
    )
    users = list(result.scalars().all())
    if not users:
        raise AppError("invalid_email_or_password", status.HTTP_401_UNAUTHORIZED)

    # Verify password against all user records with this email
    valid_users = [u for u in users if verify_password(password, u.password_hash)]
    if not valid_users:
        raise AppError("invalid_email_or_password", status.HTTP_401_UNAUTHORIZED)

    # Filter to active, verified users
    active_users = [u for u in valid_users if u.is_active and u.email_verified_at]

    # If all valid users are inactive/unverified, give appropriate error
    if not active_users:
        # Check if any are just unverified
        unverified = [u for u in valid_users if u.is_active and not u.email_verified_at]
        if unverified:
            raise AppError("email_not_verified_check_inbox", status.HTTP_403_FORBIDDEN)
        raise AppError("account_deactivated", status.HTTP_403_FORBIDDEN)

    # Single tenant — return tokens directly (preserves existing behavior)
    if len(active_users) == 1:
        user = active_users[0]
        await assert_employee_active(db, user)
        await _stamp_first_login(db, user)
        tokens = _make_tokens(user)
        role_codes = [r.code for r in user.roles]
        response: dict[str, Any] = {**tokens, "token_type": "bearer"}
        # Enterprise adds the post-login redirect for platform-level roles.
        response.update(rbac_hooks.login_response_extras(role_codes))
        return response

    # Multiple tenants — require tenant selection
    tenants = []
    for u in active_users:
        tenants.append(await _get_tenant_info(db, u))

    return {
        "requires_tenant_selection": True,
        "tenants": tenants,
    }


async def select_tenant(
    db: AsyncSession, email: str, password: str, tenant_id: uuid.UUID
) -> dict[str, str]:
    """Complete login for a specific tenant after tenant selection."""
    result = await db.execute(
        select(User)
        .options(selectinload(User.roles))
        .where(User.email == email, User.tenant_id == tenant_id)
    )
    user = result.scalar_one_or_none()
    if not user or not verify_password(password, user.password_hash):
        raise AppError("invalid_credentials", status.HTTP_401_UNAUTHORIZED)
    if not user.is_active:
        raise AppError("account_deactivated", status.HTTP_403_FORBIDDEN)
    if not user.email_verified_at:
        raise AppError("email_not_verified", status.HTTP_403_FORBIDDEN)
    await assert_employee_active(db, user)
    await _stamp_first_login(db, user)

    tokens = _make_tokens(user)
    role_codes = [r.code for r in user.roles]
    result_dict: dict[str, Any] = {**tokens, "token_type": "bearer"}
    # Enterprise adds the post-login redirect for platform-level roles.
    result_dict.update(rbac_hooks.login_response_extras(role_codes))
    return result_dict


async def switch_tenant(
    db: AsyncSession,
    current_user_id: uuid.UUID,
    current_email: str,
    target_tenant_id: uuid.UUID,
) -> dict[str, str]:
    """Switch to a different tenant without re-entering password."""
    result = await db.execute(
        select(User)
        .options(selectinload(User.roles))
        .where(User.email == current_email, User.tenant_id == target_tenant_id)
    )
    target_user = result.scalar_one_or_none()
    if not target_user:
        raise AppError("no_account_in_target_tenant", status.HTTP_404_NOT_FOUND)
    if not target_user.is_active:
        raise AppError(
            "account_deactivated_in_target_tenant", status.HTTP_403_FORBIDDEN
        )
    await assert_employee_active(db, target_user)
    await _stamp_first_login(db, target_user)

    tokens = _make_tokens(target_user)
    return {**tokens, "token_type": "bearer"}


async def list_user_tenants(db: AsyncSession, email: str) -> list[dict[str, Any]]:
    """List all tenants where a user with this email has an active, verified account."""
    result = await db.execute(
        select(User)
        .options(selectinload(User.roles))
        .where(User.email == email, User.is_active == True)  # noqa: E712
    )
    users = list(result.scalars().all())
    tenants = []
    for u in users:
        if u.email_verified_at:
            tenants.append(await _get_tenant_info(db, u))
    return tenants


async def refresh_tokens(
    db: AsyncSession, user_id: uuid.UUID, token_version: int = 0
) -> dict[str, str]:
    user = await db.get(User, user_id)
    if not user or not user.is_active:
        raise AppError("invalid_refresh_token", status.HTTP_401_UNAUTHORIZED)
    # Reject a refresh token from before the user's current epoch — i.e. one
    # minted before a password change/reset (review P1-12).
    if token_version != user.token_version:
        raise AppError("invalid_refresh_token", status.HTTP_401_UNAUTHORIZED)
    await assert_employee_active(db, user)

    tokens = _make_tokens(user)
    return {**tokens, "token_type": "bearer"}


async def get_me(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AppError("user_not_found", status.HTTP_404_NOT_FOUND)
    avatar_url = await _resolve_file_url(db, user.avatar_file_id)
    payload = _user_to_dict(user, avatar_url)

    # HRP-710: the answer, not the inputs to it. The SPA used to re-derive
    # "may I see a position's grade and specialization" from the role list
    # plus ``tenant_directory_show_grades`` below — a copy of
    # ``GRADE_ROLE_CODES`` that had to be kept in step by hand. Computed
    # outside the tenant branch: the predicate short-circuits on the role
    # set before it ever looks the tenant up, so a payload built without a
    # tenant row still answers for the roles that carry the pair.
    payload["can_view_job_profile"] = await can_see_position_grades(db, user)

    # HRP-820: every section the caller opens and how far; hidden and
    # ``none`` are absent. Imported here - auth sits under every module.
    from app.core.sections import levels_for
    from app.modules.bot_skills import access as bot_skills_access

    levels = await levels_for(db, user)
    # HRP-1360: narrowed here, not in ``levels_for``: core takes on no new
    # feature module.
    levels["bot-skills"] = await bot_skills_access.section_level(db, user, levels["bot-skills"])
    payload["sections"] = {code: level for code, level in levels.items() if level != "none"}

    # Demo-session metadata so the SPA can render <DemoBanner/> without
    # a second /tenant lookup. Cheap: tenant id is on the user already.
    tenant = await db.get(Tenant, user.tenant_id)
    if tenant is not None:
        payload["tenant_is_demo"] = bool(getattr(tenant, "is_demo", False))
        payload["tenant_expires_at"] = getattr(tenant, "expires_at", None)
        payload["tenant_default_locale"] = tenant.default_locale
        payload["tenant_region"] = tenant.region
        payload["tenant_directory_show_grades"] = bool(tenant.directory_show_grades)
        # HRP-808: branding the platform admin set for this tenant. The logo
        # is only signed when the sidebar will actually show it; the name
        # stands in without a logo (/auth/tenants lists verified accounts
        # only, so it may lack the current tenant).
        payload["tenant_name"] = tenant.name
        payload["tenant_hide_platform_logo"] = tenant.hide_platform_logo
        payload["tenant_hide_app_version"] = tenant.hide_app_version
        payload["tenant_logo_url"] = (
            await _resolve_file_url(db, tenant.logo_file_id)
            if tenant.hide_platform_logo
            else None
        )
        payload["tenant_brand_theme"] = tenant.brand_theme
        payload["tenant_brand_accent_color"] = tenant.brand_accent_color
        if payload["tenant_is_demo"]:
            # HRP-676: the "View as" switcher reads the active persona from
            # here. It used to re-derive it from the email domain in the SPA,
            # which silently broke the switch on any change to the demo email
            # scheme — and a wrong persona reads as a dead button.
            payload["demo_persona"] = demo_persona_for_email(user.email)
    return payload


async def update_profile(
    db: AsyncSession, user_id: uuid.UUID, data: UserUpdate
) -> dict[str, Any]:
    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AppError("user_not_found", status.HTTP_404_NOT_FOUND)

    # Explicit allowlist — never iterate model_dump() onto the User row.
    # Privileged fields (status, role_code, is_active, email, tenant_id, id)
    # cannot be reached from this endpoint: schema rejects them via extra='forbid'
    # and only the names below are written here.
    payload = data.model_dump(exclude_unset=True)
    if "first_name" in payload:
        user.first_name = payload["first_name"]
    if "last_name" in payload:
        user.last_name = payload["last_name"]
    if "language" in payload:
        from app.config import settings

        language = payload["language"]
        if language is not None:
            language = language.strip().lower()
            if language not in settings.available_locales_list:
                raise AppError("unsupported_language", status.HTTP_400_BAD_REQUEST)
        user.language = language
    await db.commit()
    await db.refresh(user)

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user.id)
    )
    user = result.scalar_one()
    avatar_url = await _resolve_file_url(db, user.avatar_file_id)
    return _user_to_dict(user, avatar_url)


async def upload_avatar(
    db: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID, file: Any
) -> dict[str, Any]:
    """Upload user avatar via storage service, update user record."""
    from app.modules.storage import service as storage_service

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AppError("user_not_found", status.HTTP_404_NOT_FOUND)

    # Delete old avatar if exists
    if user.avatar_file_id:
        with contextlib.suppress(HTTPException):
            await storage_service.delete(db, tenant_id, user.avatar_file_id)

    # Upload new avatar
    file_data = await storage_service.upload(
        db, tenant_id, user_id, file, entity_type="avatar", entity_id=user_id
    )

    # Update user record
    user.avatar_file_id = file_data["id"]
    await db.commit()
    await db.refresh(user)

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user.id)
    )
    user = result.scalar_one()
    return _user_to_dict(user, file_data.get("url"))


async def remove_avatar(
    db: AsyncSession, user_id: uuid.UUID, tenant_id: uuid.UUID
) -> dict[str, Any]:
    """Remove user avatar."""
    from app.modules.storage import service as storage_service

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    if not user:
        raise AppError("user_not_found", status.HTTP_404_NOT_FOUND)
    if not user.avatar_file_id:
        raise AppError("no_avatar_to_remove", status.HTTP_400_BAD_REQUEST)

    with contextlib.suppress(HTTPException):
        await storage_service.delete(db, tenant_id, user.avatar_file_id)

    user.avatar_file_id = None
    await db.commit()
    await db.refresh(user)

    result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user.id)
    )
    return _user_to_dict(result.scalar_one())


async def change_password(
    db: AsyncSession, user_id: uuid.UUID, data: ChangePasswordRequest
) -> None:
    user = await db.get(User, user_id)
    if not user:
        raise AppError("user_not_found", status.HTTP_404_NOT_FOUND)

    if not verify_password(data.current_password, user.password_hash):
        raise AppError("current_password_incorrect", status.HTTP_400_BAD_REQUEST)

    user.password_hash = hash_password(data.new_password)
    # Revoke every previously-issued access/refresh token (review P1-12).
    user.token_version += 1
    await db.commit()


async def request_password_reset(
    db: AsyncSession, email: str, *, request_locale: str | None = None
) -> tuple[str, str] | None:
    """Generate a password reset token.

    Returns ``(token, locale)`` — the recipient's locale is resolved here
    because the caller must not look the user up a second time: the
    endpoint answers identically for unknown addresses, so any extra work
    keyed on "was the email found" belongs behind this same guard
    (i18n F4). Returns ``None`` if the email is not registered.

    ``request_locale`` (HRP-513) is the requester's resolved interface
    locale, used only when the account itself states no preference.

    HRP-815: an address can hold an account in several tenants. The inbox
    is the same for all of them, so one link sets the password on every
    one, and login then asks which tenant to open. The link pins each
    account to its version, so it works once per account.
    """
    users = (
        await db.scalars(
            select(User)
            .where(User.email == email, _OUTSIDE_DEMO)
            .order_by(User.created_at)
        )
    ).all()
    if not users:
        return None  # Don't reveal if email exists
    user = users[0]

    # Use a short-lived JWT as reset token (15 min)
    tenant = await db.get(Tenant, user.tenant_id)
    locale = resolve_locale(
        user_language=user.language,
        tenant_default=tenant.default_locale if tenant else None,
        accept_language=request_locale,
    )
    token = create_reset_token(
        str(user.id),
        user.token_version,
        accounts={str(u.id): u.token_version for u in users},
    )
    return token, locale


async def reset_password(db: AsyncSession, token: str, new_password: str) -> None:
    from jwt import PyJWTError as JWTError

    from app.core.security import decode_token

    try:
        payload = decode_token(token)
        if payload.get("type") != "reset":
            raise AppError("invalid_reset_token", status.HTTP_400_BAD_REQUEST)
        # HRP-815: forgot-password pins every account of the address; a
        # set-password link from an import, only its own.
        versions = payload.get("accounts") or {payload.get("sub"): payload.get("ver")}
    except JWTError:
        raise AppError("invalid_or_expired_reset_token", status.HTTP_400_BAD_REQUEST)

    # Locked, in id order: two requests racing with the same token would both
    # pass the version check below and both set a password.
    found = (
        await db.execute(
            select(User)
            .where(User.id.in_([uuid.UUID(user_id) for user_id in versions]))
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    if not found:
        raise AppError("invalid_reset_token", status.HTTP_400_BAD_REQUEST)
    # An account whose version moved on already used the link, or got a newer
    # one (HRP-806) — say another tenant's admin re-sent its set-password
    # link. It drops out; the address's other accounts still reset.
    accounts = [a for a in found if versions[str(a.id)] == a.token_version]
    if not accounts:
        raise AppError("invalid_or_expired_reset_token", status.HTTP_400_BAD_REQUEST)
    password_hash = hash_password(new_password)
    for account in accounts:
        account.password_hash = password_hash
        # The link arrived in this inbox, which proves the address — an
        # imported account is created unverified and could not sign in
        # otherwise.
        if account.email_verified_at is None:
            account.email_verified_at = datetime.now(UTC)
        # Revoke every previously-issued access/refresh token (review P1-12).
        account.token_version += 1
    await db.commit()


# --- Set-password link (HRP-806) ---

SET_PASSWORD_LINK_EXPIRE_DAYS = 7


def can_send_set_password_link(user: User, employee_status: str) -> bool:
    """An account created on someone's behalf and still unverified.

    The marker is an unverified email, not ``first_login_at``: that column
    was never backfilled (HRP-246), so long-standing users read as "never
    signed in", and resending bumps ``token_version`` — it would log them
    out. Import creates accounts unverified; the link verifies them.

    Never a blocked employee (they could not sign in anyway) and never the
    demo cast: a demo sandbox emails only people its visitor added.
    """
    return (
        user.is_active
        and user.email_verified_at is None
        and employee_status not in BLOCKED_EMPLOYEE_STATUSES
        and not is_demo_cast_email(user.email)
    )


def send_set_password_link(
    user_id: uuid.UUID, email: str, first_name: str, token_version: int, locale: str
) -> bool:
    """Email a link to set the account's password; ``False`` if it did not go out.

    Takes plain values so the import task can send after its session is
    gone. The link is a reset token pinned to ``token_version``: setting the
    password voids it, and so does a newer link once the caller bumps the
    version.
    """
    token = create_reset_token(
        str(user_id),
        token_version,
        ttl=timedelta(days=SET_PASSWORD_LINK_EXPIRE_DAYS),
    )
    if not email_provider_configured():
        # Only when no email could ever go out: a provider that failed is
        # retried from the card, and its link may be superseded.
        _log_link_for_operator(
            "SET PASSWORD LINK",
            f"No email provider is configured, so {email} got no email.\n"
            "Open this link to set the password:",
            f"/reset-password?token={token}",
        )
        return False
    return send_account_created_email(
        email, first_name, token, SET_PASSWORD_LINK_EXPIRE_DAYS, locale=locale
    )


async def resend_set_password_link(
    db: AsyncSession, tenant_id: uuid.UUID, employee_id: uuid.UUID
) -> None:
    from app.modules.employee.models import Employee

    emp = await db.get(Employee, employee_id)
    if not emp or emp.tenant_id != tenant_id:
        raise AppError("employee_not_found", status.HTTP_404_NOT_FOUND)
    # Locked like reset_password: a resend racing the person setting their
    # password must not mail out a link pinned to the version that wins.
    user = (
        await db.execute(
            select(User)
            .where(User.id == emp.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    # A demo emails its visitor's first few imports once and never again:
    # every new sandbox is a new admin, so no per-user throttle holds.
    if (
        user is None
        or not can_send_set_password_link(user, emp.status)
        or await is_demo_tenant(db, tenant_id)
    ):
        raise AppError("set_password_link_unavailable", status.HTTP_409_CONFLICT)

    locale = await _tenant_locale(db, tenant_id)
    if not email_provider_configured():
        # Nothing can be sent; a self-hosted operator gets the current link
        # in the log instead, and it keeps working.
        send_set_password_link(
            user.id, user.email, user.first_name, user.token_version, locale
        )
        raise AppError(
            "set_password_link_email_not_configured", status.HTTP_409_CONFLICT
        )

    user.token_version += 1  # voids the link sent before
    # Off the event loop. The row lock is held through the send, bounded by
    # the provider's timeout: only this account's own reset waits on it.
    if not await asyncio.to_thread(
        send_set_password_link,
        user.id,
        user.email,
        user.first_name,
        user.token_version,
        locale,
    ):
        await db.rollback()  # a failed delivery keeps the previous link valid
        raise AppError(
            "set_password_link_not_sent", status.HTTP_503_SERVICE_UNAVAILABLE
        )
    await db.commit()


# --- Roles ---


async def list_roles(db: AsyncSession, tenant_id: uuid.UUID) -> list[tuple[Role, int]]:
    """Roles visible to the tenant, each paired with its holder count.

    HRP-634: ``user_roles`` carries no tenant column, so the tenant filter
    lives on the user side. Counting here rather than off ``/employees``
    matters: ``GET /employees?role=employee`` means "holds only the
    baseline", which is not the same question.

    HRP-642: deliberately *not* filtered by ``User.is_active``. The count
    is a link into the employee list, and that list has no notion of
    account activity — a counter that quietly applied one would send the
    reader to a different number than it showed. Employment status lives
    on ``Employee.status`` and is a separate axis the list does filter.
    """
    result = await db.execute(
        select(Role).where(or_(Role.tenant_id == tenant_id, Role.is_system == True))  # noqa: E712
    )
    roles = list(result.scalars().all())
    rows = await db.execute(
        select(user_roles.c.role_id, func.count())
        .join(User, User.id == user_roles.c.user_id)
        .where(User.tenant_id == tenant_id)
        .group_by(user_roles.c.role_id)
    )
    counts: dict[uuid.UUID, int] = {row[0]: row[1] for row in rows}
    return [(role, counts.get(role.id, 0)) for role in roles]


async def create_role(db: AsyncSession, tenant_id: uuid.UUID, data: RoleCreate) -> Role:
    existing = await db.execute(select(Role).where(Role.code == data.code))
    if existing.scalar_one_or_none():
        raise AppError("role_code_already_exists", status.HTTP_409_CONFLICT)

    role = Role(tenant_id=tenant_id, **data.model_dump())
    db.add(role)
    await db.commit()
    await db.refresh(role)
    return role


async def update_role(
    db: AsyncSession, tenant_id: uuid.UUID, role_id: uuid.UUID, data: RoleUpdate
) -> Role:
    role = await db.get(Role, role_id)
    if not role:
        raise AppError("role_not_found", status.HTTP_404_NOT_FOUND)
    if role.is_system:
        raise AppError("cannot_modify_system_roles", status.HTTP_403_FORBIDDEN)
    if role.tenant_id != tenant_id:
        raise AppError("role_not_found", status.HTTP_404_NOT_FOUND)

    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(role, field, value)
    await db.commit()
    await db.refresh(role)
    return role


async def delete_role(
    db: AsyncSession, tenant_id: uuid.UUID, role_id: uuid.UUID
) -> None:
    role = await db.get(Role, role_id)
    if not role:
        raise AppError("role_not_found", status.HTTP_404_NOT_FOUND)
    if role.is_system:
        raise AppError("cannot_delete_system_roles", status.HTTP_403_FORBIDDEN)
    if role.tenant_id != tenant_id:
        raise AppError("role_not_found", status.HTTP_404_NOT_FOUND)

    await db.delete(role)
    await db.commit()


# --- Invitations (GF3) ---


INVITATION_EXPIRE_DAYS = 7


# Per-tier inviter permissions. Managers can only invite employees;
# admin invites any tier, hr everything below admin (HRP-618 — granting
# admin was an escalation without a reason). Enterprise merges extra
# tiers (e.g. the platform-admin tier) via the rbac_hooks seam.
#
# Mirrored by ``INVITE_ALLOWED`` in the invitations page; the shapes are
# pinned together by frontend/src/__tests__/invite-tiers-parity.test.ts.
_INVITE_ALLOWED: dict[str, frozenset[str]] = {
    "admin": frozenset(
        {"admin", "hr", "manager", "recruiter", "hiring_manager", "employee"}
    ),
    "hr": frozenset({"hr", "manager", "recruiter", "hiring_manager", "employee"}),
    "manager": frozenset({"employee"}),
}


def _allowed_invite_roles(inviter_role_codes: list[str]) -> frozenset[str]:
    tiers = {**_INVITE_ALLOWED, **rbac_hooks.extra_invite_tiers()}
    # HRP-831: the matrix may open the section to a role the table has no
    # row for; it then invites what a manager invites - employees only.
    # Mirrored by ``allowedInviteRoles`` on the invitations page.
    allowed: set[str] = {"employee"}
    for code in inviter_role_codes:
        allowed |= tiers.get(code, frozenset())
    return frozenset(allowed)


def _assert_role_within_inviter(
    inviter_role_codes: list[str], requested_role_code: str
) -> None:
    if requested_role_code not in _allowed_invite_roles(inviter_role_codes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"error_code": "role_above_inviter"},
        )


async def _validate_invitation_scope(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    division_id: uuid.UUID | None,
    position_id: uuid.UUID | None,
) -> None:
    if division_id is not None:
        division = await db.get(Division, division_id)
        if division is None or division.tenant_id != tenant_id:
            raise AppError("division_not_found", status.HTTP_400_BAD_REQUEST)
    if position_id is not None:
        position = await db.get(Position, position_id)
        if position is None or position.tenant_id != tenant_id:
            raise AppError("position_not_found", status.HTTP_400_BAD_REQUEST)


# HRP-813: a demo sandbox invites only this many people per session. The
# visitor is anonymous and picks the addresses, and every new sandbox is a new
# admin, so no per-user throttle holds. Mirrored in the invitations page hint
# (demo-email-limit-parity.test.ts).
DEMO_INVITATION_LIMIT = 5


async def _refuse_demo_invitation_resend(
    db: AsyncSession, tenant_id: uuid.UUID
) -> None:
    """A demo invitation is emailed once: resending would mail it past the limit."""
    if await is_demo_tenant(db, tenant_id):
        raise AppError("demo_invitation_resend_unavailable", status.HTTP_409_CONFLICT)


async def _load_invitation(db: AsyncSession, invitation_id: uuid.UUID) -> Invitation:
    result = await db.execute(
        select(Invitation)
        .options(
            selectinload(Invitation.inviter),
            selectinload(Invitation.position),
            selectinload(Invitation.division),
        )
        .where(Invitation.id == invitation_id)
    )
    return result.scalar_one()


def _invitation_to_read(inv: Invitation) -> dict[str, Any]:
    return {
        "id": inv.id,
        "email": inv.email,
        "name": inv.name,
        "role_code": inv.role_code,
        "invited_by": inv.invited_by,
        "inviter_name": (
            f"{inv.inviter.first_name} {inv.inviter.last_name}" if inv.inviter else None
        ),
        "division_id": inv.division_id,
        "division_name": inv.division.name if inv.division else None,
        "position_id": inv.position_id,
        "position_title": inv.position.title if inv.position else None,
        "status": inv.status,
        "expires_at": inv.expires_at,
        "accepted_at": inv.accepted_at,
        "created_at": inv.created_at,
    }


async def create_invitation(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    inviter_id: uuid.UUID,
    data: InvitationCreate,
    *,
    inviter_role_codes: list[str] | None = None,
) -> dict[str, Any]:
    if inviter_role_codes is None:
        inviter = await db.execute(
            select(User).options(selectinload(User.roles)).where(User.id == inviter_id)
        )
        inviter_user = inviter.scalar_one_or_none()
        inviter_role_codes = (
            [r.code for r in inviter_user.roles] if inviter_user else []
        )

    # Validate role_code exists first — unknown roles surface as 400, while
    # known-but-disallowed surface as 403 role_above_inviter.
    role = await db.execute(
        select(Role).where(
            Role.code == data.role_code,
            or_(Role.tenant_id == tenant_id, Role.is_system == True),  # noqa: E712
        )
    )
    if not role.scalar_one_or_none():
        raise AppError(
            "role_code_not_found",
            status.HTTP_400_BAD_REQUEST,
            role_code=data.role_code,
        )

    _assert_role_within_inviter(inviter_role_codes, data.role_code)

    # HRP-195: manager invitations must carry a division — the accept flow
    # installs the new user as that division's manager; without it the
    # invitation is meaningless (UI already blocks; this guard closes the
    # direct API path).
    if data.role_code == "manager" and data.division_id is None:
        raise AppError(
            "manager_invitation_requires_division",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )

    # Check that email is not already an active user in this tenant.
    # HRP-1035: a deactivated account — a deleted employee's — does not
    # block a new invitation: accepting it is the re-hire path that
    # reactivates the account under a fresh password.
    existing_user = (
        await db.execute(
            select(User).where(User.email == data.email, User.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if existing_user is not None and existing_user.is_active:
        raise AppError("user_email_already_exists", status.HTTP_409_CONFLICT)

    # Check no pending invitation for same email in this tenant
    existing_inv = await db.execute(
        select(Invitation).where(
            Invitation.email == data.email,
            Invitation.tenant_id == tenant_id,
            Invitation.status == "pending",
        )
    )
    if existing_inv.scalar_one_or_none():
        raise AppError("pending_invitation_already_exists", status.HTTP_409_CONFLICT)

    await _validate_invitation_scope(db, tenant_id, data.division_id, data.position_id)

    if await is_demo_tenant(db, tenant_id):
        # Held until this invitation commits, so parallel requests and a bulk
        # batch count each other's rows. Revoked invitations still count.
        await db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(f"demo-invitations:{tenant_id}")
                )
            )
        )
        invited = (
            await db.execute(
                select(func.count(Invitation.id)).where(
                    Invitation.tenant_id == tenant_id
                )
            )
        ).scalar_one()
        if invited >= DEMO_INVITATION_LIMIT:
            raise AppError(
                "demo_invitation_limit_reached",
                status.HTTP_429_TOO_MANY_REQUESTS,
                limit=DEMO_INVITATION_LIMIT,
            )

    token = secrets.token_urlsafe(32)
    inv = Invitation(
        email=data.email,
        name=data.name,
        token=token,
        role_code=data.role_code,
        invited_by=inviter_id,
        division_id=data.division_id,
        position_id=data.position_id,
        tenant_id=tenant_id,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(days=INVITATION_EXPIRE_DAYS),
    )
    db.add(inv)
    await db.commit()

    # Reload with relationships so the response carries division/position/inviter
    inv = await _load_invitation(db, inv.id)

    # Send invitation email (best-effort, don't fail the request).
    # HRP-301: demo tenants are allowed to dispatch invitations so a
    # prospective HR admin can walk through the full onboarding loop
    # during their evaluation. Bounded by DEMO_INVITATION_LIMIT per session
    # (HRP-813, checked above); not a free email blast surface.
    with contextlib.suppress(Exception):
        send_invitation_email(
            data.email,
            data.name,
            token,
            INVITATION_EXPIRE_DAYS,
            tenant_id=tenant_id,
            locale=await _tenant_locale(db, tenant_id),
        )

    return _invitation_to_read(inv)


async def list_invitations(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skip: int = 0,
    limit: int = 50,
    status_filter: str | None = None,
    division_ids: list[uuid.UUID] | None = None,
) -> tuple[list[dict], int]:
    query = (
        select(Invitation)
        .options(
            selectinload(Invitation.inviter),
            selectinload(Invitation.position),
            selectinload(Invitation.division),
        )
        .where(Invitation.tenant_id == tenant_id)
    )
    count_query = select(func.count(Invitation.id)).where(
        Invitation.tenant_id == tenant_id
    )
    if division_ids is not None:
        # HRP-831: below the admin level the registry is the caller's
        # subtree; an invitation with no division is nobody's there.
        query = query.where(Invitation.division_id.in_(division_ids))
        count_query = count_query.where(Invitation.division_id.in_(division_ids))

    if status_filter:
        query = query.where(Invitation.status == status_filter)
        count_query = count_query.where(Invitation.status == status_filter)

    total = (await db.execute(count_query)).scalar() or 0
    result = await db.execute(
        query.order_by(Invitation.created_at.desc()).offset(skip).limit(limit)
    )
    return [_invitation_to_read(i) for i in result.scalars().all()], total


async def cancel_invitation(
    db: AsyncSession, tenant_id: uuid.UUID, invitation_id: uuid.UUID
) -> dict[str, Any]:
    inv = await db.get(Invitation, invitation_id)
    if not inv or inv.tenant_id != tenant_id:
        raise AppError("invitation_not_found", status.HTTP_404_NOT_FOUND)
    if inv.status != "pending":
        raise AppError(
            "only_pending_invitations_can_be_cancelled", status.HTTP_400_BAD_REQUEST
        )

    inv.status = "cancelled"
    await db.commit()
    inv = await _load_invitation(db, inv.id)
    return _invitation_to_read(inv)


async def resend_invitation(
    db: AsyncSession, tenant_id: uuid.UUID, invitation_id: uuid.UUID
) -> dict[str, Any]:
    inv = await db.get(Invitation, invitation_id)
    if not inv or inv.tenant_id != tenant_id:
        raise AppError("invitation_not_found", status.HTTP_404_NOT_FOUND)
    if inv.status != "pending":
        raise AppError(
            "only_pending_invitations_can_be_resent", status.HTTP_400_BAD_REQUEST
        )
    await _refuse_demo_invitation_resend(db, tenant_id)

    # Extend expiry
    inv.expires_at = datetime.now(UTC) + timedelta(days=INVITATION_EXPIRE_DAYS)
    await db.commit()
    inv = await _load_invitation(db, inv.id)

    # HRP-301: see create_invitation — demo tenants ship invitations.
    with contextlib.suppress(Exception):
        send_invitation_reminder_email(
            inv.email,
            inv.name,
            inv.token,
            INVITATION_EXPIRE_DAYS,
            tenant_id=tenant_id,
            locale=await _tenant_locale(db, tenant_id),
        )

    return _invitation_to_read(inv)


async def update_invitation(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    invitation_id: uuid.UUID,
    data: InvitationUpdate,
    *,
    role_codes: list[str],
) -> dict[str, Any]:
    inv = await db.get(Invitation, invitation_id)
    if not inv or inv.tenant_id != tenant_id:
        raise AppError("invitation_not_found", status.HTTP_404_NOT_FOUND)
    if inv.status != "pending":
        raise AppError(
            "only_pending_invitations_can_be_edited", status.HTTP_409_CONFLICT
        )

    payload = data.model_dump(exclude_unset=True)

    is_admin = bool(set(role_codes) & rbac_hooks.admin_equivalent_codes())
    if "role_code" in payload and not is_admin:
        raise AppError(
            "only_admins_can_change_invitation_role", status.HTTP_403_FORBIDDEN
        )

    if "role_code" in payload:
        new_role_code = payload["role_code"]
        role = await db.execute(
            select(Role).where(
                Role.code == new_role_code,
                or_(Role.tenant_id == tenant_id, Role.is_system == True),  # noqa: E712
            )
        )
        if not role.scalar_one_or_none():
            raise AppError(
                "role_code_not_found",
                status.HTTP_400_BAD_REQUEST,
                role_code=new_role_code,
            )
        _assert_role_within_inviter(role_codes, new_role_code)
        inv.role_code = new_role_code

    if "division_id" in payload or "position_id" in payload:
        await _validate_invitation_scope(
            db,
            tenant_id,
            payload.get("division_id") if "division_id" in payload else None,
            payload.get("position_id") if "position_id" in payload else None,
        )

    if "division_id" in payload:
        inv.division_id = payload["division_id"]
    if "position_id" in payload:
        inv.position_id = payload["position_id"]

    await db.commit()
    inv = await _load_invitation(db, inv.id)
    return _invitation_to_read(inv)


async def update_invitation_email(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    invitation_id: uuid.UUID,
    data: InvitationEmailUpdate,
    *,
    changed_by_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    inv = await db.get(Invitation, invitation_id)
    if not inv or inv.tenant_id != tenant_id:
        raise AppError("invitation_not_found", status.HTTP_404_NOT_FOUND)
    if inv.status != "pending":
        raise AppError(
            "only_pending_invitations_can_be_edited", status.HTTP_409_CONFLICT
        )
    # Sends the invitation again, to whichever address the visitor types.
    await _refuse_demo_invitation_resend(db, tenant_id)

    new_email = data.email
    old_email = inv.email
    if new_email != inv.email:
        existing_user = await db.execute(
            select(User).where(User.email == new_email, User.tenant_id == tenant_id)
        )
        if existing_user.scalar_one_or_none():
            raise AppError("user_email_already_exists", status.HTTP_409_CONFLICT)

        existing_inv = await db.execute(
            select(Invitation).where(
                Invitation.email == new_email,
                Invitation.tenant_id == tenant_id,
                Invitation.status == "pending",
                Invitation.id != invitation_id,
            )
        )
        if existing_inv.scalar_one_or_none():
            raise AppError(
                "pending_invitation_already_exists", status.HTTP_409_CONFLICT
            )

    inv.email = new_email
    inv.token = secrets.token_urlsafe(32)
    inv.expires_at = datetime.now(UTC) + timedelta(days=INVITATION_EXPIRE_DAYS)
    await db.commit()
    inv = await _load_invitation(db, inv.id)

    if old_email != new_email:
        logger.info(
            "invitation.email_changed",
            extra={
                "event": "invitation.email_changed",
                "invitation_id": str(invitation_id),
                "tenant_id": str(tenant_id),
                "old_email": old_email,
                "new_email": new_email,
                "invited_by": str(inv.invited_by),
                "changed_by": str(changed_by_id) if changed_by_id else None,
            },
        )

    # HRP-301: see create_invitation — demo tenants ship invitations.
    with contextlib.suppress(Exception):
        send_invitation_email(
            inv.email,
            inv.name,
            inv.token,
            INVITATION_EXPIRE_DAYS,
            tenant_id=tenant_id,
            locale=await _tenant_locale(db, tenant_id),
        )

    return _invitation_to_read(inv)


async def get_invitation_preview(db: AsyncSession, token: str) -> dict[str, Any]:
    """Read a pending invitation by its token for the public accept form (HRP-435).

    Read-only on purpose: unlike :func:`accept_invitation` this does not flip a
    lapsed invitation to ``expired``, since a GET must not mutate. The same
    validity errors are raised so the accept page can explain itself before the
    visitor fills anything in.
    """
    result = await db.execute(select(Invitation).where(Invitation.token == token))
    inv = result.scalar_one_or_none()
    if not inv:
        raise AppError("invitation_not_found", status.HTTP_404_NOT_FOUND)
    if inv.status != "pending":
        raise AppError("invitation_no_longer_valid", status.HTTP_400_BAD_REQUEST)
    if inv.expires_at < datetime.now(UTC):
        raise AppError("invitation_has_expired", status.HTTP_400_BAD_REQUEST)
    return {"email": inv.email, "name": inv.name}


async def accept_invitation(
    db: AsyncSession, data: AcceptInvitationRequest
) -> dict[str, Any]:
    # Find invitation by token
    result = await db.execute(select(Invitation).where(Invitation.token == data.token))
    inv = result.scalar_one_or_none()
    if not inv:
        raise AppError("invitation_not_found", status.HTTP_404_NOT_FOUND)
    if inv.status != "pending":
        raise AppError("invitation_no_longer_valid", status.HTTP_400_BAD_REQUEST)
    if inv.expires_at < datetime.now(UTC):
        inv.status = "expired"
        await db.commit()
        raise AppError("invitation_has_expired", status.HTTP_400_BAD_REQUEST)

    # Check email not already taken by an active user in this tenant
    existing = (
        await db.execute(
            select(User).where(
                User.email == inv.email, User.tenant_id == inv.tenant_id
            )
        )
    ).scalar_one_or_none()
    if existing is not None and existing.is_active:
        raise AppError("user_email_already_exists", status.HTTP_409_CONFLICT)

    if existing is not None:
        # HRP-1035: re-hire. Deleting the employee deactivated this account;
        # a fresh invitation to the address brings the person back under the
        # password set here. token_version moved at the delete, so every
        # token from the previous employment stays dead.
        user = existing
        user.is_active = True
        user.password_hash = hash_password(data.password)
        user.first_name = data.first_name
        user.last_name = data.last_name
        user.email_verified_at = datetime.now(UTC)
        # The previous employment's roles do not survive the re-hire: a
        # deleted admin re-invited as employee must come back holding
        # exactly what the invitation grants, not their old authority.
        await db.execute(user_roles.delete().where(user_roles.c.user_id == user.id))
        await db.flush()
    else:
        # Create user (invitation proves email ownership)
        user = User(
            email=inv.email,
            password_hash=hash_password(data.password),
            first_name=data.first_name,
            last_name=data.last_name,
            tenant_id=inv.tenant_id,
            email_verified_at=datetime.now(UTC),
        )
        db.add(user)
        await db.flush()

    # Assign role (a re-hired account starts from a clean slate — see above)
    role_result = await db.execute(
        select(Role).where(
            Role.code == inv.role_code,
            or_(Role.tenant_id == inv.tenant_id, Role.is_system == True),  # noqa: E712
        )
    )
    role = role_result.scalar_one_or_none()
    if role:
        await db.execute(user_roles.insert().values(user_id=user.id, role_id=role.id))
    # HRP-832: every account holds the ``employee`` baseline, an invited
    # manager or hr included.
    await ensure_baseline_employee_role(db, user.id)

    # Create employee card if division or position specified
    emp = None
    if inv.division_id or inv.position_id:
        from app.modules.employee.models import Employee

        position_title = inv.position.title if inv.position else "Employee"
        emp = Employee(
            user_id=user.id,
            tenant_id=inv.tenant_id,
            division_id=inv.division_id,
            position_id=inv.position_id,
            position_title=position_title,
            hire_date=datetime.now(UTC).date(),
        )
        db.add(emp)
        await db.flush()

    # HRP-195: when invited as Manager with a division pre-selected, make
    # the new user the actual Manager of that division. The previous
    # manager (if any) is auto-downgraded via the same path used by the
    # division-edit flow so the role/division graph stays consistent.
    if inv.role_code == "manager" and inv.division_id and emp is not None:
        from app.modules.company.service import (
            _auto_downgrade_to_employee,
            _compute_pending_downgrades,
        )

        division = await db.get(Division, inv.division_id)
        if division and division.tenant_id == inv.tenant_id:
            previous_manager_id = division.manager_id
            division.manager_id = emp.id
            await db.flush()
            if previous_manager_id and previous_manager_id != emp.id:
                entries = await _compute_pending_downgrades(
                    db, inv.tenant_id, [previous_manager_id]
                )
                await _auto_downgrade_to_employee(db, inv.tenant_id, entries)

    # Mark invitation as accepted
    inv.status = "accepted"
    inv.accepted_at = datetime.now(UTC)
    await db.commit()

    # Reload user with roles
    user_result = await db.execute(
        select(User).options(selectinload(User.roles)).where(User.id == user.id)
    )
    user = user_result.scalar_one()
    # HRP-806: accepting hands out a session, so it is the first sign-in —
    # left unstamped, the card offered this user a set-password link.
    await _stamp_first_login(db, user)

    tokens = _make_tokens(user)
    return {
        "user": _user_to_dict(user),
        **tokens,
        "token_type": "bearer",
    }
