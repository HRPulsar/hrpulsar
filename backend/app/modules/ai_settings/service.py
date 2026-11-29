"""Business logic for tenant AI settings."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified, set_committed_value

from app.config import settings as app_settings
from app.core.errors import AppError
from app.modules.ai import model_registry, providers
from app.modules.ai_settings.models import TenantAISettings
from app.modules.ai_settings.schemas import AISettingsUpdate, offered_content_language

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Effort presets
#
# Each preset bundles temperature, retry budget, a per-provider model, and
# `few_shot_count` (a CR11-only constant — promptbuilders read it directly).
# Stored temperature and max_retries override the preset only when
# `effort_level == "custom"`. A stored llm_model wins on any tier, so picking
# a preset clears it (`apply_preset`, HRP-1240).
# ---------------------------------------------------------------------------

EFFORT_PRESETS: dict[str, dict[str, Any]] = {
    "fast": {
        "description": "Fastest and cheapest, suitable for prototyping",
        "temperature": 0.5,
        "max_retries": 3,
        "few_shot_count": 3,
        "models": dict(model_registry.FAST_MODELS),
    },
    "balanced": {
        "description": "Balanced quality and cost (default)",
        "temperature": 0.3,
        "max_retries": 5,
        "few_shot_count": 6,
        "models": dict(model_registry.BALANCED_MODELS),
    },
    "thorough": {
        "description": "Highest quality, slower and more expensive",
        "temperature": 0.2,
        "max_retries": 7,
        "few_shot_count": 9,
        "models": dict(model_registry.THOROUGH_MODELS),
    },
}

DEFAULT_EFFORT = "balanced"
DEFAULT_LANGUAGE = "en"


# ---------------------------------------------------------------------------
# Allowed-model whitelist
#
# In community/self-hosted deployments every model the registry names is
# reachable — the presets, the flagship and the previous tier models
# (multiplier 1.0× across the board). Enterprise calls `register_models()`
# during `ee.register_enterprise(app)` to publish the YAML-loaded list with
# real `credit_multiplier` values. Mirrors the `billing_hooks` rebinding
# trick — keeps `app.modules.*` decoupled from `ee/*`.
# ---------------------------------------------------------------------------


def _default_allowed_models() -> list[dict[str, Any]]:
    """Community-edition whitelist (×1.0): every model the registry names.

    The preset models, the optional flagship and the previous tier models —
    the same set the catalog seed makes pickable. HRP-1240: the previous
    tier models left the presets, and a workspace pinned to one could not
    save its settings again on an install whose catalog was not seeded yet.
    """
    pairs = [
        (provider, model)
        for preset in EFFORT_PRESETS.values()
        for provider, model in preset["models"].items()
    ]
    pairs.append(("anthropic", model_registry.ANTHROPIC_FABLE))
    pairs.extend(
        (provider, model) for provider, model, _tier in model_registry.PREVIOUS_MODELS
    )
    seen: set[tuple[str, str]] = set()
    models: list[dict[str, Any]] = []
    for key in pairs:
        if key in seen:
            continue
        seen.add(key)
        provider, model = key
        models.append(
            {
                "provider": provider,
                "model": model,
                "label": model,
                "credit_multiplier": 1.0,
            }
        )
    return models


_allowed_models: list[dict[str, Any]] = _default_allowed_models()

# The config-declared whitelist (credits.yaml / community registry list), frozen
# at registration. `_allowed_models` is mutated at runtime by moderation
# upserts in whichever worker served the request; this snapshot is not, so
# it is identical in every worker for the life of the process. Catalog rows
# with no moderated value inherit their price from here (HRP-544), which is
# what keeps that inheritance the same across workers.
_curated_models: list[dict[str, Any]] = list(_allowed_models)


def register_models(models: list[dict[str, Any]]) -> None:
    """Replace the in-memory whitelist. Called by `ee.register_enterprise(app)`."""
    global _allowed_models, _curated_models
    if not models:
        return
    _allowed_models = [
        {
            "provider": entry["provider"],
            "model": entry["model"],
            "label": entry.get("label", entry["model"]),
            "credit_multiplier": float(entry.get("credit_multiplier", 1.0)),
        }
        for entry in models
    ]
    _curated_models = list(_allowed_models)


def curated_models() -> list[dict[str, Any]]:
    """The config-declared models, unaffected by runtime moderation upserts.

    Read this — never `list_allowed_models()` — when a decision has to come
    out the same way in every worker (billing inheritance for catalog rows
    that carry no moderated value of their own).
    """
    return list(_curated_models)


def upsert_allowed_model(entry: dict[str, Any]) -> None:
    """Insert or replace one whitelist entry. Curated ids are never replaced.

    HRP-466 moderation path: platform admin approves a discovered model
    with an explicit multiplier, which must reach the in-memory registry
    immediately so billing stays on the fast lookup (no DB hit per charge).

    HRP-573: a moderated row carrying a curated (credits.yaml / preset)
    model id used to overwrite the config price in this worker's
    whitelist, where nothing short of a restart put it back.

    Billing is *not* the blast radius — `get_effective_credit_multiplier_async`
    reads the catalog row first and reaches this list only as a fallback.
    The settings projection is: `to_read_dict` quotes
    `effective_credit_multiplier` from the sync
    `get_effective_credit_multiplier`, which is this list, so the
    workspace would be shown a price for a curated model that no sibling
    worker agrees with.

    The guard lives here rather than in each caller because both of them
    (`ee.routers.model_catalog._sync_registry`, the boot-time
    `model_catalog_service.sync_registry_from_catalog`) route through this
    function, and their own filters are narrower (`source == "seed"`, a
    `_model_lookup` on the mutable list). No-op rather than raise, the way
    `remove_allowed_model` refuses to evict a curated id: both callers
    already treat "this one is not mine to touch" as a normal skip, and a
    boot-time replay must not die on one row.
    """
    global _allowed_models
    if any(e["model"] == entry["model"] for e in _curated_models):
        logger.warning(
            "ai settings: refusing to overwrite curated model %s in the whitelist",
            entry["model"],
        )
        return
    normalized = {
        "provider": entry["provider"],
        "model": entry["model"],
        "label": entry.get("label", entry["model"]),
        "credit_multiplier": float(entry.get("credit_multiplier", 1.0)),
    }
    _allowed_models = [
        e for e in _allowed_models if e["model"] != normalized["model"]
    ] + [normalized]


def remove_allowed_model(model_id: str) -> bool:
    """Drop a moderation-added whitelist entry. Returns True if removed.

    HRP-544: clearing a catalog row's moderated multiplier also drops the
    override this process pushed into the registry, so the picker in this
    worker stops offering the stale price. Billing does not depend on it —
    inheritance resolves from the DB and the curated config — but leaving a
    cleared value in the whitelist would still be a lie. Curated
    (credits.yaml) ids are never evicted.
    """
    global _allowed_models
    if any(entry["model"] == model_id for entry in _curated_models):
        return False
    remaining = [e for e in _allowed_models if e["model"] != model_id]
    if len(remaining) == len(_allowed_models):
        return False
    _allowed_models = remaining
    return True


def list_allowed_models() -> list[dict[str, Any]]:
    return list(_allowed_models)


def _allowed_model_set() -> set[str]:
    return {entry["model"] for entry in _allowed_models}


def _model_lookup(model_id: str) -> dict[str, Any] | None:
    for entry in _allowed_models:
        if entry["model"] == model_id:
            return entry
    return None


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


async def get_or_default(db: AsyncSession, tenant_id: uuid.UUID) -> TenantAISettings:
    """Return the tenant's row, or an unsaved defaults row when it has none.

    HRP-628: reading the settings must not create them. This used to
    ``db.add()`` + ``commit()`` the defaults row, so merely opening
    Settings -> AI — a plain ``GET /api/ai-settings`` — stamped
    ``content_language="en"`` on the tenant forever. Nothing downstream
    could then tell a default nobody chose from a deliberate English
    choice, and the recruitment analysis resolver reads exactly that
    distinction to decide whether to fall back to the vacancy language.

    The returned row is transient when the tenant has none: callers read
    effective values off it exactly as before, and ``update()`` /
    ``reset()`` add it to the session when the tenant actually saves.
    ``id`` and the timestamps are filled in here because the read
    projection returns them; a row that is never saved simply discards
    them.

    HRP-1249: a stored content language this installation no longer offers
    (ru saved on HRPulsar) reads as the default every caller gets without a
    row. ``set_committed_value`` changes what the row says, not the
    database: nothing is flushed, so the saved value survives.
    """
    result = await db.execute(
        select(TenantAISettings).where(TenantAISettings.tenant_id == tenant_id)
    )
    row = result.scalar_one_or_none()
    if row is not None:
        if offered_content_language(row.content_language) is None:
            set_committed_value(row, "content_language", DEFAULT_LANGUAGE)
        return row

    now = datetime.now(UTC)
    return TenantAISettings(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        content_language=DEFAULT_LANGUAGE,
        effort_level=DEFAULT_EFFORT,
        temperature=0.3,
        max_retries=5,
        created_at=now,
        updated_at=now,
    )


async def update(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    patch: AISettingsUpdate,
) -> TenantAISettings:
    """Apply a partial update. Explicit overrides flip effort_level → custom."""
    row = await get_or_default(db, tenant_id)
    # HRP-628: a tenant that never saved before gets a transient row —
    # this is the call that persists it. No-op for an existing row.
    db.add(row)
    data = patch.model_dump(exclude_unset=True)

    if "llm_model" in data and data["llm_model"]:
        # HRP-466: when the catalog has a row for the model, the catalog is
        # authoritative — disabling a row there is the kill-switch, even for
        # curated models the in-memory whitelist would otherwise pass. The
        # whitelist only covers models the catalog has never seen.
        from app.modules.ai import model_catalog_service

        entry = await model_catalog_service.get_entry(db, data["llm_model"])
        if entry is not None:
            allowed = entry.status == "approved" and entry.enabled
        else:
            allowed = data["llm_model"] in _allowed_model_set()
        if not allowed:
            raise AppError(
                "llm_model_not_allowed",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                model=data["llm_model"],
            )

        from app.modules.ai import processors

        pinned = data["llm_model"]
        if await processors.substitute_model(db, tenant_id, pinned) != pinned:
            raise AppError(
                "ai_model_processor_not_allowed",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                model=pinned,
            )

    if data.get("llm_provider"):
        # HRP-1242: only a provider a call can go out on — the tenant's own
        # dispatchable key or base_url, or a platform key on the processor
        # list. The same test the presets fall back by.
        from app.modules.ai import processors

        if not await processors.provider_usable(db, tenant_id, data["llm_provider"]):
            raise AppError(
                "ai_provider_not_available",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                provider=providers.PROVIDERS[data["llm_provider"]].label,
            )

    custom_overrides = {"temperature", "max_retries", "llm_model"}
    explicit_override = any(
        field in data and data[field] is not None for field in custom_overrides
    )

    if "content_language" in data and data["content_language"] is not None:
        row.content_language = data["content_language"]
        # HRP-1249: get_or_default may have masked a stored unoffered value
        # as the default; an explicit choice of that same default must still
        # reach the database, so the write is flagged, not diffed.
        flag_modified(row, "content_language")
    if "company_context" in data:
        row.company_context = data["company_context"]
    if "llm_model" in data:
        row.llm_model = data["llm_model"]
    if "llm_provider" in data:
        row.llm_provider = data["llm_provider"]
    if "temperature" in data and data["temperature"] is not None:
        row.temperature = data["temperature"]
    if "max_retries" in data and data["max_retries"] is not None:
        row.max_retries = data["max_retries"]

    if "effort_level" in data and data["effort_level"] is not None:
        row.effort_level = data["effort_level"]
        if data["effort_level"] != "custom":
            apply_preset(row, data["effort_level"])
    elif explicit_override:
        row.effort_level = "custom"

    if data.get("llm_provider"):
        # A tier model the catalog disabled with no replacement would fail
        # every call after the save: ai_model_unavailable now, and the
        # request's session rolls the row back.
        await get_effective_model_async(db, row)

    await db.commit()
    await db.refresh(row)
    return row


async def reset(db: AsyncSession, tenant_id: uuid.UUID) -> TenantAISettings:
    """Reset a tenant's AI settings to defaults (balanced, English, no context)."""
    row = await get_or_default(db, tenant_id)
    db.add(row)
    row.content_language = DEFAULT_LANGUAGE
    # HRP-1249: see update() - a masked stored value must be overwritten.
    flag_modified(row, "content_language")
    row.effort_level = DEFAULT_EFFORT
    row.llm_model = None
    row.llm_provider = None
    row.temperature = EFFORT_PRESETS[DEFAULT_EFFORT]["temperature"]
    row.max_retries = EFFORT_PRESETS[DEFAULT_EFFORT]["max_retries"]
    row.company_context = None
    await db.commit()
    await db.refresh(row)
    return row


