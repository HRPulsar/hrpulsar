"""HRP-690: vacancy profile / individual questions honor the content language.

The tenant's AI content language used to reach the prompt only as a bare
ISO code ("Respond in ru language") buried under kilobytes of English JSON
exemplars — the model answered in English anyway. The fix injects the
named-language directive (HRP-541 pattern) into the system prompt and the
tail of the user prompt.
"""

import uuid
from datetime import UTC, datetime

import pytest
from app.modules.ai_settings.models import TenantAISettings
from app.modules.ai_settings.service import language_directive
from app.modules.company.models import Tenant
from app.modules.recruitment import ai_service, vacancy_profile_service
from app.modules.recruitment.models import (
    Vacancy,
    VacancyProfile,
    VacancyProfileSession,
)
from app.modules.recruitment.schemas import VacancyProfileUpdate
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture(autouse=True)
def _ru_offered(monkeypatch):
    """A Russian-speaking white-label installation: since HRP-1249 ru is
    the content language only where AVAILABLE_LOCALES lists it."""
    from app.config import settings

    monkeypatch.setattr(settings, "available_locales", "ru,en")


def test_language_directive_names_the_language() -> None:
    assert "Generate ALL content in Russian" in language_directive("ru")
    assert "Generate ALL content in German" in language_directive("de")
    # Unknown / missing codes fall back to English.
    assert "Generate ALL content in English" in language_directive("xx")
    assert "Generate ALL content in English" in language_directive(None)


async def test_generate_vacancy_profile_carries_directive(monkeypatch) -> None:
    captured: dict = {}

    async def fake_generate_json(prompt, **kwargs):
        captured["prompt"] = prompt
        captured["system"] = kwargs["system"]
        return {"competences": []}

    monkeypatch.setattr(ai_service, "generate_json", fake_generate_json)

    await ai_service.generate_vacancy_profile(
        {"title": "Dev", "vacancy_id": "v1", "language": "ru"}
    )

    assert "Generate ALL content in Russian" in captured["system"]
    assert "Generate ALL content in Russian" in captured["prompt"]
    assert "Respond in ru language" not in captured["prompt"]


async def test_generate_individual_questions_carries_directive(monkeypatch) -> None:
    captured: dict = {}

    async def fake_generate_json(prompt, **kwargs):
        captured["prompt"] = prompt
        captured["system"] = kwargs["system"]
        return []

    monkeypatch.setattr(ai_service, "generate_json", fake_generate_json)

    await ai_service.generate_individual_questions(
        {"first_name": "A"}, {"competences": []}, "Dev", language="ru"
    )

    assert "Generate ALL content in Russian" in captured["system"]
    assert "Generate ALL content in Russian" in captured["prompt"]
    assert "Respond in ru language" not in captured["prompt"]


# ---------------------------------------------------------------------------
# HRP-702: the column has to agree with the language the content is in.
#
# HRP-690 routed the generated *content* through resolve_analysis_language,
# but ``VacancyProfile.language`` was still stamped from ``vacancy.language
# or "en"`` — so a profile generated in Russian was recorded as English, and
# every consumer of the column (regeneration, export, report heading) would
# act on the wrong value.
# ---------------------------------------------------------------------------


async def _tenant(db: AsyncSession, content_language: str | None) -> Tenant:
    suffix = uuid.uuid4().hex[:6]
    tenant = Tenant(name=f"Prof {suffix}", slug=f"prof-{suffix}", is_demo=False)
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)
    if content_language is not None:
        db.add(TenantAISettings(tenant_id=tenant.id, content_language=content_language))
        await db.commit()
    return tenant


async def _vacancy(db: AsyncSession, tenant: Tenant, language: str | None) -> Vacancy:
    vacancy = Vacancy(
        tenant_id=tenant.id, title=f"Backend {uuid.uuid4().hex[:4]}", language=language
    )
    db.add(vacancy)
    await db.commit()
    await db.refresh(vacancy)
    return vacancy


