"""HRP-1249: Russian is not offered as the AI content language on HRPulsar.

An enterprise-only content language (ru) is offered only where the
installation lists it in AVAILABLE_LOCALES - the Russian white-label
installation ("ru,en"), not the HRPulsar SaaS ("de,en"). Saving it elsewhere
is a 422; a workspace that saved it while it was offered reads the default on
every path (settings GET, the prompt directive, the recruitment resolver, the
transcription hint) and its stored value is left alone.
"""

from __future__ import annotations

import uuid

import pytest
from app.config import settings
from app.core.i18n import validation_key_for_message
from app.modules.ai_settings import service
from app.modules.ai_settings.models import TenantAISettings
from app.modules.ai_settings.schemas import (
    AISettingsUpdate,
    offered_content_language,
    offered_content_languages,
)
from app.modules.recruitment.analysis_language import resolve_analysis_language
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

HRPULSAR = "de,en"
RU_WHITE_LABEL = "ru,en"


@pytest.fixture
def locales(monkeypatch):
    def _set(available: str) -> None:
        monkeypatch.setattr(settings, "available_locales", available)

    return _set


async def _stored(db: AsyncSession, tenant_id: uuid.UUID, language: str) -> None:
    db.add(TenantAISettings(tenant_id=tenant_id, content_language=language))
    await db.commit()