def apply_preset(row: TenantAISettings, preset_name: str) -> None:
    """Overwrite temperature/max_retries from the preset and drop the stored
    model (in-place).

    HRP-1240: a preset runs its own model. The stored one used to survive
    the pick and keep the workspace on it through a model refresh; rows
    left that way before keep their model until a preset is picked again.
    """
    preset = EFFORT_PRESETS.get(preset_name)
    if preset is None:
        return
    row.temperature = preset["temperature"]
    row.max_retries = preset["max_retries"]
    row.llm_model = None


# ---------------------------------------------------------------------------
# Effective-value resolvers (used by llm_client + prompts)
# ---------------------------------------------------------------------------


def _platform_provider() -> str:
    return providers.resolve_provider_name(app_settings.llm_provider) or "anthropic"


def _preset_provider(row: TenantAISettings) -> str:
    """The provider the presets run on: the workspace's pick (HRP-1242),
    else the platform default."""
    return row.llm_provider or _platform_provider()


def get_effective_provider(row: TenantAISettings) -> str:
    """Provider derived from override model, otherwise the preset provider.

    Model-name classification lives in the provider registry (HRP-465);
    unclassifiable names (local/OpenAI-compatible models) fall back to
    "openai" — they are served through the OpenAI-compatible path.
    """
    if row.llm_model:
        return providers.classify_model(row.llm_model) or "openai"
    return _preset_provider(row)


