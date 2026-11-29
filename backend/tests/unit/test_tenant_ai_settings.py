"""Phase CR10b — TenantAISettings model, service, and router."""

import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from app.config import settings
from app.core.security import create_access_token, hash_password
from app.modules.ai import model_registry, providers
from app.modules.ai_settings import service
from app.modules.ai_settings.models import TenantAISettings
from app.modules.ai_settings.schemas import AISettingsUpdate
from app.modules.recruitment.models import LLMProviderConfig
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

# ---------------------------------------------------------------------------
# Service-level tests
# ---------------------------------------------------------------------------


class TestServiceLazyCreate:
    """HRP-628: reading the settings must not create them.

    ``get_or_default`` used to persist a defaults row, so opening
    Settings -> AI stamped ``content_language="en"`` on the tenant and
    every consumer downstream lost the ability to tell "never chose"
    from "chose English". Reading now answers with an unsaved row.
    """

    async def test_get_or_default_returns_defaults(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.get_or_default(db, tenant.id)
        assert row.tenant_id == tenant.id
        assert row.content_language == "en"
        assert row.effort_level == "balanced"
        assert row.temperature == 0.3
        assert row.max_retries == 5
        assert row.llm_model is None
        assert row.company_context is None
        # The read projection needs these, so the transient row carries them.
        assert row.id is not None
        assert row.created_at is not None and row.updated_at is not None

    async def test_get_or_default_does_not_persist(
        self, db: AsyncSession, tenant
    ) -> None:
        await service.get_or_default(db, tenant.id)
        await db.commit()
        stored = (
            await db.execute(
                select(TenantAISettings).where(TenantAISettings.tenant_id == tenant.id)
            )
        ).scalar_one_or_none()
        assert stored is None, "a plain read must leave the tenant unconfigured"

    async def test_update_persists_the_row(self, db: AsyncSession, tenant) -> None:
        await service.update(db, tenant.id, AISettingsUpdate(content_language="de"))
        stored = (
            await db.execute(
                select(TenantAISettings).where(TenantAISettings.tenant_id == tenant.id)
            )
        ).scalar_one()
        assert stored.content_language == "de"

    async def test_get_or_default_returns_the_saved_row_once_saved(
        self, db: AsyncSession, tenant
    ) -> None:
        saved = await service.update(
            db, tenant.id, AISettingsUpdate(content_language="de")
        )
        again = await service.get_or_default(db, tenant.id)
        assert again.id == saved.id


class TestServiceUpdate:
    async def test_apply_preset_thorough_changes_temperature_and_retries(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(effort_level="thorough")
        )
        assert row.effort_level == "thorough"
        assert row.temperature == 0.2
        assert row.max_retries == 7

    async def test_explicit_temperature_flips_to_custom(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(db, tenant.id, AISettingsUpdate(temperature=0.9))
        assert row.effort_level == "custom"
        assert row.temperature == 0.9

    async def test_explicit_max_retries_flips_to_custom(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(db, tenant.id, AISettingsUpdate(max_retries=8))
        assert row.effort_level == "custom"
        assert row.max_retries == 8

    async def test_explicit_llm_model_flips_to_custom(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(llm_model="claude-opus-4-8")
        )
        assert row.effort_level == "custom"
        assert row.llm_model == "claude-opus-4-8"

    async def test_company_context_persists(self, db: AsyncSession, tenant) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(company_context="Acme Corp")
        )
        assert row.company_context == "Acme Corp"
        assert row.effort_level == "balanced"  # context alone is not "custom"


class TestServiceModelWhitelist:
    """CR10c — only models from `list_allowed_models()` may be assigned."""

    async def test_known_model_accepted(self, db: AsyncSession, tenant) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(llm_model="claude-haiku-4-5-20251001")
        )
        assert row.llm_model == "claude-haiku-4-5-20251001"

    async def test_unknown_model_rejected(self, db: AsyncSession, tenant) -> None:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            await service.update(
                db, tenant.id, AISettingsUpdate(llm_model="gpt-5-imaginary")
            )
        assert exc.value.status_code == 422

    async def test_null_model_resets_override(self, db: AsyncSession, tenant) -> None:
        await service.update(
            db, tenant.id, AISettingsUpdate(llm_model="claude-opus-4-8")
        )
        row = await service.update(db, tenant.id, AISettingsUpdate(llm_model=None))
        assert row.llm_model is None

    async def test_list_allowed_models_returns_at_least_preset_models(
        self,
    ) -> None:
        whitelist = service.list_allowed_models()
        models = {entry["model"] for entry in whitelist}
        # Every model in EFFORT_PRESETS must be selectable.
        for preset in service.EFFORT_PRESETS.values():
            for provider_model in preset["models"].values():
                assert provider_model in models

    def test_community_whitelist_keeps_the_previous_tier_models(self) -> None:
        # HRP-1240: the community list (no credits.yaml) was built from the
        # presets only, so a model that left them — a workspace's old pin —
        # could no longer be saved before the catalog was seeded.
        # It must name exactly what the catalog seed makes pickable: a model
        # added to one list only is pickable but unsavable (or the reverse)
        # on an install whose catalog is not seeded yet.
        from app.modules.ai import model_catalog_service

        listed = {
            (entry["provider"], entry["model"])
            for entry in service._default_allowed_models()
        }
        seeded = {
            (row["provider"], row["model_id"])
            for row in model_catalog_service._seed_rows()
        }
        assert listed == seeded
        assert ("anthropic", model_registry.ANTHROPIC_FABLE) in listed

    async def test_effective_credit_multiplier_default_is_one(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.get_or_default(db, tenant.id)
        # Balanced preset, default whitelist — sonnet should be 1.0×.
        assert service.get_effective_credit_multiplier(row) == pytest.approx(1.0)


class TestServiceProvider:
    """HRP-1242: the provider picked on the page is the workspace's — the
    presets run its models. It used to be a list filter only, so saving
    put the workspace back on the platform default provider."""

    async def test_presets_run_the_saved_provider(
        self, db: AsyncSession, tenant
    ) -> None:
        with patch.object(settings, "yandex_api_key", "y-key"):
            row = await service.update(
                db, tenant.id, AISettingsUpdate(llm_provider="yandex")
            )
            assert row.llm_provider == "yandex"
            assert row.effort_level == "balanced"
            assert service.get_effective_model(row) == model_registry.YANDEX_BALANCED
            assert service.get_effective_provider(row) == "yandex"

            row = await service.update(
                db, tenant.id, AISettingsUpdate(effort_level="fast")
            )
            assert row.llm_provider == "yandex"
            assert service.get_effective_model(row) == model_registry.YANDEX_FAST

    async def test_provider_without_a_key_rejected(
        self, db: AsyncSession, tenant
    ) -> None:
        from app.core.errors import AppError

        with pytest.raises(AppError) as exc:
            await service.update(db, tenant.id, AISettingsUpdate(llm_provider="yandex"))
        assert exc.value.code == "ai_provider_not_available"
        assert exc.value.status_code == 422

    async def test_provider_off_the_processor_list_rejected(
        self, db: AsyncSession, tenant
    ) -> None:
        from app.core.errors import AppError

        with (
            patch.object(settings, "yandex_api_key", "y-key"),
            patch.object(settings, "ai_processors_default", "openai"),
            pytest.raises(AppError) as exc,
        ):
            await service.update(db, tenant.id, AISettingsUpdate(llm_provider="yandex"))
        assert exc.value.code == "ai_provider_not_available"

    async def test_provider_behind_a_row_dispatch_skips_rejected(
        self, db: AsyncSession, tenant
    ) -> None:
        # Re-review: a short-name Yandex row predates the HRP-599 guard and
        # is never dispatched — the pick would silently run the platform
        # default, so the save is refused like a provider with no key.
        from app.core.errors import AppError

        from tests.unit.test_ai_providers import _add_config

        await _add_config(
            db, tenant.id, provider="yandex", model="yandexgpt", api_key="ya-tenant"
        )
        with pytest.raises(AppError) as exc:
            await service.update(db, tenant.id, AISettingsUpdate(llm_provider="yandex"))
        assert exc.value.code == "ai_provider_not_available"

    async def test_null_provider_returns_to_the_platform_default(
        self, db: AsyncSession, tenant
    ) -> None:
        with patch.object(settings, "yandex_api_key", "y-key"):
            await service.update(db, tenant.id, AISettingsUpdate(llm_provider="yandex"))
        row = await service.update(db, tenant.id, AISettingsUpdate(llm_provider=None))
        assert row.llm_provider is None
        assert service.get_effective_model(row) == model_registry.ANTHROPIC_BALANCED

    async def test_a_provider_that_lost_its_key_gives_way_to_the_platform_default(
        self, db: AsyncSession, tenant
    ) -> None:
        # Review: the operator removed the key after the pick. The presets
        # must not keep sending every call to a provider that cannot answer.
        from tests.unit.test_ai_providers import _add_config

        with patch.object(settings, "yandex_api_key", "y-key"):
            row = await service.update(
                db, tenant.id, AISettingsUpdate(llm_provider="yandex")
            )
        assert (
            await service.get_effective_model_async(db, row)
            == model_registry.ANTHROPIC_BALANCED
        )
        projected = await service.to_read_dict_async(db, row)
        assert projected["llm_provider"] == "yandex"
        assert projected["effective_provider"] == "anthropic"
        assert (
            projected["preset_runs"]["fast"]["model"] == model_registry.ANTHROPIC_FAST
        )

        # The workspace's own key keeps the pick working.
        await _add_config(
            db,
            tenant.id,
            provider="yandex",
            model="gpt://b1gtenant/yandexgpt/latest",
            api_key="ya-tenant",
        )
        assert (
            await service.get_effective_model_async(db, row)
            == model_registry.YANDEX_BALANCED
        )

    async def test_provider_with_no_runnable_tier_model_rejected(
        self, db: AsyncSession, tenant
    ) -> None:
        # Review: the catalog disabled the provider's fast model and has no
        # replacement — saving the pick would fail every call afterwards.
        # The catalog is platform-wide and other tests seed it, so the fast
        # model is a fresh id alone in its tier (as in HRP-987).
        from app.core.errors import AppError
        from app.modules.ai.models import ModelCatalogEntry
        from sqlalchemy import delete

        suffix = uuid.uuid4().hex[:6]
        model_id = f"yandexgpt-off-{suffix}"
        db.add(
            ModelCatalogEntry(
                provider="yandex",
                model_id=model_id,
                label=model_id,
                tier=f"tier-{suffix}",
                status="approved",
                enabled=False,
                credit_multiplier=1.0,
                source="discovered",
            )
        )
        await db.commit()
        try:
            with (
                patch.dict(
                    service.EFFORT_PRESETS["fast"]["models"], {"yandex": model_id}
                ),
                patch.object(settings, "yandex_api_key", "y-key"),
                pytest.raises(AppError) as exc,
            ):
                await service.update(
                    db,
                    tenant.id,
                    AISettingsUpdate(llm_provider="yandex", effort_level="fast"),
                )
            assert exc.value.code == "ai_model_unavailable"
        finally:
            await db.rollback()
            await db.execute(
                delete(ModelCatalogEntry).where(ModelCatalogEntry.model_id == model_id)
            )
            await db.commit()


class TestProviderBackfill:
    """Review: before HRP-1242 pinning a model was the only way onto another
    provider. Those rows get the model's provider, so picking a preset keeps
    the workspace on it instead of the platform default."""

    async def test_backfill_classifies_like_the_provider_registry(
        self, db: AsyncSession
    ) -> None:
        from app.modules.company.models import Tenant
        from migrations.versions.hrp1242aiprov_tenant_ai_settings_provider import (
            BACKFILL_SQL,
        )
        from sqlalchemy import text

        models = [
            "claude-opus-4-8",
            "gemini-2.5-pro",
            "gpt-4o",
            "o3-mini",
            "gpt://b1gtenant/yandexgpt/latest",
            "yandexgpt-lite",
            "qwen-local-7b",
        ]
        ids = []
        for model in models:
            tenant = Tenant(
                name=f"bf-{uuid.uuid4().hex[:6]}", slug=f"bf-{uuid.uuid4().hex[:8]}"
            )
            db.add(tenant)
            await db.flush()
            row = TenantAISettings(
                tenant_id=tenant.id, effort_level="custom", llm_model=model
            )
            db.add(row)
            await db.flush()
            ids.append(row.id)
        await db.commit()

        await db.execute(text(BACKFILL_SQL))
        await db.commit()

        stored = {
            r.llm_model: r.llm_provider
            for r in (
                await db.execute(
                    select(TenantAISettings).where(TenantAISettings.id.in_(ids))
                )
            ).scalars()
        }
        assert stored == {model: providers.classify_model(model) for model in models}


class TestServiceReset:
    async def test_reset_returns_defaults(self, db: AsyncSession, tenant) -> None:
        with patch.object(settings, "yandex_api_key", "y-key"):
            await service.update(
                db,
                tenant.id,
                AISettingsUpdate(
                    effort_level="thorough",
                    company_context="Acme",
                    llm_model="claude-opus-4-8",
                    llm_provider="yandex",
                ),
            )
        row = await service.reset(db, tenant.id)
        assert row.effort_level == "balanced"
        assert row.content_language == "en"
        assert row.company_context is None
        assert row.llm_model is None
        assert row.llm_provider is None
        assert row.temperature == 0.3
        assert row.max_retries == 5


class TestEffectiveResolvers:
    async def test_effective_temperature_uses_preset_for_fast(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(db, tenant.id, AISettingsUpdate(effort_level="fast"))
        assert service.get_effective_temperature(row) == 0.5

    async def test_effective_temperature_uses_stored_for_custom(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(db, tenant.id, AISettingsUpdate(temperature=0.9))
        assert service.get_effective_temperature(row) == 0.9

    async def test_effective_model_uses_preset(self, db: AsyncSession, tenant) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(effort_level="thorough")
        )
        assert service.get_effective_model(row) == model_registry.ANTHROPIC_THOROUGH

    async def test_effective_model_uses_override(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(db, tenant.id, AISettingsUpdate(llm_model="gpt-4o"))
        assert service.get_effective_model(row) == "gpt-4o"
        assert service.get_effective_provider(row) == "openai"

    async def test_preset_after_a_custom_pick_runs_the_preset_model(
        self, db: AsyncSession, tenant
    ) -> None:
        # HRP-1240: picking a preset left the custom model stored, and it
        # kept the workspace on that model through a model refresh.
        row = await service.update(db, tenant.id, AISettingsUpdate(llm_model="gpt-4o"))
        assert row.effort_level == "custom"
        row = await service.update(
            db,
            tenant.id,
            AISettingsUpdate(effort_level="balanced", llm_model="claude-opus-4-8"),
        )
        assert row.llm_model is None
        assert service.get_effective_model(row) == model_registry.ANTHROPIC_BALANCED
        assert service.get_effective_provider(row) == "anthropic"


class TestSystemPromptExtras:
    async def test_language_directive_default_english(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.get_or_default(db, tenant.id)
        directive = service.build_language_directive(row)
        assert "English" in directive

    async def test_extras_include_company_context(
        self, db: AsyncSession, tenant
    ) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(company_context="Acme Corp")
        )
        extras = service.build_system_prompt_extras(row)
        assert any("Acme Corp" in part for part in extras)
        assert any("English" in part for part in extras)

    async def test_language_directive_german(self, db: AsyncSession, tenant) -> None:
        row = await service.update(
            db, tenant.id, AISettingsUpdate(content_language="de")
        )
        assert "German" in service.build_language_directive(row)

    async def test_language_directive_unknown_code_falls_back_to_english(
        self, db: AsyncSession, tenant
    ) -> None:
        # The DB CHECK is gone (HRP-480); a row carrying a code the service
        # does not know must still yield a safe English directive.
        row = await service.get_or_default(db, tenant.id)
        row.content_language = "xx"
        assert "English" in service.build_language_directive(row)

    async def test_to_read_dict_normalizes_unknown_language(
        self, db: AsyncSession, tenant
    ) -> None:
        # Same scenario at the read boundary: an out-of-contract value must
        # not break GET/PATCH via response_model validation.
        row = await service.get_or_default(db, tenant.id)
        row.content_language = "xx"
        assert service.to_read_dict(row)["content_language"] == "en"

    async def test_to_read_dict_says_whether_temperature_applies(
        self, db: AsyncSession, tenant
    ) -> None:
        # HRP-1241: a local model still takes temperature, the current
        # balanced tier model does not.
        row = await service.get_or_default(db, tenant.id)
        assert service.to_read_dict(row)["effective_temperature_applies"] is False
        row.effort_level = "custom"
        row.llm_model = "qwen2.5-72b"
        assert service.to_read_dict(row)["effective_temperature_applies"] is True

    async def test_temperature_applies_follows_the_dispatch_target(
        self, db: AsyncSession, tenant
    ) -> None:
        # HRP-1241: an id no provider owns goes to the platform default —
        # OpenAI here, where it gets the reasoning shape and no temperature
        # — and behind the workspace's own local server it gets one.
        model = f"qwen-local-{uuid.uuid4().hex[:6]}"
        row = await service.get_or_default(db, tenant.id)
        row.effort_level = "custom"
        row.llm_model = model
        db.add(row)
        await db.commit()
        with (
            patch.object(settings, "llm_provider", "openai"),
            patch.object(settings, "openai_api_key", "sk-platform"),
        ):
            projected = await service.to_read_dict_async(db, row)
            assert projected["effective_model"] == model
            assert projected["effective_temperature_applies"] is False

            db.add(
                LLMProviderConfig(
                    tenant_id=tenant.id,
                    provider="openai_compatible",
                    model=model,
                    is_active=True,
                    settings={"base_url": "http://ollama.internal:11434/v1"},
                )
            )
            await db.commit()
            projected = await service.to_read_dict_async(db, row)
            assert projected["effective_temperature_applies"] is True


class TestUniqueConstraint:
    async def test_duplicate_tenant_row_rejected(
        self, db: AsyncSession, tenant
    ) -> None:
        # A saved row, not a read — reads no longer create one (HRP-628).
        await service.update(db, tenant.id, AISettingsUpdate(content_language="de"))
        duplicate = TenantAISettings(tenant_id=tenant.id)
        db.add(duplicate)
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()


# ---------------------------------------------------------------------------
# Router tests
# ---------------------------------------------------------------------------


class TestRouterGet:
    async def test_get_returns_defaults_without_configuring_the_tenant(
        self, auth_client: AsyncClient, db: AsyncSession, tenant
    ) -> None:
        """HRP-628: opening Settings -> AI must not decide anything.

        The GET used to persist a defaults row, which pinned
        ``content_language="en"`` on a tenant that never chose it — and
        the recruitment analysis then treated that as a deliberate
        answer instead of falling back to the vacancy language.
        """
        existing = await db.execute(
            select(TenantAISettings).where(TenantAISettings.tenant_id == tenant.id)
        )
        assert existing.scalar_one_or_none() is None

        resp = await auth_client.get("/api/admin/ai-settings")
        assert resp.status_code == 200
        body = resp.json()
        assert body["effort_level"] == "balanced"
        assert body["content_language"] == "en"
        assert body["effective_model"]  # any non-empty default
        # The projection still needs an id and timestamps to validate.
        assert body["id"] and body["created_at"] and body["updated_at"]

        after = await db.execute(
            select(TenantAISettings).where(TenantAISettings.tenant_id == tenant.id)
        )
        assert after.scalar_one_or_none() is None, (
            "a read must leave the tenant unconfigured"
        )


class TestRouterPatch:
    async def test_patch_sets_thorough(self, auth_client: AsyncClient) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"effort_level": "thorough"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["effort_level"] == "thorough"
        assert body["effective_temperature"] == 0.2
        assert body["effective_model"] == model_registry.ANTHROPIC_THOROUGH
        # HRP-1241: Opus 5.5 sets its own sampling.
        assert body["effective_temperature_applies"] is False

    async def test_temperature_applies_follows_the_effective_model(
        self, auth_client: AsyncClient
    ) -> None:
        # HRP-1241: GET and PATCH say whether the effective model takes
        # temperature — the current tier models do not, gpt-4o does.
        resp = await auth_client.get("/api/admin/ai-settings")
        assert resp.json()["effective_temperature_applies"] is False

        resp = await auth_client.patch(
            "/api/admin/ai-settings", json={"llm_model": "gpt-4o"}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["effective_model"] == "gpt-4o"
        assert body["effective_temperature_applies"] is True

        resp = await auth_client.post("/api/admin/ai-settings/reset")
        assert resp.json()["effective_temperature_applies"] is False

    async def test_preset_runs_name_what_each_tier_runs(
        self, auth_client: AsyncClient
    ) -> None:
        # HRP-1241: the page decides the temperature control by the model a
        # tier really runs for the workspace, not by the provider filter.
        resp = await auth_client.get("/api/admin/ai-settings")
        runs = resp.json()["preset_runs"]
        assert runs == {
            "fast": {
                "model": model_registry.ANTHROPIC_FAST,
                "accepts_temperature": False,
            },
            "balanced": {
                "model": model_registry.ANTHROPIC_BALANCED,
                "accepts_temperature": False,
            },
            "thorough": {
                "model": model_registry.ANTHROPIC_THOROUGH,
                "accepts_temperature": False,
            },
        }

    async def test_patch_provider_is_saved_and_read_back(
        self, auth_client: AsyncClient
    ) -> None:
        # HRP-1242: the provider picked on the page survives the save — the
        # projection, its preset runs and a fresh GET all carry it.
        with patch.object(settings, "yandex_api_key", "y-key"):
            resp = await auth_client.patch(
                "/api/admin/ai-settings",
                json={"llm_provider": "yandex", "temperature": 0.4},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["llm_provider"] == "yandex"
            assert body["effective_provider"] == "yandex"
            assert body["effective_model"] == model_registry.YANDEX_BALANCED
            assert body["preset_runs"]["fast"]["model"] == model_registry.YANDEX_FAST

            again = (await auth_client.get("/api/admin/ai-settings")).json()
            assert again["llm_provider"] == "yandex"
            assert again["effective_provider"] == "yandex"

    async def test_patch_unknown_provider_rejected(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings", json={"llm_provider": "openai_compatible"}
        )
        assert resp.status_code == 422

    async def test_patch_temperature_flips_to_custom(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"temperature": 0.7},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["effort_level"] == "custom"
        assert body["temperature"] == 0.7

    async def test_patch_temperature_out_of_range_rejected(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"temperature": 1.5},
        )
        assert resp.status_code == 422

    async def test_patch_max_retries_out_of_range_rejected(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"max_retries": 99},
        )
        assert resp.status_code == 422

    async def test_patch_unsupported_language_rejected(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"content_language": "fr"},
        )
        assert resp.status_code == 422

    async def test_patch_content_language_de_accepted(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"content_language": "de"},
        )
        assert resp.status_code == 200
        assert resp.json()["content_language"] == "de"

        resp = await auth_client.get("/api/admin/ai-settings")
        assert resp.json()["content_language"] == "de"

    async def test_patch_company_context_too_long_rejected(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"company_context": "a" * 2001},
        )
        assert resp.status_code == 422


class TestRouterReset:
    async def test_reset_returns_defaults(self, auth_client: AsyncClient) -> None:
        await auth_client.patch(
            "/api/admin/ai-settings",
            json={"effort_level": "thorough", "company_context": "Acme"},
        )
        resp = await auth_client.post("/api/admin/ai-settings/reset")
        assert resp.status_code == 200
        body = resp.json()
        assert body["effort_level"] == "balanced"
        assert body["company_context"] is None


class TestRouterPresets:
    async def test_presets_lists_three_tiers(self, auth_client: AsyncClient) -> None:
        resp = await auth_client.get("/api/admin/ai-settings/presets")
        assert resp.status_code == 200
        names = {p["name"] for p in resp.json()}
        assert names == {"fast", "balanced", "thorough"}


class TestRouterModels:
    async def test_models_returns_whitelist(self, auth_client: AsyncClient) -> None:
        resp = await auth_client.get("/api/admin/ai-settings/models")
        assert resp.status_code == 200
        body = resp.json()
        assert isinstance(body, list)
        assert body, "whitelist must not be empty"
        for entry in body:
            assert {
                "provider",
                "model",
                "label",
                "credit_multiplier",
                "accepts_temperature",
            } <= entry.keys()
            assert entry["provider"] in ("anthropic", "openai", "gemini", "yandex")
            assert isinstance(entry["credit_multiplier"], (int, float))
            assert entry["accepts_temperature"] is providers.accepts_temperature(
                entry["model"]
            )

    async def test_get_settings_exposes_effective_credit_multiplier(
        self, auth_client: AsyncClient
    ) -> None:
        resp = await auth_client.get("/api/admin/ai-settings")
        assert resp.status_code == 200
        body = resp.json()
        assert "effective_credit_multiplier" in body
        assert isinstance(body["effective_credit_multiplier"], (int, float))

    async def test_patch_unknown_model_rejected(self, auth_client: AsyncClient) -> None:
        resp = await auth_client.patch(
            "/api/admin/ai-settings",
            json={"llm_model": "totally-fake-model"},
        )
        assert resp.status_code == 422


class TestRouterAuthorization:
    @pytest_asyncio.fixture
    async def non_admin_client(self, client: AsyncClient, db: AsyncSession, tenant):
        from app.modules.auth.models import User

        u = User(
            email=f"viewer-{uuid.uuid4().hex[:8]}@test.com",
            password_hash=hash_password("testpass123"),
            first_name="View",
            last_name="Only",
            tenant_id=tenant.id,
        )
        db.add(u)
        await db.commit()
        await db.refresh(u)
        token = create_access_token(str(u.id), str(tenant.id))
        client.headers["Authorization"] = f"Bearer {token}"
        return client

    async def test_get_forbidden_for_non_admin(
        self, non_admin_client: AsyncClient
    ) -> None:
        resp = await non_admin_client.get("/api/admin/ai-settings")
        assert resp.status_code == 403

    async def test_patch_forbidden_for_non_admin(
        self, non_admin_client: AsyncClient
    ) -> None:
        resp = await non_admin_client.patch(
            "/api/admin/ai-settings",
            json={"effort_level": "fast"},
        )
        assert resp.status_code == 403
