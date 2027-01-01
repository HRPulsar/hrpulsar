"""``app.modules.ai.runtime`` - what an AI action does around its call (HRP-1401).

The retry of a malformed answer keeps its tests in
``test_competence_generation_truncation.py``, which reach it under its old
name.
"""

from __future__ import annotations

import uuid

import pytest
from app.core.errors import AppError
from app.modules.ai import model_catalog_service, providers, runtime
from app.modules.ai_settings import service as ai_settings_service

TENANT = uuid.uuid4()
DB = object()


@pytest.fixture
def steps(monkeypatch) -> list[tuple]:
    """Every step of the two dispatch rules, recorded in the order it ran."""
    seen: list[tuple] = []

    async def get_or_default(db, tenant_id):
        seen.append(("settings", db, tenant_id))
        return "the-settings"

    async def get_effective_model_async(db, tenant_settings):
        seen.append(("model", db, tenant_settings))
        return "model-after-the-catalog"

    async def resolve_generation_target(db, tenant_id, model):
        seen.append(("credentials", db, tenant_id, model))
        return providers.GenerationTarget(provider="anthropic")

    def resolve_generation_target_sync(db, tenant_id, model):
        seen.append(("credentials", db, tenant_id, model))
        return providers.GenerationTarget(provider="openai", model="byok-model")

    def resolve_dispatch_model_sync(db, model):
        seen.append(("catalog", db, model))
        return "model-after-the-catalog"

    monkeypatch.setattr(ai_settings_service, "get_or_default", get_or_default)
    monkeypatch.setattr(
        ai_settings_service, "get_effective_model_async", get_effective_model_async
    )
    monkeypatch.setattr(
        providers, "resolve_generation_target", resolve_generation_target
    )
    monkeypatch.setattr(
        providers, "resolve_generation_target_sync", resolve_generation_target_sync
    )
    monkeypatch.setattr(
        model_catalog_service,
        "resolve_dispatch_model_sync",
        resolve_dispatch_model_sync,
    )
    return seen


@pytest.mark.asyncio
async def test_dispatch_asks_credentials_for_the_model_the_settings_resolve_to(
    steps,
) -> None:
    assert await runtime.resolve_dispatch(DB, TENANT) == (
        "the-settings",
        "model-after-the-catalog",
        providers.GenerationTarget(provider="anthropic"),
    )
    assert steps == [
        ("settings", DB, TENANT),
        ("model", DB, "the-settings"),
        ("credentials", DB, TENANT, "model-after-the-catalog"),
    ]


@pytest.mark.asyncio
async def test_a_model_refused_by_the_catalog_never_reaches_the_credentials(
    steps, monkeypatch
) -> None:
    async def refuse(db, tenant_settings):
        raise AppError("ai_model_unavailable", 409, model="gpt-gone")

    monkeypatch.setattr(ai_settings_service, "get_effective_model_async", refuse)
    with pytest.raises(AppError) as exc:
        await runtime.resolve_dispatch(DB, TENANT)
    assert exc.value.code == "ai_model_unavailable"
    assert steps == [("settings", DB, TENANT)]


@pytest.mark.asyncio
async def test_credentials_alone_are_asked_for_the_model_handed_in(steps) -> None:
    target = await runtime.resolve_credentials(DB, TENANT, "resolved-earlier")
    assert target == providers.GenerationTarget(provider="anthropic")
    assert steps == [("credentials", DB, TENANT, "resolved-earlier")]


def test_the_sync_rule_asks_credentials_first_and_checks_the_model_they_carry(
    steps,
) -> None:
    # Not the async rule: no tenant settings are read, and the credentials
    # are asked with no model.
    assert runtime.resolve_dispatch_sync(DB, TENANT) == (
        providers.GenerationTarget(provider="openai", model="byok-model"),
        "model-after-the-catalog",
    )
    assert steps == [
        ("credentials", DB, TENANT, None),
        ("catalog", DB, "byok-model"),
    ]


@pytest.mark.parametrize(
    ("exc", "refusal"),
    [
        (AppError("ai_no_allowed_processor", 409), True),
        (AppError("ai_model_unavailable", 409, model="gpt-gone"), True),
        # Another reason the call did not happen: the caller's own handling.
        (AppError("credits_limit_reached", 402), False),
        (RuntimeError("ai_model_unavailable"), False),
        (ConnectionError("provider down"), False),
    ],
)
def test_a_refusal_is_one_of_the_two_codes_on_an_app_error(exc, refusal) -> None:
    assert runtime.is_refusal(exc) is refusal
