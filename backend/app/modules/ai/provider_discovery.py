"""Provider model-list discovery adapters (HRP-466) — pure core.

One async function per provider, each returning ``[{model_id, label}]``.
Called by the daily ``refresh_model_catalog_task`` for every provider with
platform credentials (``providers.has_platform_credentials``). Failures propagate to
the task, which try/excepts per provider so one provider outage never
touches the others' catalog rows.

Filtering contract: only chat-generation models may pass — on community
installs a discovered model is auto-approved and immediately pickable, so
letting a TTS/embedding/image id through breaks generation for any tenant
that picks it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.modules.ai import llm_client

# OpenAI lists every account-visible model. Prefixes come from the provider
# registry (``providers.PROVIDERS["openai"].classify_prefixes``); these
# markers then drop the non-chat variants that share the gpt-/o* prefixes
# (gpt-image-1, gpt-4o-audio-preview, gpt-4o-realtime-*, -transcribe/-tts,
# -instruct legacy completions, embeddings/moderation/search helpers).
_OPENAI_NON_CHAT_MARKERS: tuple[str, ...] = (
    "audio",
    "realtime",
    "transcribe",
    "tts",
    "image",
    "instruct",
    "embedding",
    "moderation",
    "search",
    "dall-e",
    "whisper",
    # HRP-1240: not served by chat completions, which answers 404
    # (gpt-5.5-pro, gpt-5.3-codex, gpt-live-1, probed 2026-11-24).
    "-pro",
    "codex",
    "-live",
)
_GEMINI_NON_TEXT_MARKERS: tuple[str, ...] = ("image", "tts", "audio", "-live")


async def discover_anthropic(api_key: str) -> list[dict[str, str]]:
    client = llm_client._get_anthropic(api_key)
    out: list[dict[str, str]] = []
    async for model in client.models.list():
        display = getattr(model, "display_name", None)
        out.append({"model_id": model.id, "label": display or model.id})
    return out


async def discover_openai(api_key: str) -> list[dict[str, str]]:
    from app.modules.ai import providers

    prefixes = providers.PROVIDERS["openai"].classify_prefixes
    client = llm_client._get_openai(api_key)
    out: list[dict[str, str]] = []
    async for model in client.models.list():
        if not model.id.startswith(prefixes):
            continue
        if any(marker in model.id for marker in _OPENAI_NON_CHAT_MARKERS):
            continue
        out.append({"model_id": model.id, "label": model.id})
    return out


async def discover_gemini(api_key: str) -> list[dict[str, str]]:
    client = llm_client._get_gemini(api_key)
    out: list[dict[str, str]] = []
    async for model in await client.aio.models.list():
        # Names come namespaced ("models/gemini-2.5-pro").
        raw: str = model.name or ""
        model_id = raw.removeprefix("models/")
        if not model_id.startswith("gemini"):
            continue
        # The listing carries every modality (embeddings, imagen bridges,
        # TTS) — only models that support generateContent can be dispatched
        # by the generation path.
        actions = getattr(model, "supported_actions", None) or []
        if "generateContent" not in actions:
            continue
        # HRP-1240: image and speech models answer generateContent too, but
        # with a smaller output window and no text to parse.
        if any(marker in model_id for marker in _GEMINI_NON_TEXT_MARKERS):
            continue
        display = getattr(model, "display_name", None)
        out.append({"model_id": model_id, "label": display or model_id})
    return out


async def discover_yandex(api_key: str) -> list[dict[str, str]]:
    from app.modules.ai import providers

    client = llm_client._get_openai(api_key, llm_client.YANDEX_BASE_URL)
    out: list[dict[str, str]] = []
    async for model in client.models.list():
        model_id: str = model.id
        # The listing carries every modality under scheme-prefixed URIs
        # (emb://, art://) — only the chat namespace may pass.
        if not model_id.startswith("gpt://"):
            continue
        # Normalize gpt://<folder>/<model>/<version> to the short name the
        # registry and credits.yaml use — a full URI would leak the
        # operator's folder id into every tenant's picker and never fold
        # with the seeded rows. The dispatch re-expands short names from
        # the platform folder, which is the folder this listing came from.
        short = model_id.removeprefix("gpt://").partition("/")[2]
        short = short.removesuffix("/latest")
        if not short or short.endswith("/deprecated"):
            continue
        # Live-listing hazards (2026-08): realtime speech models share the
        # gpt:// namespace but are not chat; hosted open-weights ids owned
        # by another provider's prefix (gpt-oss-*) would classify away from
        # Yandex and could never be dispatched back to it.
        if "speech" in short:
            continue
        if providers.classify_model(short) not in (None, "yandex"):
            continue
        out.append({"model_id": short, "label": short})
    return out


DISCOVERERS: dict[str, Callable[[str], Awaitable[list[dict[str, str]]]]] = {
    "anthropic": discover_anthropic,
    "openai": discover_openai,
    "gemini": discover_gemini,
    "yandex": discover_yandex,
}


def discoverable_providers() -> list[tuple[str, str]]:
    """(provider, api_key) pairs for providers with platform credentials.

    Iterates the provider registry (single source of truth) — providers
    without a discovery adapter (local OpenAI-compatible servers) or
    without platform credentials are skipped. Anthropic on Claude Platform
    on AWS has no key: its "" makes ``_get_anthropic`` sign with AWS.
    """
    from app.modules.ai import providers

    out: list[tuple[str, str]] = []
    for name in providers.PROVIDERS:
        if name not in DISCOVERERS:
            continue
        if providers.has_platform_credentials(name):
            out.append((name, providers.global_key(name) or ""))
    return out


async def discover(provider: str, api_key: str) -> list[dict[str, Any]]:
    return await DISCOVERERS[provider](api_key)
