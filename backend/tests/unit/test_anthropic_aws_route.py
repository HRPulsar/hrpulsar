"""HRP-1244: Claude through Claude Platform on AWS as the platform's route."""

from __future__ import annotations

from unittest.mock import patch

import anthropic
import httpx
import pytest
from app.config import Settings, settings
from app.modules.ai import (
    llm_client,
    model_registry,
    processors,
    provider_discovery,
    providers,
)
from sqlalchemy.ext.asyncio import AsyncSession

WORKSPACE = "wrkspc_01TestWorkspace"
REGION = "us-east-1"


@pytest.fixture
def aws_route(monkeypatch):
    """The platform on Claude Platform on AWS: a workspace and region, no key."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIATESTONLY")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-only-secret")
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    # The SDK fills api_key from these on construction and copy(); a
    # developer shell that sourced .env must not switch the client off SigV4.
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_AWS_API_KEY",
        "ANTHROPIC_AWS_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    llm_client._client_cache.clear()
    with patch.multiple(
        settings,
        anthropic_api_key="",
        openai_api_key="",
        anthropic_aws_workspace_id=WORKSPACE,
        anthropic_aws_region=REGION,
        ai_processors_default="",
    ):
        yield
    llm_client._client_cache.clear()


def test_platform_calls_are_signed_for_the_aws_workspace(aws_route) -> None:
    client = llm_client._get_anthropic(None)

    assert isinstance(client, anthropic.AsyncAnthropicAWS)
    assert client.workspace_id == WORKSPACE
    assert client.aws_region == REGION
    assert str(client.base_url).startswith(
        f"https://aws-external-anthropic.{REGION}.api.aws"
    )
    # Model discovery passes "" for the keyless route — same client.
    assert llm_client._get_anthropic("") is client


@pytest.mark.asyncio
async def test_requests_carry_sigv4_and_the_workspace_not_a_key(aws_route) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": model_registry.ANTHROPIC_BALANCED,
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    client = llm_client._get_anthropic(None).with_options(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    await client.messages.create(
        model=model_registry.ANTHROPIC_BALANCED,
        max_tokens=16,
        messages=[{"role": "user", "content": "ping"}],
    )
    await client.close()

    (request,) = sent
    assert request.url.host == f"aws-external-anthropic.{REGION}.api.aws"
    assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256")
    assert request.headers["anthropic-workspace-id"] == WORKSPACE
    assert "x-api-key" not in request.headers


def test_a_workspace_key_still_goes_to_the_direct_api(aws_route) -> None:
    client = llm_client._get_anthropic("sk-ant-tenant")

    assert not isinstance(client, anthropic.AsyncAnthropicAWS)
    assert client.api_key == "sk-ant-tenant"


def test_without_a_workspace_the_platform_key_goes_direct() -> None:
    llm_client._client_cache.clear()
    with patch.multiple(
        settings, anthropic_api_key="sk-ant-platform", anthropic_aws_workspace_id=""
    ):
        client = llm_client._get_anthropic(None)
    llm_client._client_cache.clear()

    assert not isinstance(client, anthropic.AsyncAnthropicAWS)
    assert client.api_key == "sk-ant-platform"


def test_the_aws_route_counts_as_configured_everywhere(aws_route) -> None:
    assert providers.has_platform_credentials("anthropic")
    assert not providers.has_platform_credentials("openai")
    assert processors.platform_key_configured("anthropic")
    assert ("anthropic", "") in provider_discovery.discoverable_providers()
    with patch.object(settings, "llm_provider", "claude"):
        assert llm_client._get_default_model() == model_registry.BALANCED_MODELS[
            "anthropic"
        ]


@pytest.mark.asyncio
async def test_admin_ui_offers_anthropic_on_the_aws_route(
    aws_route, db: AsyncSession, tenant
) -> None:
    rows = {
        row["provider"]: row
        for row in await providers.configured_providers(db, tenant.id)
    }

    assert rows["anthropic"]["configured"] is True
    assert rows["anthropic"]["source"] == "global"


@pytest.mark.asyncio
async def test_a_workspace_may_pick_anthropic_on_the_aws_route(
    aws_route, db: AsyncSession, tenant
) -> None:
    assert await processors.provider_usable(db, tenant.id, "anthropic")


@pytest.mark.asyncio
async def test_an_unknown_model_goes_to_the_aws_default_instead_of_a_422(
    aws_route, db: AsyncSession, tenant
) -> None:
    with patch.object(settings, "llm_provider", "anthropic"):
        target = await providers.resolve_generation_target(
            db, tenant.id, "mystery-9000"
        )

    assert target.provider == "anthropic"
    assert target.source == "global"


def test_a_workspace_without_its_region_refuses_to_start() -> None:
    with pytest.raises(ValueError, match="ANTHROPIC_AWS_REGION"):
        Settings(
            anthropic_aws_workspace_id=WORKSPACE,
            anthropic_aws_region="",
            anthropic_api_key="",
        )


def test_an_api_key_and_a_workspace_together_refuse_to_start() -> None:
    with pytest.raises(ValueError, match="not both"):
        Settings(
            anthropic_aws_workspace_id=WORKSPACE,
            anthropic_aws_region=REGION,
            anthropic_api_key="sk-ant-platform",
        )


def test_a_region_without_its_workspace_refuses_to_start() -> None:
    with pytest.raises(ValueError, match="without ANTHROPIC_AWS_WORKSPACE_ID"):
        Settings(
            anthropic_aws_workspace_id="",
            anthropic_aws_region=REGION,
            anthropic_api_key="",
        )


def test_blank_aws_values_count_as_unset() -> None:
    configured = Settings(
        anthropic_aws_workspace_id="  ",
        anthropic_aws_region=" ",
        anthropic_api_key="sk-ant-platform",
    )

    assert configured.anthropic_aws_workspace_id == ""
    assert configured.anthropic_aws_region == ""


def test_a_complete_aws_route_starts() -> None:
    configured = Settings(
        anthropic_aws_workspace_id=WORKSPACE,
        anthropic_aws_region=REGION,
        anthropic_api_key="",
    )

    assert configured.anthropic_aws_workspace_id == WORKSPACE