def get_effective_model(row: TenantAISettings) -> str:
    """Override wins; otherwise pull from preset for the active provider.

    Catalog-blind: use :func:`get_effective_model_async` wherever a
    session is available, so a model the platform admin disabled stops
    being dispatched (HRP-500).
    """
    if row.llm_model:
        return row.llm_model

    provider = _preset_provider(row)
    preset = EFFORT_PRESETS.get(row.effort_level) or EFFORT_PRESETS[DEFAULT_EFFORT]
    return preset["models"].get(provider, preset["models"]["anthropic"])


async def get_effective_model_async(
    db: AsyncSession, row: TenantAISettings, *, dispatch: bool = True
) -> str:
    """Effective model: the catalog kill-switch, then the tenant's processor
    list (HRP-1005). Billing reads its multiplier off this model, so it must
    be the one dispatch really sends; with no usable provider the model
    stands and dispatch refuses the call.

    HRP-987: a model the catalog no longer offers, with no replacement, is
    refused with ``ai_model_unavailable`` - pinned or preset alike - unless
    the processor list swaps it for an allowed provider's model first. It
    is never dispatched. ``dispatch=False`` is for read projections (the
    settings page, the price list): they show the model as it stands.
    """
    from app.modules.ai import processors

    if (
        row.llm_provider
        and not row.llm_model
        and not await processors.provider_usable(db, row.tenant_id, row.llm_provider)
    ):
        # HRP-1242: the picked provider lost its key or left the processor
        # list — the presets run the platform default again, as before the
        # pick, instead of failing every call. The pick stays stored.
        row = TenantAISettings(tenant_id=row.tenant_id, effort_level=row.effort_level)

    model = await _catalog_checked_model(db, row)
    if model is not None:
        return await processors.substitute_model(db, row.tenant_id, model) or model
    model = get_effective_model(row)
    substitute = await processors.substitute_model(db, row.tenant_id, model)
    if substitute not in (None, model) or not dispatch:
        return substitute or model
    raise AppError("ai_model_unavailable", status.HTTP_409_CONFLICT, model=model)


