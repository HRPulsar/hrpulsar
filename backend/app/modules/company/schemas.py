from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field

from app.modules.company.subject_areas import SubjectArea

# --- Tenant ---


class TenantRead(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    is_active: bool
    industry: str | None = None
    company_size: str | None = None
    website: str | None = None
    description: str | None = None
    logo_file_id: uuid.UUID | None = None
    onboarding_completed: bool = False
    # i18n (F0): tenant-default interface locale; None → deployment default.
    default_locale: str | None = None
    # HRP-1066: ISO 3166-1 alpha-2 country; None = not specified.
    region: str | None = None
    # HRP-623: whether colleagues see the grade on a directory card.
    directory_show_grades: bool = False
    # W6: the hourly rate the Coverage ROI is priced at, and its currency.
    hourly_rate: float | None = None
    hourly_rate_currency: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class TenantUpdate(BaseModel):
    name: str | None = None
    slug: str | None = None


# --- GF10: Company Profile ---


COMPANY_SIZES = ["1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5000+"]

# HRP-1066: the ISO 3166-1 alpha-2 codes a company region may take. The
# frontend Region select offers a copy (frontend/src/lib/regions.ts, held in
# step by regions-parity.test.ts); country names come from Intl there.
REGIONS = frozenset(
    """
    AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ
    BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR
    CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
    GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU
    ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ
    LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ
    MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF
    PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI
    SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR
    TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
    """.split()  # noqa: SIM905 - as a list literal it would run to 249 lines
)


class CompanyProfileUpdate(BaseModel):
    industry: str | None = Field(default=None, max_length=255)
    company_size: str | None = Field(
        default=None, pattern="^(1-10|11-50|51-200|201-500|501-1000|1001-5000|5000\\+)$"
    )
    website: str | None = Field(default=None, max_length=500)
    description: str | None = None
    # Interface locale from AVAILABLE_LOCALES (validated in the service);
    # written by the onboarding "Language" step and company settings.
    default_locale: str | None = Field(default=None, max_length=10)
    # HRP-1066: a code from REGIONS (checked in the service); null clears it.
    region: str | None = Field(default=None, pattern="^[A-Z]{2}$")
    # HRP-623: admin-only toggle for grades on directory cards.
    directory_show_grades: bool | None = None
    # W6: the Coverage ROI rate. An explicit null clears it; the currency
    # is free text like ``vacancies.salary_currency``.
    hourly_rate: float | None = Field(default=None, ge=0, le=100_000)
    hourly_rate_currency: str | None = Field(default=None, max_length=10)


class CompanyProfileRead(TenantRead):
    logo_url: str | None = None
    activity_fields: list[ActivityFieldRead] = []


class LogoUrlIn(BaseModel):
    """HRP-53: import a company logo from a public URL."""

    url: AnyHttpUrl


class ActivityFieldRead(BaseModel):
    id: uuid.UUID
    activity_field_id: uuid.UUID
    title: str | None = None
    tenant_id: uuid.UUID
    created_at: datetime

    model_config = {"from_attributes": True}


class ActivityFieldAdd(BaseModel):
    activity_field_id: uuid.UUID


# --- Division ---


class DivisionCreate(BaseModel):
    name: str = Field(max_length=255)
    description: str | None = Field(default=None, max_length=500)
    subject_area: SubjectArea | None = None
    parent_id: uuid.UUID | None = None
    manager_id: uuid.UUID | None = None
    deputy_manager_id: uuid.UUID | None = None


class DivisionUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=500)
    subject_area: SubjectArea | None = None
    parent_id: uuid.UUID | None = None
    manager_id: uuid.UUID | None = None
    deputy_manager_id: uuid.UUID | None = None


class PendingRoleDowngrade(BaseModel):
    employee_id: uuid.UUID
    user_id: uuid.UUID
    current_role: str
    user_name: str | None = None
    # HRP-196: per ticket §5 the previous manager is auto-downgraded to
    # Employee on losing their last division. `downgraded=True` lets the
    # client show a one-shot toast ("N managers downgraded to employee")
    # without a confirm dialog.
    downgraded: bool = False


class RoleUpgrade(BaseModel):
    # HRP-196: emitted when an Employee is just installed as Manager or
    # Deputy Manager so the client can show a "promoted to Manager" toast
    # without forcing the operator to navigate elsewhere to verify.
    employee_id: uuid.UUID
    user_id: uuid.UUID
    new_role: str
    user_name: str | None = None


class DivisionRead(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    subject_area: str | None = None
    parent_id: uuid.UUID | None
    manager_id: uuid.UUID | None = None
    manager_name: str | None = None
    deputy_manager_id: uuid.UUID | None = None
    deputy_manager_name: str | None = None
    tenant_id: uuid.UUID
    created_at: datetime
    pending_role_downgrade: list[PendingRoleDowngrade] = Field(default_factory=list)
    role_upgrades: list[RoleUpgrade] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class DivisionTree(DivisionRead):
    children: list[DivisionTree] = []
    # HRP-942: people in the division and everything under it - active and
    # on leave, the statuses the directory lists.
    employee_count: int = 0


class DivisionScopeItem(BaseModel):
    """Compact division reference returned by ``GET /api/divisions/scope``."""

    id: uuid.UUID
    name: str

    model_config = {"from_attributes": True}


# --- GF7: Specialization-Division ---


class SpecializationDivisionCreate(BaseModel):
    specialization_id: uuid.UUID


class SpecializationDivisionRead(BaseModel):
    id: uuid.UUID
    division_id: uuid.UUID
    specialization_id: uuid.UUID
    specialization_title: str | None = None
    tenant_id: uuid.UUID
    created_at: datetime

    model_config = {"from_attributes": True}


# --- H3: Onboarding ---


class OnboardingStatusRead(BaseModel):
    needs_onboarding: bool
    onboarding_completed: bool
    employee_count: int
    division_count: int
    has_invitations: bool


# --- Section access (HRP-820) ---

SectionLevel = Literal["none", "view", "manage"]


class SectionAccessRow(BaseModel):
    code: str
    hidden: bool = False
    levels: dict[str, SectionLevel] = {}


class SectionAccessUpdate(BaseModel):
    """The whole matrix as the screen shows it; a section left out resets."""

    sections: list[SectionAccessRow]


class SectionAccessSectionRead(BaseModel):
    code: str
    hidden: bool
    admin_locked: bool
    never_hidden: bool
    # HRP-831: role code -> the most that role may get here; absent = manage.
    ceilings: dict[str, SectionLevel]
    defaults: dict[str, SectionLevel]
    levels: dict[str, SectionLevel]


class SectionAccessRead(BaseModel):
    roles: list[str]
    sections: list[SectionAccessSectionRead]
