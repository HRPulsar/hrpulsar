"""What an AI action does around its model call (HRP-1401).

The call itself is ``llm_client``. Here is what the actions used to copy
from one another: which model and credentials a call dispatches (async and
sync), the retry of a malformed answer and the check that a provider refusal
is final.

Outside ``app/modules/ai`` the credentials are resolved through this module
only - ``test_architecture_guards.py`` holds the list of what is left.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, TypeGuard

from pydantic import BaseModel, ValidationError

from app.core.errors import AppError

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import Session

    from app.modules.ai.providers import GenerationTarget
    from app.modules.ai_settings.models import TenantAISettings

logger = logging.getLogger(__name__)

# No AI provider allowed for the workspace (HRP-1005), or the model gone with
# no replacement (HRP-987). HRP-1424: a breakdown, a competence generation and
# a bot instruction write the code as it is; one added here needs a migration of
# the two session CHECKs and a text in ``generation-errors.ts`` and
# ``ErrorScreen.tsx``.
REFUSAL_CODES = ("ai_no_allowed_processor", "ai_model_unavailable")


def is_refusal(exc: BaseException) -> TypeGuard[AppError]:
    """A refusal with a reason: the reason is the message, a retry fixes
    nothing."""
    return isinstance(exc, AppError) and exc.code in REFUSAL_CODES


async def resolve_credentials(
    db: AsyncSession, tenant_id: uuid.UUID, model: str
) -> GenerationTarget:
    """Credentials for a model the caller has resolved already (HRP-465).

    The last step of :func:`resolve_dispatch` on its own, for an action that
    has work of its own between the model and the call: it records the model
    on its row, answers from a cache, checks for a cancel. ``model`` is what
    ``ai_settings.service.get_effective_model_async`` returned - never
    ``None``: credentials without a catalog-checked model are not offered.
    """
    from app.modules.ai import providers

    return await providers.resolve_generation_target(db, tenant_id, model)


async def resolve_dispatch(
    db: AsyncSession, tenant_id: uuid.UUID
) -> tuple[TenantAISettings, str, GenerationTarget]:
    """``(tenant_settings, model, credentials)`` for one generation call.

    The tenant's settings, the model they resolve to through the catalog
    kill-switch and the processor list (HRP-500, HRP-1005; a model gone with
    no replacement is refused here, HRP-987), and the credentials for that
    model. ``llm_client`` takes all three: credentials without the model
    leave the kill-switch unapplied.
    """
    from app.modules.ai_settings import service as ai_settings_service

    tenant_settings = await ai_settings_service.get_or_default(db, tenant_id)
    model = await ai_settings_service.get_effective_model_async(db, tenant_settings)
    return tenant_settings, model, await resolve_credentials(db, tenant_id, model)


def resolve_dispatch_sync(
    db: Session, tenant_id: uuid.UUID
) -> tuple[GenerationTarget, str | None]:
    """``(credentials, model)`` for a worker holding a synchronous Session.

    Not the rule of :func:`resolve_dispatch`: the recruitment workers do not
    read the tenant's AI settings. The credentials come first, asked with no
    model; the model they carry (a BYOK/local row's, else the platform
    default) is then checked against the catalog kill-switch (HRP-500 review
    #5), which refuses one that is gone with no replacement (HRP-987).
    """
    from app.modules.ai import model_catalog_service, providers

    credentials = providers.resolve_generation_target_sync(db, tenant_id, None)
    model = model_catalog_service.resolve_dispatch_model_sync(db, credentials.model)
    return credentials, model


async def generate_with_retries(
    *,
    user_prompt: str,
    system: str | Sequence[str],
    schema: type[BaseModel],
    tenant_settings: Any,
    max_attempts: int,
    max_tokens: int | None = None,
    credentials: Any = None,
    model: str | None = None,
    **generation: Any,
) -> tuple[BaseModel, str | None]:
    """Returns (model_instance, error_code_or_None). Bounded exponential backoff.

    Distinguishes parse/validation errors (deterministic — no point hammering
    the same prompt) from transient provider errors (worth a delay). After
    the budget it raises ``RuntimeError(error_code)``: ``parse_error`` or
    ``service_error``; a truncated answer raises ``output_truncated`` at once.

    ``max_tokens`` overrides the LLM output budget. HRP-122: tree-shaped
    payloads (whole_base, group, matrix) truncate at the SDK default 8192
    and surface as ``parse_error`` because the partial JSON fails schema
    validation. Callers derive their own budget and forward it here.

    ``system`` as a block list and the sampling parameters in
    ``**generation`` (``temperature``, ``top_p``, ``seed``) go to
    ``llm_client.generate_json`` as they are (HRP-951, HRP-921).
    """
    from app.modules.ai import llm_client

    last_exc: Exception | None = None
    last_code: str | None = None
    generate_kwargs: dict[str, Any] = {
        "system": system,
        "tenant_settings": tenant_settings,
        "schema": schema,
        "credentials": credentials,
        # HRP-500 (review #5): resolved through the catalog by the caller,
        # which holds the session — passing ``credentials`` alone left the
        # kill-switch unapplied on this Celery path while billing already
        # priced the substitute.
        "model": model,
        **generation,
    }
    if max_tokens is not None:
        generate_kwargs["max_tokens"] = max_tokens
    for attempt in range(max_attempts):
        try:
            result = await llm_client.generate_json(user_prompt, **generate_kwargs)
            assert isinstance(result, BaseModel)
            return result, None
        except llm_client.LLMOutputTruncatedError as exc:
            # Truncation is deterministic for a given prompt+budget, and the
            # budget is already at the per-model ceiling — retrying can only
            # burn the same tokens again. Fail fast with a dedicated code so
            # the UI can suggest narrowing the scope instead of "try later".
            raise RuntimeError("output_truncated") from exc
        except (ValidationError, ValueError) as exc:
            last_exc = exc
            last_code = "parse_error"
            logger.warning(
                "compgen LLM parse failed (attempt %d/%d): %s",
                attempt + 1,
                max_attempts,
                exc,
            )
            # A pinned request (HRP-921) would come back malformed the same
            # way: the retry lets the model sample, which is what fixes it.
            for key in ("seed", "temperature", "top_p"):
                generate_kwargs.pop(key, None)
        except Exception as exc:  # provider/network/etc  # noqa: BLE001
            last_exc = exc
            last_code = "service_error"
            logger.warning(
                "compgen LLM call failed (attempt %d/%d): %s",
                attempt + 1,
                max_attempts,
                exc,
            )
            await asyncio.sleep(min(2**attempt, 30))

    raise RuntimeError(last_code or "service_error") from last_exc