async def _apply(db: AsyncSession, tenant: Tenant, vacancy: Vacancy) -> dict:
    """Run the Review-for-save apply path once."""
    session_row = VacancyProfileSession(
        tenant_id=tenant.id,
        vacancy_id=vacancy.id,
        status="ready",
        started_at=datetime.now(UTC),
    )
    db.add(session_row)
    await db.commit()
    await db.refresh(session_row)
    return await vacancy_profile_service.apply_profile_session(
        db,
        tenant.id,
        vacancy.id,
        session_row.id,
        VacancyProfileUpdate(profile_data={"competences": []}),
    )


@pytest.mark.asyncio
async def test_apply_stamps_the_content_language_not_the_vacancy_language(
    db: AsyncSession,
):
    """The reported case: profile written in Russian, column said "en"."""
    tenant = await _tenant(db, "ru")
    vacancy = await _vacancy(db, tenant, "en")

    applied = await _apply(db, tenant, vacancy)

    assert applied["language"] == "ru"
    row = (
        await db.execute(
            select(VacancyProfile).where(VacancyProfile.vacancy_id == vacancy.id)
        )
    ).scalar_one()
    assert row.language == "ru"


@pytest.mark.asyncio
async def test_apply_restamps_an_existing_profile(db: AsyncSession):
    """Re-apply is a regeneration: the row is written in the language of
    the day, so the column must move with it instead of keeping whatever
    the first apply left behind."""
    tenant = await _tenant(db, "ru")
    vacancy = await _vacancy(db, tenant, "en")
    first = await _apply(db, tenant, vacancy)
    assert first["language"] == "ru"

    settings_row = (
        await db.execute(
            select(TenantAISettings).where(TenantAISettings.tenant_id == tenant.id)
        )
    ).scalar_one()
    settings_row.content_language = "de"
    await db.commit()

    second = await _apply(db, tenant, vacancy)
    assert second["version"] == first["version"] + 1
    assert second["language"] == "de"


@pytest.mark.asyncio
async def test_apply_falls_back_to_the_vacancy_then_to_english(db: AsyncSession):
    """Same priority chain as the generated content itself."""
    no_settings = await _tenant(db, None)
    vacancy = await _vacancy(db, no_settings, "de")
    assert (await _apply(db, no_settings, vacancy))["language"] == "de"

    bare = await _tenant(db, None)
    bare_vacancy = await _vacancy(db, bare, None)
    assert (await _apply(db, bare, bare_vacancy))["language"] == "en"


@pytest.mark.asyncio
async def test_generation_prompts_in_the_language_apply_records(
    db: AsyncSession, user, monkeypatch
):
    """The generator's half of the same decision, on the first run and on a
    re-generation after the content language changed."""
    tenant = await _tenant(db, "ru")
    vacancy = await _vacancy(db, tenant, "en")
    prompted: list[str] = []

    async def fake_generate_vacancy_profile(vacancy_data, **_kwargs):
        prompted.append(vacancy_data["language"])
        return {"competences": []}

    monkeypatch.setattr(
        ai_service, "generate_vacancy_profile", fake_generate_vacancy_profile
    )

    async def _generate_and_apply() -> str:
        generated = await vacancy_profile_service.generate_profile_now(
            db, tenant.id, user.id, vacancy.id
        )
        applied = await vacancy_profile_service.apply_profile_session(
            db,
            tenant.id,
            vacancy.id,
            generated["session_id"],
            VacancyProfileUpdate(profile_data={"competences": []}),
        )
        return applied["language"]

    assert await _generate_and_apply() == "ru"
    settings_row = (
        await db.execute(
            select(TenantAISettings).where(TenantAISettings.tenant_id == tenant.id)
        )
    ).scalar_one()
    settings_row.content_language = "de"
    await db.commit()
    assert await _generate_and_apply() == "de"
    assert prompted == ["ru", "de"]