async def _catalog_checked_model(db: AsyncSession, row: TenantAISettings) -> str | None:
    """Effective model, checked against the catalog kill-switch.

    HRP-500 (review #12): disabling a catalog row blocked *picking* the
    model but not *using* it — tenants on an effort preset never pin a
    model, so ``get_effective_model`` kept resolving the hard-coded preset
    id and every unpinned tenant went on calling a model the platform
    admin had just turned off. When the resolved model is not pickable any
    more, fall back to another approved+enabled model of the same tier and
    provider; with no substitute there is nothing to dispatch: None
    (HRP-987 - the preset id used to stand, so a disabled model with no
    replacement kept being called).
    """
    from app.modules.ai import model_catalog_service

    model = get_effective_model(row)
    if await model_catalog_service.is_model_allowed(db, model):
        return model
    entry = await model_catalog_service.get_entry(db, model)
    if entry is None:
        # The catalog has never seen this model (local/BYOK name, or a
        # fresh install before the first seed) — it is not the catalog's
        # call to override it.
        return model

    # The replacement must stay on the provider of the model being
    # replaced, not on the platform default: a tenant pinned to gpt-4o
    # through its own OpenAI key would otherwise be handed a Claude model,
    # silently bypassing its BYOK credentials and contradicting the
    # ``effective_provider`` the same projection reports (review #2).
    # Same for the tier — a pinned model's tier is the catalog row's, not
    # the tenant's effort level (which is "custom" for every pinned row).
    provider = entry.provider or get_effective_provider(row)
    tier = entry.tier or (
        row.effort_level if row.effort_level in EFFORT_PRESETS else DEFAULT_EFFORT
    )
    substitute = await model_catalog_service.pick_tier_model(db, provider, tier)
    if substitute is None:
        logger.warning(
            "ai settings: model %s is disabled in the catalog and no %s/%s "
            "replacement is approved — refusing it",
            model,
            provider,
            tier,
        )
        return None
    logger.warning(
        "ai settings: model %s is disabled in the catalog — falling back to %s",
        model,
        substitute,
    )
    return substitute


