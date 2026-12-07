import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models import BaseModel, TenantMixin


class Tenant(BaseModel):
    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )

    # GF10: Company profile fields
    industry: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company_size: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # 1-10, 11-50, 51-200, 201-500, 501-1000, 1001-5000, 5000+
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # GF10: Company logo
    logo_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("files.id", ondelete="SET NULL"),
        nullable=True,
    )

    # H3: Onboarding wizard
    onboarding_completed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    # i18n (F0): tenant-default interface locale, ISO 639-1, chosen from
    # the deployment's AVAILABLE_LOCALES on the onboarding "Language" step.
    # NULL → deployment DEFAULT_LOCALE. Per-user User.language overrides it.
    default_locale: Mapped[str | None] = mapped_column(String(10), nullable=True)

    # HRP-1066: the company's country, ISO 3166-1 alpha-2 upper case, one of
    # ``REGIONS`` (company/schemas.py). It picks regional reference sets
    # (education levels); data residency is not driven by it. NULL = not set.
    region: Mapped[str | None] = mapped_column(String(2), nullable=True)

    # R4b: Recruitment branding overrides (accent, watermark, palette JSON)
    recruitment_branding: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # R4c: Recruitment onboarding wizard state — JSONB blob with shape
    # ``{"step": <wizard step>, "dismissed_at": iso, "demo_seeded_at": iso}``.
    # Wizard step values: welcome, vacancy_created, candidate_invited,
    # interview_scheduled, report_reviewed, done.
    recruitment_onboarding: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # HRP-265: per-tenant assessment matrix settings — currently
    # ``{"divergence_threshold": <float>}`` driving the M vs AI gap
    # highlighting in the Compact matrix / Canvas. Lives in JSONB so
    # HRP-206b/c can extend with toolbar defaults without new migrations.
    recruitment_matrix_settings: Mapped[dict | None] = mapped_column(
        JSONB, nullable=True
    )

    # HRP-249 (D1): public-demo sandbox lifecycle. ``is_demo`` flags a
    # throw-away tenant; ``expires_at`` is the hard TTL; ``last_active_at``
    # is a sliding inactivity stamp updated (debounced) by the auth dep.
    # The cleanup beat task purges rows whose ``expires_at`` is in the past
    # or whose ``last_active_at`` is older than
    # ``DEMO_INACTIVITY_TTL_SECONDS``. All three are nullable so non-demo
    # tenants stay untouched.
    is_demo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # HRP-623: show the grade on directory cards colleagues can open. Off by
    # default — some tenants read grade as compensation data, so it is a
    # tenant decision rather than a product one.
    directory_show_grades: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    # W6 (decision 2026-09-11): the one hourly rate the Coverage ROI is
    # priced at. No GEO benchmark behind it - the company types its own.
    # Currency as on ``vacancies.salary_currency`` (ISO code, free text).
    hourly_rate: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    hourly_rate_currency: Mapped[str | None] = mapped_column(String(10), nullable=True)

    # HRP-808: per-tenant branding on top of the site's env branding, set by
    # the platform admin only. ``brand_theme`` names a preset from the
    # frontend's lib/brand-themes.ts; NULL theme/accent inherit the site.
    hide_platform_logo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    hide_app_version: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    brand_theme: Mapped[str | None] = mapped_column(String(32), nullable=True)
    brand_accent_color: Mapped[str | None] = mapped_column(String(7), nullable=True)

    # HRP-1005: the platform admin's adjustment of the instance's AI processor
    # list for this tenant — {"jev": true, "openai": false}; NULL = the
    # instance list as is. ai_own_keys_only cuts the tenant off platform keys
    # entirely: only its own BYOK keys work.
    ai_processor_overrides: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ai_own_keys_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )

    divisions: Mapped[list[Division]] = relationship(back_populates="tenant")
    activity_fields: Mapped[list[CompanyActivityField]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )


class Division(BaseModel, TenantMixin):
    __tablename__ = "divisions"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # HRP-1281: a key of ``subject_areas.SUBJECT_AREAS``; null - the nearest
    # parent's area applies.
    subject_area: Mapped[str | None] = mapped_column(String(40), nullable=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("divisions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    manager_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "employees.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_divisions_manager_id",
        ),
        nullable=True,
        index=True,
    )

    deputy_manager_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "employees.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_divisions_deputy_manager_id",
        ),
        nullable=True,
        index=True,
    )

    parent: Mapped[Division | None] = relationship(
        remote_side="Division.id", back_populates="children"
    )
    children: Mapped[list[Division]] = relationship(back_populates="parent")
    tenant: Mapped[Tenant] = relationship(back_populates="divisions")
    manager = relationship("Employee", foreign_keys=[manager_id], lazy="selectin")
    deputy_manager = relationship(
        "Employee", foreign_keys=[deputy_manager_id], lazy="selectin"
    )


class SpecializationDivision(BaseModel, TenantMixin):
    """Links a specialization (dictionary_item) to a division."""

    __tablename__ = "specialization_divisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "division_id",
            "specialization_id",
            name="uq_spec_div_tenant",
        ),
    )

    division_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("divisions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    specialization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("dictionary_items.id", ondelete="CASCADE"),
        nullable=False,
    )

    division = relationship("Division", lazy="selectin")
    specialization = relationship("DictionaryItem", lazy="selectin")


# --- GF10: Company Activity Fields ---


class CompanyActivityField(BaseModel, TenantMixin):
    """Links a tenant to activity fields (business sectors)."""

    __tablename__ = "company_activity_fields"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "activity_field_id",
            name="uq_company_activity_field",
        ),
    )

    activity_field_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("dictionary_items.id", ondelete="CASCADE"),
        nullable=False,
    )

    tenant: Mapped[Tenant] = relationship(back_populates="activity_fields")
    activity_field = relationship("DictionaryItem", lazy="selectin")


# --- HRP-820: tenant section x role access matrix ---


class TenantSectionSetting(Base):
    """HRP-820: a section hidden from every role. Deviations only - no row
    means the section is shown."""

    __tablename__ = "tenant_section_settings"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    section: Mapped[str] = mapped_column(String(32), primary_key=True)
    hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")


class TenantSectionAccess(Base):
    """HRP-820: one cell of the section x role matrix that differs from
    the default in ``app.core.sections``. Codes are strings, not enums: a
    new section needs no type migration, unknown codes are dropped on read."""

    __tablename__ = "tenant_section_access"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    section: Mapped[str] = mapped_column(String(32), primary_key=True)
    role_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    level: Mapped[str] = mapped_column(String(8), nullable=False)


class TenantSectionAccessLog(BaseModel, TenantMixin):
    """HRP-820: one row per saved matrix - the diff against the previous
    state, ``{"<section>": {"hidden": [old, new], "roles": {"hr": [old, new]}}}``."""

    __tablename__ = "tenant_section_access_log"

    changed_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    diff: Mapped[dict] = mapped_column(JSONB, nullable=False)