async def _column(db: AsyncSession, tenant_id: uuid.UUID) -> str | None:
    return (
        await db.execute(
            select(TenantAISettings.content_language).where(
                TenantAISettings.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()


def test_offered_languages_follow_available_locales(locales) -> None:
    locales(HRPULSAR)
    assert offered_content_languages() == ["en", "de"]
    assert offered_content_language("ru") is None
    locales("en")
    # The core set does not depend on the interface locales.
    assert offered_content_languages() == ["en", "de"]
    locales(RU_WHITE_LABEL)
    assert offered_content_languages() == ["en", "de", "ru"]
    assert offered_content_language("ru") == "ru"


def test_update_schema_rejects_an_unoffered_language(locales) -> None:
    locales(HRPULSAR)
    with pytest.raises(ValidationError) as exc:
        AISettingsUpdate(content_language="ru")
    message = exc.value.errors()[0]["msg"].removeprefix("Value error, ")
    assert validation_key_for_message(message) == (
        "errors.validation.content_language_not_offered"
    )
    locales(RU_WHITE_LABEL)
    assert AISettingsUpdate(content_language="ru").content_language == "ru"


class TestWrite:
    async def test_patch_ru_is_422_on_hrpulsar(
        self, auth_client: AsyncClient, locales
    ) -> None:
        locales(HRPULSAR)
        resp = await auth_client.patch(
            "/api/admin/ai-settings", json={"content_language": "ru"}
        )
        assert resp.status_code == 422

    async def test_patch_ru_is_saved_where_ru_is_offered(
        self, auth_client: AsyncClient, locales
    ) -> None:
        locales(RU_WHITE_LABEL)
        resp = await auth_client.patch(
            "/api/admin/ai-settings", json={"content_language": "ru"}
        )
        assert resp.status_code == 200
        assert resp.json()["content_language"] == "ru"


class TestStoredRuReadsAsDefault:
    async def test_settings_get_returns_the_default(
        self, auth_client: AsyncClient, db: AsyncSession, tenant, locales
    ) -> None:
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")
        resp = await auth_client.get("/api/admin/ai-settings")
        assert resp.status_code == 200
        assert resp.json()["content_language"] == "en"
        assert await _column(db, tenant.id) == "ru"

    async def test_saving_other_fields_leaves_the_stored_value(
        self, auth_client: AsyncClient, db: AsyncSession, tenant, locales
    ) -> None:
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")
        resp = await auth_client.patch(
            "/api/admin/ai-settings", json={"company_context": "Retail"}
        )
        assert resp.status_code == 200
        assert resp.json()["content_language"] == "en"
        assert await _column(db, tenant.id) == "ru"

    async def test_generation_reads_the_default(
        self, db: AsyncSession, tenant, locales
    ) -> None:
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")
        row = await service.get_or_default(db, tenant.id)
        assert row.content_language == "en"
        assert "Generate ALL content in English" in (
            service.build_language_directive(row)
        )
        await db.commit()
        assert await _column(db, tenant.id) == "ru"

    async def test_recruitment_reads_it_as_no_answer(
        self, db: AsyncSession, tenant, locales
    ) -> None:
        """Same as a workspace that never chose: the vacancy language."""
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")

        class _Vacancy:
            language = "de"

        assert await resolve_analysis_language(db, tenant.id, _Vacancy()) == "de"
        assert await resolve_analysis_language(db, tenant.id, None) == "en"

    async def test_ru_installation_keeps_ru(
        self, db: AsyncSession, tenant, locales
    ) -> None:
        locales(RU_WHITE_LABEL)
        await _stored(db, tenant.id, "ru")
        row = await service.get_or_default(db, tenant.id)
        assert row.content_language == "ru"
        assert await resolve_analysis_language(db, tenant.id, None) == "ru"


class TestExplicitChoiceOverwritesStoredRu:
    """Review finding: the read-time default must not mask a write. Choosing
    English (or resetting) answered "en" while the column kept ru, so the
    recruitment resolver still read "never chose" (HRP-628)."""

    async def test_patch_english_is_saved(
        self, auth_client: AsyncClient, db: AsyncSession, tenant, locales
    ) -> None:
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")
        resp = await auth_client.patch(
            "/api/admin/ai-settings", json={"content_language": "en"}
        )
        assert resp.status_code == 200
        assert await _column(db, tenant.id) == "en"

        class _Vacancy:
            language = "de"

        # An explicit English beats the vacancy language.
        assert await resolve_analysis_language(db, tenant.id, _Vacancy()) == "en"

    async def test_reset_saves_the_default(
        self, auth_client: AsyncClient, db: AsyncSession, tenant, locales
    ) -> None:
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")
        resp = await auth_client.post("/api/admin/ai-settings/reset")
        assert resp.status_code == 200
        assert await _column(db, tenant.id) == "en"


class TestTranscriptionHint:
    """The speech-to-text hint is the tenant's content language when it is
    offered, else none (the provider detects) - driven through the real task
    up to the point the hint is computed."""

    class _Stop(Exception):
        pass

    async def _hint(self, db, tenant, user, monkeypatch) -> list[str | None]:
        from app.modules.recruitment import analysis_language, media_prep
        from app.modules.recruitment.models import (
            Candidate,
            CandidateVacancy,
            Interview,
            Vacancy,
        )
        from app.modules.recruitment.tasks import transcribe_interview_task
        from app.modules.storage.models import File

        from tests.conftest import TEST_DB_URL
        from tests.unit._consent import sign_consent

        monkeypatch.setattr(settings, "database_url", TEST_DB_URL)
        vacancy = Vacancy(tenant_id=tenant.id, title="Backend", language="de")
        candidate = Candidate(tenant_id=tenant.id, full_name="Ada Lovelace")
        db.add_all([vacancy, candidate])
        await db.flush()
        await sign_consent(db, tenant.id, candidate.id)
        cv = CandidateVacancy(
            tenant_id=tenant.id, vacancy_id=vacancy.id, candidate_id=candidate.id
        )
        media = File(
            tenant_id=tenant.id,
            name="interview.mp3",
            original_name="interview.mp3",
            path=f"tests/{uuid.uuid4()}.mp3",
            size=1,
            mime_type="audio/mpeg",
            uploaded_by=user.id,
        )
        db.add_all([cv, media])
        await db.flush()
        interview = Interview(
            tenant_id=tenant.id,
            candidate_vacancy_id=cv.id,
            audio_file_id=media.id,
            transcription_status="pending",
        )
        db.add(interview)
        await db.commit()

        monkeypatch.setattr(
            "app.modules.recruitment.transcription_service."
            "get_transcription_chain_sync",
            lambda *_a, **_k: [object()],
        )
        monkeypatch.setattr(
            "app.core.s3.get_presigned_url", lambda *_a, **_k: "http://media/x"
        )
        seen: list[str | None] = []
        real = analysis_language.transcription_language_sync

        def _spy(*args):
            seen.append(real(*args))
            return seen[-1]

        monkeypatch.setattr(analysis_language, "transcription_language_sync", _spy)

        def _stop(*_a, **_k):
            raise self._Stop

        monkeypatch.setattr(media_prep, "fetch_to_file", _stop)
        with pytest.raises(self._Stop):
            transcribe_interview_task.run(str(interview.id), str(tenant.id))
        return seen

    async def test_stored_ru_is_no_hint_on_hrpulsar(
        self, db: AsyncSession, tenant, user, locales, monkeypatch
    ) -> None:
        locales(HRPULSAR)
        await _stored(db, tenant.id, "ru")
        assert await self._hint(db, tenant, user, monkeypatch) == [None]

    async def test_ru_installation_hints_ru(
        self, db: AsyncSession, tenant, user, locales, monkeypatch
    ) -> None:
        locales(RU_WHITE_LABEL)
        await _stored(db, tenant.id, "ru")
        assert await self._hint(db, tenant, user, monkeypatch) == ["ru"]


def test_demo_never_pins_an_unoffered_language(monkeypatch, locales) -> None:
    """The demo seed pins DEFAULT_LOCALE, which config keeps inside
    AVAILABLE_LOCALES - so HRPulsar's demo gets en, the ru installation's ru."""
    from app.modules.demo.service import _demo_content_language

    locales(HRPULSAR)
    monkeypatch.setattr(settings, "default_locale", "en")
    assert _demo_content_language() == "en"
    locales(RU_WHITE_LABEL)
    monkeypatch.setattr(settings, "default_locale", "ru")
    language = _demo_content_language()
    assert language == "ru" and offered_content_language(language) == "ru"