def get_effective_temperature(row: TenantAISettings) -> float:
    """Custom uses stored value; preset levels read from the preset map."""
    if row.effort_level == "custom":
        return row.temperature
    preset = EFFORT_PRESETS.get(row.effort_level) or EFFORT_PRESETS[DEFAULT_EFFORT]
    return preset["temperature"]


def get_effective_max_retries(row: TenantAISettings) -> int:
    if row.effort_level == "custom":
        return row.max_retries
    preset = EFFORT_PRESETS.get(row.effort_level) or EFFORT_PRESETS[DEFAULT_EFFORT]
    return preset["max_retries"]


def get_effective_few_shot_count(row: TenantAISettings) -> int:
    """CR11 promptbuilders read this directly from the preset."""
    preset = EFFORT_PRESETS.get(row.effort_level) or EFFORT_PRESETS[DEFAULT_EFFORT]
    return preset["few_shot_count"]


def get_effective_credit_multiplier(row: TenantAISettings) -> float:
    """Per-model multiplier from the in-memory whitelist (read projection).

    Lookup order: effective model → entry in the registered whitelist. Falls
    back to 1.0 when the model isn't on the list (community edition or a
    legacy row pinned to a no-longer-allowed model). Billing must NOT use
    this — see :func:`get_effective_credit_multiplier_async`.
    """
    model = get_effective_model(row)
    entry = _model_lookup(model)
    if entry is None:
        return 1.0
    return float(entry["credit_multiplier"])


