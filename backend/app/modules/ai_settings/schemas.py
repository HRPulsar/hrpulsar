import uuid
from datetime import datetime
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import settings

# Every code the AI can write in. Which of them an installation offers is
# ``offered_content_languages()``.
ContentLanguage = Literal["en", "de", "ru"]
# Offered on every installation. The rest (ru, enterprise-only) only where
# AVAILABLE_LOCALES lists them.
CORE_CONTENT_LANGUAGES = ("en", "de")
EffortLevel = Literal["fast", "balanced", "thorough", "custom"]
LLMProvider = Literal["anthropic", "openai", "gemini", "yandex"]


def offered_content_languages() -> list[str]:
    """AI content languages this installation offers (HRP-1249).

    The core set everywhere; an enterprise-only language only where
    AVAILABLE_LOCALES lists it - the same narrowing the interface locales
    get, so a white-label installation with ru in AVAILABLE_LOCALES offers
    Russian and HRPulsar does not. Mirrors ``getContentLanguages()`` on the
    frontend.
    """
    available = settings.available_locales_list
    return [
        code
        for code in get_args(ContentLanguage)
        if code in CORE_CONTENT_LANGUAGES or code in available
    ]


def offered_content_language(code: str | None) -> str | None:
    """The stored content language when this installation offers it, else
    ``None`` - read exactly like a workspace that never chose one.

    HRP-1249: the one read-time rule for every path that reads the content
    language. A value saved while it was offered (ru on HRPulsar before the
    option was removed) stays in the database untouched and reads as the
    default.
    """
    return code if code in offered_content_languages() else None


class PresetRun(BaseModel):
    """What one effort preset runs for this workspace (HRP-1241)."""

    model: str
    accepts_temperature: bool


class AISettingsRead(BaseModel):
    """Stored row + effective values resolved through the active preset."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID

    content_language: ContentLanguage
    effort_level: EffortLevel
    llm_model: str | None
    # HRP-1242: null = the platform default provider.
    llm_provider: str | None
    temperature: float
    max_retries: int
    company_context: str | None

    effective_model: str
    # Plain str: discovered/local providers (HRP-465) are not a closed set.
    effective_provider: str
    effective_temperature: float
    # HRP-1241: False when the effective model sets its own sampling, so
    # ``effective_temperature`` is not sent with generation.
    effective_temperature_applies: bool
    effective_max_retries: int
    effective_credit_multiplier: float
    # HRP-1241: fast/balanced/thorough → the model an unpinned workspace
    # runs on that tier, after the catalog and processor checks.
    preset_runs: dict[str, PresetRun]

    created_at: datetime
    updated_at: datetime


class AISettingsUpdate(BaseModel):
    """All fields optional — null means "leave as is"."""

    content_language: ContentLanguage | None = None
    effort_level: EffortLevel | None = None
    llm_model: str | None = Field(default=None, max_length=100)
    # HRP-1242: the provider the presets run on; an explicit null returns
    # the workspace to the platform default.
    llm_provider: LLMProvider | None = None
    temperature: float | None = Field(default=None, ge=0, le=1)
    max_retries: int | None = Field(default=None, ge=1, le=10)
    company_context: str | None = Field(default=None, max_length=2000)

    @field_validator("content_language")
    @classmethod
    def _content_language_offered(cls, value: str | None) -> str | None:
        # HRP-1249: only what the select offers can be saved. Constant
        # English message - reverse-mapped onto
        # ``errors.validation.content_language_not_offered``.
        if value is not None and offered_content_language(value) is None:
            raise ValueError("This AI content language is not offered here")
        return value


class EffortPresetRead(BaseModel):
    """One preset row for the GET /presets endpoint."""

    name: EffortLevel
    description: str
    temperature: float
    max_retries: int
    models: dict[LLMProvider, str]


class AllowedModelRead(BaseModel):
    """One whitelist row for the GET /models endpoint."""

    # Plain str: discovered/local providers (HRP-465) are not a closed set.
    provider: str
    model: str
    label: str
    credit_multiplier: float
    accepts_temperature: bool  # HRP-1241


class ProviderStatusRead(BaseModel):
    """One provider row for the GET /providers endpoint (HRP-465)."""

    provider: str
    label: str
    configured: bool
    source: Literal["global", "byok", "local"] | None
    supports_local: bool
    # State of the tenant's stored key for this provider, when there is
    # one (HRP-514): ``decrypt_failed`` means the row exists but its
    # ciphertext is unreadable, so generation silently uses the platform
    # key — the UI must not present it as BYOK.
    key_status: Literal["ok", "decrypt_failed"] | None = None
    blocked: bool = False


class ProcessorRead(BaseModel):
    """One outside company this workspace's data reaches on platform keys."""

    name: str
    label: str