async def get_effective_credit_multiplier_async(
    db: AsyncSession, row: TenantAISettings
) -> float:
    """Billing-grade multiplier: the catalog row, then the registry, then 1.0.

    HRP-500 (review #10): the catalog is the source of truth and the
    in-memory registry is a per-process cache of it. A moderation approval
    (or a later multiplier edit) upserts the registry only in the uvicorn
    worker that served the request, so a registry-first lookup billed the
    same tenant differently depending on which worker answered. Reading
    the moderated row first makes every worker agree; curated seed rows
    carry NULL and still fall through to their credits.yaml price.

    Used by `ee.credits._resolve_cost`.
    """
    from app.modules.ai import model_catalog_service

    model = await get_effective_model_async(db, row, dispatch=False)
    stored = await model_catalog_service.stored_multiplier(db, model)
    if stored is not None:
        return float(stored)

    entry = _model_lookup(model)
    if entry is not None:
        return float(entry["credit_multiplier"])

    # HRP-500 (review #11): a tenant pinned to a model that was dropped
    # from credits.yaml and never moderated in the catalog would bill at
    # 1.0 silently — a 3.0× model charged as 1.0×. Still bill (refusing
    # the action helps nobody), but leave a trace an operator can find.
    logger.warning(
        "billing: no credit multiplier for model %s (tenant %s) — charging 1.0",
        model,
        row.tenant_id,
    )
    return 1.0


# ---------------------------------------------------------------------------
# Prompt augmentation helpers (used by prompts.py)
# ---------------------------------------------------------------------------


_LANGUAGE_NAMES = {"en": "English", "de": "German", "ru": "Russian"}


def language_directive(code: str | None) -> str:
    """Output-language directive from a bare language code (HRP-690).

    For callers that resolve the content language themselves (recruitment's
    ``resolve_analysis_language``) instead of holding a settings row. A bare
    ISO code in the prompt ("Respond in ru language") loses to kilobytes of
    English exemplars — the directive must name the language.
    """
    name = _LANGUAGE_NAMES.get(code or "en", "English")
    return (
        f"Generate ALL content in {name}. "
        "Echo machine-readable values verbatim in their original wording, "
        "never translated: enum values (such as `type`, `material_type`), "
        "and any skill-level or grade titles that come from the input."
    )


def build_language_directive(row: TenantAISettings) -> str:
    """Output-language directive appended to AI system prompts.

    The verbatim carve-out is load-bearing (HRP-480 review): downstream
    code matches LLM output back to DB rows by English titles and enum
    values (`type` / `material_type` / `skill_level`, grade titles), so
    a translated echo-back would be silently dropped or fail schema
    validation.
    """
    return language_directive(row.content_language)


def build_system_prompt_extras(row: TenantAISettings | None) -> list[str]:
    """Return the language directive + optional company context block."""
    if row is None:
        return []
    parts = [build_language_directive(row)]
    if row.company_context:
        parts.append(f"Company context: {row.company_context}")
    return parts


# ---------------------------------------------------------------------------
# Read-projection helper (router builds AISettingsRead from this)
# ---------------------------------------------------------------------------


async def to_read_dict_async(db: AsyncSession, row: TenantAISettings) -> dict[str, Any]:
    """Read projection with the multiplier billing will actually charge.

    HRP-500 (review #14): the sync projection resolves the multiplier from
    the in-memory registry only, while billing reads the catalog — so the
    settings page could quote x1.0 for a model charged at x2.5 (and the
    spend preview inherited the same phantom delta).
    """
    effective_model = await get_effective_model_async(db, row, dispatch=False)
    preset_runs: dict[str, dict[str, Any]] = {}
    for tier in EFFORT_PRESETS:
        # HRP-1241: what each preset card would run for this workspace — an
        # unpinned row of that tier, through the same catalog and processor
        # checks as the effective model.
        unpinned = TenantAISettings(
            tenant_id=row.tenant_id, effort_level=tier, llm_provider=row.llm_provider
        )
        model = await get_effective_model_async(db, unpinned, dispatch=False)
        preset_runs[tier] = {
            "model": model,
            "accepts_temperature": await _run_takes_temperature(
                db, row.tenant_id, model
            ),
        }
    return to_read_dict(
        row,
        effective_model=effective_model,
        credit_multiplier=await get_effective_credit_multiplier_async(db, row),
        temperature_applies=await _run_takes_temperature(
            db, row.tenant_id, effective_model
        ),
        preset_runs=preset_runs,
    )


async def _run_takes_temperature(
    db: AsyncSession, tenant_id: uuid.UUID, model: str
) -> bool:
    """Whether generation sends ``temperature`` when it runs ``model`` for
    this workspace: the dispatch target decides — a BYOK row, a gateway
    ``base_url``, a processor swap — as in ``llm_client.generate``."""
    try:
        target = await providers.resolve_generation_target(db, tenant_id, model)
    except AppError:
        # Dispatch would refuse the model; the name is all there is to go by.
        return providers.accepts_temperature(model)
    if target.forced_model and target.model:
        model = target.model
    return providers.accepts_temperature(
        model, provider=target.provider, base_url=target.base_url
    )


def to_read_dict(
    row: TenantAISettings,
    *,
    effective_model: str | None = None,
    credit_multiplier: float | None = None,
    temperature_applies: bool | None = None,
    preset_runs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Read projection. ``effective_model``/``credit_multiplier``, whether
    temperature applies and the preset runs come from the catalog- and
    target-aware async resolvers when the caller has a session — without
    them this falls back to the registry-only values and the name rule."""
    effective = effective_model or get_effective_model(row)
    if preset_runs is None:
        preset_runs = {}
        for tier in EFFORT_PRESETS:
            model = get_effective_model(
                TenantAISettings(
                    tenant_id=row.tenant_id,
                    effort_level=tier,
                    llm_provider=row.llm_provider,
                )
            )
            preset_runs[tier] = {
                "model": model,
                "accepts_temperature": providers.accepts_temperature(model),
            }
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        # The DB no longer CHECKs the column (HRP-480); a code the API
        # contract does not know, or one this installation does not offer
        # (HRP-1249), reads as the default instead of failing
        # response_model validation with a 500.
        "content_language": (
            offered_content_language(row.content_language) or DEFAULT_LANGUAGE
        ),
        "effort_level": row.effort_level,
        "llm_model": row.llm_model,
        "llm_provider": row.llm_provider,
        "temperature": row.temperature,
        "max_retries": row.max_retries,
        "company_context": row.company_context,
        "effective_model": effective,
        # HRP-1005: a substituted model belongs to another provider.
        "effective_provider": providers.classify_model(effective)
        or get_effective_provider(row),
        "effective_temperature": get_effective_temperature(row),
        "effective_temperature_applies": (
            temperature_applies
            if temperature_applies is not None
            else providers.accepts_temperature(effective)
        ),
        "preset_runs": preset_runs,
        "effective_max_retries": get_effective_max_retries(row),
        "effective_credit_multiplier": (
            credit_multiplier
            if credit_multiplier is not None
            else get_effective_credit_multiplier(row)
        ),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def list_presets() -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": preset["description"],
            "temperature": preset["temperature"],
            "max_retries": preset["max_retries"],
            "models": preset["models"],
        }
        for name, preset in EFFORT_PRESETS.items()
    ]
