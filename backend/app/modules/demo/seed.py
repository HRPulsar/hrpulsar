"""Reusable demo-tenant seeder (HRP-250 — D2).

Public entry point: :func:`clone_seed_into_demo_tenant`.

Both the hosted demo sandbox (``POST /api/demo/start`` in D3) and the
self-hosted CLI (``scripts/seed_demo_investor.py``) call this function
to lay down the same investor-grade dataset on top of a pre-existing
``Tenant``. The caller is responsible for creating the tenant + at
least one ``User`` (used as ``Vacancy.owner_id`` / ``CandidateVacancy
.attached_by`` / ``Interview.interviewer_id``); this module never
mutates the tenant row itself.

Idempotency is enforced by checking for any ``Candidate`` previously
tagged with ``INVESTOR_MARKER`` and short-circuiting if found. A
caller that wants a clean re-seed must delete those rows first
(``scripts/seed_demo_investor.py --reset`` does exactly that for the
self-hosted base tenant).
"""

from __future__ import annotations

import itertools
import logging
import secrets
import uuid
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.currency import installation_currency
from app.core.security import hash_password
from app.models import Person
from app.modules.ai_workforce.models import AIAgent, AIAgentKey, AIAgentPack
from app.modules.ai_workforce.service import (
    RUN_KEY_PREFIX,
    RUN_KEY_SHOWN,
    run_key_hash,
)
from app.modules.assessment.models import (
    PDP,
    AnswerOption,
    AnswerScale,
    Assessment,
    AssessmentAnswer,
    AssessmentCompetence,
    AssessmentParticipant,
    AssessmentResult,
    AssessmentStatus,
    AssessmentType,
    PDPItem,
    PDPVersion,
)
from app.modules.auth.models import User
from app.modules.auth.roles import ensure_baseline_employee_role, grant_role
from app.modules.company.line_manager import resolve_line_manager
from app.modules.company.models import Division, Tenant
from app.modules.company.service import sync_role_on_assign
from app.modules.competence.models import (
    Competence,
    CompetenceGroup,
    Indicator,
    Material,
    SkillLevel,
)
from app.modules.demo.seed_data import (
    ELENA_INTERVIEW_ANALYSIS,
    INVESTOR_MARKER,
    PARSED_RESUMES,
    PRIYA_RESUME_ANALYSIS,
    TOMAS_INTERVIEW_ANALYSIS,
    VACANCIES,
    analysis_scores,
    build_candidate_analysis,
    candidates,
    load_transcript,
    parse_transcript_segments,
)
from app.modules.demo.seed_data_assessments import (
    ASSESSMENTS,
    PDPS,
)
from app.modules.demo.seed_data_company import (
    DEMO_SEED_METADATA_MARKER,
    DIVISIONS,
    GRADE_SPECIALIZATIONS,
    GRADES,
    POSITIONS,
    SPECIALIZATIONS,
)
from app.modules.demo.seed_data_competences import (
    COMPETENCE_GROUPS,
    COMPETENCES,
    GRADE_COMPETENCE_LINKS,
    INDICATORS,
    MATERIALS,
    SKILL_LEVELS,
)
from app.modules.demo.seed_data_employees import (
    EMPLOYEE_ASSIGNMENTS,
    hire_days_back,
    localized_name_pool,
)
from app.modules.demo.seed_data_exams import MASS_EXAMS
from app.modules.demo.seed_data_misc import (
    CONSENT_TEMPLATE,
    CUSTOM_DICTIONARIES,
    NOTIFICATIONS,
)
from app.modules.demo.seed_data_recruitment_extras import (
    EXTRA_CANDIDATES,
    EXTRA_PARSED_RESUMES,
    EXTRA_VACANCIES,
    INTERVIEW_SHAPES,
)
from app.modules.demo.seed_data_talent_market import TALENT_CARDS
from app.modules.demo.seed_data_work import (
    COMPETENCE_PRIMITIVES,
    DEMO_AGENTS,
    WORK_CONTAINERS,
)
from app.modules.demo.seed_i18n import localize, seed_locale, translate
from app.modules.dictionary.models import DictionaryItem
from app.modules.employee.models import Employee, WorkExperience
from app.modules.exam.models import (
    Exam,
    ExamAnswer,
    ExamPassMark,
    ExamQuestion,
    MassExam,
    QuestionOption,
)
from app.modules.grade_system.models import GradeCompetenceLink, GradeSpecialization
from app.modules.notification.models import (
    Notification,
    NotificationTemplate,
)
from app.modules.position.models import Position
from app.modules.primitives.catalog_data import CATALOG_VERSION
from app.modules.primitives.mapping_service import apply_mapping
from app.modules.primitives.models import (
    CompetenceMappingState,
    Primitive,
)
from app.modules.talent_market.models import (
    TalentCandidate,
    TalentCard,
    TalentCardCompetence,
    TalentCardRequirement,
    TalentCardSpecialization,
)
from app.modules.work import coverage, fit_service
from app.modules.work.models import (
    WorkContainer,
    WorkStep,
    WorkStepCompetenceFit,
    WorkStepPrimitive,
    WorkStepRun,
)

# Stable, ASCII-only keys for the two completed-interview candidates,
# matching the ``email`` field in their seed_data specs. Using emails
# (not display names) means the cv lookup can't be broken by Unicode
# normalisation drift on names like "Tomás Becker".
_ELENA_KEY = "elena.volkova@example.com"
_TOMAS_KEY = "tomas.becker@example.com"
# HRP-680: the resume-only analysis lands on Priya — no interview to
# read, and ``not_recommended`` is a verdict this mode is allowed to
# reach (``apply_resume_only_verdict_guard`` rewrites ``recommended``).
_PRIYA_KEY = "priya.shah@example.com"
from app.modules.recruitment.models import (
    AIAnalysisRun,
    AIAssessment,
    Candidate,
    CandidateVacancy,
    ConsentRequest,
    ConsentTemplate,
    Interview,
    InterviewSegment,
    Vacancy,
    VacancyCompetence,
    VacancyProfile,
    VacancyStage,
    vacancy_grades_table,
    vacancy_specializations_table,
)

logger = logging.getLogger(__name__)


def _translate_optional(text: str | None) -> str | None:
    return translate(text) if text else text


def _seed_salary(amount: int | None) -> int | None:
    """Fixture salary figure in the installation's currency.

    Fixtures store annual EUR. A rouble site quotes salaries monthly, so
    those figures are mapped with a single factor (x4, rounded to 10k),
    which lands the fixtures' 75-115k EUR ranges on plausible 300-460k
    RUB monthly bands. A market-rate feed would be overkill for demo
    data; every other currency keeps the fixture figures as they are.

    HRP-708: keyed on ``installation_currency()``, not the interface
    locale. The money a demo tenant shows is the site's money: a
    Russian-language demo on a EUR site keeps the EUR ranges, and a RUB
    site gets rouble bands whichever language it renders in.
    """
    if amount is None or installation_currency() != "RUB":
        return amount
    return round(amount * 4 / 10_000) * 10_000


async def _pick_anchor_division(
    db: AsyncSession, tenant_id: uuid.UUID
) -> Division | None:
    """Prefer an Engineering-shaped division, fall back to any division,
    otherwise leave the vacancy unscoped.

    The fallback path orders by ``created_at, id`` so a tenant with
    multiple non-engineering divisions doesn't end up scoping the
    headline Senior Backend vacancy to whichever row Postgres happens
    to return first.
    """
    rows = (
        (
            await db.execute(
                select(Division)
                .where(Division.tenant_id == tenant_id)
                .order_by(Division.created_at, Division.id)
            )
        )
        .scalars()
        .all()
    )
    for d in rows:
        if any(token in d.name for token in ("Engineering", "Engineer", "Dev")):
            return d
    return rows[0] if rows else None


class CompanyContext:
    """Resolved company-structure rows the recruitment + employee seeders
    rely on.

    All maps are keyed by the stable ``key`` strings from
    ``seed_data_company`` (e.g. ``"engineering"`` for the Engineering
    division, ``"p-be-l3"`` for a Senior Backend Engineer position).
    Carries the engineering anchor division explicitly so the recruitment
    seeder doesn't need a second round-trip through
    ``_pick_anchor_division``.
    """

    __slots__ = (
        "divisions",
        "specializations",
        "grades",
        "positions",
        "grade_specializations",
        "anchor_division_id",
        "skill_levels",
        "competence_groups",
        "competences",
        "employees",
        "employee_users",
    )

    def __init__(self) -> None:
        self.divisions: dict[str, Division] = {}
        self.specializations: dict[str, DictionaryItem] = {}
        self.grades: dict[str, DictionaryItem] = {}
        self.positions: dict[str, Position] = {}
        self.grade_specializations: dict[tuple[str, str], GradeSpecialization] = {}
        self.anchor_division_id: uuid.UUID | None = None
        self.skill_levels: dict[str, SkillLevel] = {}
        self.competence_groups: dict[str, CompetenceGroup] = {}
        self.competences: dict[str, Competence] = {}
        self.employees: list[Employee] = []
        self.employee_users: list[User] = []


async def _upsert_dict_item(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    type_: str,
    title: str,
    description: str | None,
    sort_index: int,
) -> DictionaryItem:
    existing = (
        await db.execute(
            select(DictionaryItem).where(
                DictionaryItem.tenant_id == tenant_id,
                DictionaryItem.type == type_,
                DictionaryItem.title == title,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    item = DictionaryItem(
        tenant_id=tenant_id,
        type=type_,
        title=title,
        description=description,
        sort_index=sort_index,
        metadata_=DEMO_SEED_METADATA_MARKER,
    )
    db.add(item)
    await db.flush()
    return item


async def _seed_company_structure(
    db: AsyncSession, tenant_id: uuid.UUID
) -> CompanyContext:
    """Lay down divisions + dictionary-backed specs/grades + positions
    + grade-ladder cells. Idempotent per natural key.

    Order matters: dictionary items (specs + grades) → divisions
    (parent-before-child) → positions (need division + spec + grade)
    → grade-specializations (need grade + spec).
    """
    ctx = CompanyContext()

    # 1. Specializations
    for idx, spec in enumerate(localize(SPECIALIZATIONS)):
        ctx.specializations[spec["key"]] = await _upsert_dict_item(
            db,
            tenant_id,
            type_="specialization",
            title=spec["title"],
            description=spec.get("description"),
            sort_index=idx * 10,
        )

    # 2. Grades — HRP-302: bind to the origin (tenant_id IS NULL) grade
    # set shipped by migration aca1005a8e45 so the Dictionaries → Grades
    # page doesn't render System / Custom pairs of the same titles. Only
    # fall back to a tenant-scoped row if the origin row is absent
    # (e.g. a test DB that never ran the data migration). ``.first()``
    # tolerates duplicate origin rows that other CI tests may have
    # inserted without cleanup. NOT localized: the titles resolve origin
    # rows by name and must stay byte-identical to the migration seed.
    for spec in GRADES:
        origin = (
            (
                await db.execute(
                    select(DictionaryItem).where(
                        DictionaryItem.tenant_id.is_(None),
                        DictionaryItem.type == "grade",
                        DictionaryItem.title == spec["title"],
                    )
                )
            )
            .scalars()
            .first()
        )
        if origin is not None:
            ctx.grades[spec["key"]] = origin
            continue
        ctx.grades[spec["key"]] = await _upsert_dict_item(
            db,
            tenant_id,
            type_="grade",
            title=spec["title"],
            description=None,
            sort_index=spec["sort_index"],
        )

    # 3. Divisions — two passes so children resolve their parent.
    for spec in localize(DIVISIONS):
        existing = (
            await db.execute(
                select(Division).where(
                    Division.tenant_id == tenant_id,
                    Division.name == spec["name"],
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            ctx.divisions[spec["key"]] = existing
            continue
        parent_id = None
        if spec["parent_key"] is not None:
            parent = ctx.divisions.get(spec["parent_key"])
            if parent is not None:
                parent_id = parent.id
        division = Division(
            tenant_id=tenant_id,
            name=spec["name"],
            description=spec.get("description"),
            # HRP-1281: children without one take their parent's.
            subject_area=spec.get("subject_area"),
            parent_id=parent_id,
        )
        db.add(division)
        await db.flush()
        ctx.divisions[spec["key"]] = division

    anchor = ctx.divisions.get("engineering")
    if anchor is not None:
        ctx.anchor_division_id = anchor.id

    # 4. Positions
    for spec in localize(POSITIONS):
        existing_pos = (
            await db.execute(
                select(Position).where(
                    Position.tenant_id == tenant_id,
                    Position.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing_pos is not None:
            ctx.positions[spec["key"]] = existing_pos
            continue
        division = ctx.divisions[spec["division_key"]]
        specialization = ctx.specializations[spec["specialization_key"]]
        grade = ctx.grades[spec["grade_key"]]
        position = Position(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec.get("description"),
            specialization_id=specialization.id,
            grade_id=grade.id,
            division_id=division.id,
            headcount=spec.get("headcount"),
            is_active=True,
            lifecycle_status="active",
            source="manual",
        )
        db.add(position)
        await db.flush()
        ctx.positions[spec["key"]] = position

    # 5. Grade-specializations (ladder cells)
    for spec in localize(GRADE_SPECIALIZATIONS):
        grade = ctx.grades[spec["grade_key"]]
        specialization = ctx.specializations[spec["specialization_key"]]
        existing_gs = (
            await db.execute(
                select(GradeSpecialization).where(
                    GradeSpecialization.tenant_id == tenant_id,
                    GradeSpecialization.grade_id == grade.id,
                    GradeSpecialization.specialization_id == specialization.id,
                )
            )
        ).scalar_one_or_none()
        if existing_gs is not None:
            ctx.grade_specializations[
                (spec["grade_key"], spec["specialization_key"])
            ] = existing_gs
            continue
        gs = GradeSpecialization(
            tenant_id=tenant_id,
            grade_id=grade.id,
            specialization_id=specialization.id,
            description=spec.get("description"),
            salary_min=_seed_salary(spec.get("salary_min")),
            salary_max=_seed_salary(spec.get("salary_max")),
            salary_currency=installation_currency(),
            passing_score=spec.get("passing_score"),
            # Ladder order mirrors the grade dictionary — my_loop walks
            # the next rung by GradeSpecialization.sort_index.
            sort_index=grade.sort_index,
        )
        db.add(gs)
        await db.flush()
        ctx.grade_specializations[(spec["grade_key"], spec["specialization_key"])] = gs

    return ctx


async def _seed_competences(
    db: AsyncSession, tenant_id: uuid.UUID, ctx: CompanyContext
) -> None:
    """Lay down the tenant-scoped competence ladder (HRP-281 / S2).

    Mutates ``ctx`` in place: populates ``skill_levels``,
    ``competence_groups``, ``competences``, and creates
    ``GradeCompetenceLink`` rows on the ladder cells from S1.

    Idempotent per natural key on (tenant_id, title).
    """
    # 1. SkillLevels — bind to the origin (tenant_id IS NULL) Basic /
    # Intermediate / Advanced ladder seeded by migration aca1005a8e45.
    # HRP-299: don't create tenant-scoped custom levels — the UI would
    # show 3 origin + N custom and the ladder reads as inconsistent.
    # ``.first()`` instead of ``scalar_one_or_none()`` because the
    # shared CI test DB can accumulate duplicate origin rows when other
    # tests insert their own SkillLevel(tenant_id=None, title=...) and
    # never roll them back — picking any one of the duplicates is fine,
    # the seed only needs a foreign-key target.
    for spec in SKILL_LEVELS:
        sl = (
            (
                await db.execute(
                    select(SkillLevel).where(
                        SkillLevel.tenant_id.is_(None),
                        SkillLevel.title == spec["title"],
                    )
                )
            )
            .scalars()
            .first()
        )
        if sl is None:
            # Origin ladder absent (unlikely outside fresh test DBs without
            # the data migration). Skip rather than insert tenant clutter.
            continue
        ctx.skill_levels[spec["key"]] = sl
    # If NONE of the expected titles resolved, the data migration
    # (``aca1005a8e45``) hasn't run on this database. Continuing would
    # silently skip every indicator, material and grade-link spec and
    # leave the demo with empty /competences cards — fail loudly instead.
    if not ctx.skill_levels:
        raise RuntimeError(
            "demo seed: origin SkillLevel rows (Basic / Intermediate / "
            "Advanced) are missing — run migration aca1005a8e45 or the "
            "``skill_levels`` test fixture before seeding."
        )

    # 2. Competence groups
    for spec in localize(COMPETENCE_GROUPS):
        existing_group = (
            await db.execute(
                select(CompetenceGroup).where(
                    CompetenceGroup.tenant_id == tenant_id,
                    CompetenceGroup.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing_group is not None:
            ctx.competence_groups[spec["key"]] = existing_group
            continue
        group = CompetenceGroup(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec.get("description"),
            sort_index=spec["sort_index"],
            is_active=True,
            can_deactivate=True,
        )
        db.add(group)
        await db.flush()
        ctx.competence_groups[spec["key"]] = group

    # 3. Competences
    for spec in localize(COMPETENCES):
        existing_comp = (
            await db.execute(
                select(Competence).where(
                    Competence.tenant_id == tenant_id,
                    Competence.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing_comp is not None:
            ctx.competences[spec["key"]] = existing_comp
            continue
        comp = Competence(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec.get("description"),
            group_id=ctx.competence_groups[spec["group_key"]].id,
            is_active=True,
            is_published=True,
        )
        db.add(comp)
        await db.flush()
        ctx.competences[spec["key"]] = comp

    # 4. Indicators (one per skill level per competence).
    # Without these the /competences cards render empty and the
    # assessment scoring form has nothing to ask.
    #
    # HRP-299 collapsed the legacy 4-level ladder onto the 3-level
    # origin ladder by aliasing ``sl-l4`` → Advanced. The INDICATORS
    # fixture still carries one row per legacy level, so two distinct
    # titles can resolve to the same ``(competence, skill_level)`` pair.
    # We keep the first one we see (the lower-tier prose) — adding
    # both would render two indicators under the same Advanced cell.
    sort_by_competence: dict[uuid.UUID, int] = {}
    seen_indicator_cells: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for spec in localize(INDICATORS):
        competence = ctx.competences.get(spec["competence_key"])
        skill_level = ctx.skill_levels.get(spec["skill_level_key"])
        if competence is None or skill_level is None:
            continue
        cell = (competence.id, skill_level.id)
        if cell in seen_indicator_cells:
            continue
        existing_ind = (
            await db.execute(
                select(Indicator).where(
                    Indicator.tenant_id == tenant_id,
                    Indicator.competence_id == competence.id,
                    Indicator.skill_level_id == skill_level.id,
                )
            )
        ).scalar_one_or_none()
        if existing_ind is not None:
            seen_indicator_cells.add(cell)
            continue
        sort_index = sort_by_competence.get(competence.id, 0)
        db.add(
            Indicator(
                tenant_id=tenant_id,
                title=spec["title"],
                weight=spec.get("weight", 1),
                sort_index=sort_index,
                skill_level_id=skill_level.id,
                competence_id=competence.id,
                is_active=True,
            )
        )
        sort_by_competence[competence.id] = sort_index + 1
        seen_indicator_cells.add(cell)
    await db.flush()

    # 4b. Materials (HRP-298). One per (competence × level) so the
    # /competences "Materials" tab renders a non-empty list. Same
    # sl-l3/sl-l4 collapse rule as Indicators above — keep the first
    # row that lands on each ladder cell, drop the rest.
    materials_sort_by_competence: dict[uuid.UUID, int] = {}
    seen_material_cells: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for spec in localize(MATERIALS):
        competence = ctx.competences.get(spec["competence_key"])
        skill_level = ctx.skill_levels.get(spec["skill_level_key"])
        if competence is None or skill_level is None:
            continue
        cell = (competence.id, skill_level.id)
        if cell in seen_material_cells:
            continue
        existing_material = (
            await db.execute(
                select(Material).where(
                    Material.tenant_id == tenant_id,
                    Material.competence_id == competence.id,
                    Material.skill_level_id == skill_level.id,
                )
            )
        ).scalar_one_or_none()
        if existing_material is not None:
            seen_material_cells.add(cell)
            continue
        sort_index = materials_sort_by_competence.get(competence.id, 0)
        db.add(
            Material(
                tenant_id=tenant_id,
                title=spec["title"],
                format=spec.get("format"),
                link=spec.get("link"),
                study_time=spec.get("study_time"),
                comment=spec.get("comment"),
                material_type=spec.get("material_type"),
                sort_index=sort_index,
                skill_level_id=skill_level.id,
                competence_id=competence.id,
                is_active=True,
            )
        )
        materials_sort_by_competence[competence.id] = sort_index + 1
        seen_material_cells.add(cell)
    await db.flush()

    # 5. Grade × Competence × SkillLevel links
    for spec in GRADE_COMPETENCE_LINKS:
        ladder_key = (spec["grade_key"], spec["specialization_key"])
        ladder = ctx.grade_specializations.get(ladder_key)
        if ladder is None:
            # Ladder cell not seeded (e.g. Sales spec). Skip the link.
            continue
        competence = ctx.competences[spec["competence_key"]]
        skill_level = ctx.skill_levels.get(spec["skill_level_key"])
        if skill_level is None:
            # Origin skill levels missing (test DB without the data
            # migration). Without them we'd KeyError on the lookup above
            # — skip the link so the rest of the seed continues to run.
            continue
        existing_link = (
            await db.execute(
                select(GradeCompetenceLink).where(
                    GradeCompetenceLink.grade_specialization_id == ladder.id,
                    GradeCompetenceLink.competence_id == competence.id,
                )
            )
        ).scalar_one_or_none()
        if existing_link is not None:
            continue
        db.add(
            GradeCompetenceLink(
                grade_specialization_id=ladder.id,
                competence_id=competence.id,
                skill_level_id=skill_level.id,
            )
        )
    await db.flush()


async def _seed_employees(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    now: datetime,
) -> None:
    """Materialise 40 employee cards + their backing User rows
    (HRP-281 / S3).

    Two passes:

    1. Create Users + Employees from ``EMPLOYEE_ASSIGNMENTS``. Status
       enum: active / onboarding / inactive / on_leave.
    2. Wire ``Division.manager_id`` (and ``deputy_manager_id``) from
       employees flagged ``manager_role=division_head|division_deputy``
       — divisions need to exist first, which S1 already guarantees.

    Idempotent per natural key on ``(email, tenant_id)`` — re-running
    the seed is a no-op for any user/employee already present.
    """
    today = now.date()

    # bcrypt hashing is the dominant cost on /demo/start when we mint
    # 40 demo Users — hash one throwaway secret up front and reuse it.
    # None of these credentials are ever used (demo users log in via the
    # JWT pair minted by ``create_demo_session``); the single shared
    # hash is purely there to satisfy the NOT NULL column.
    shared_demo_password_hash = hash_password(secrets.token_urlsafe(32))

    for idx, (assignment, (first, last, email)) in enumerate(
        zip(EMPLOYEE_ASSIGNMENTS, localized_name_pool(), strict=True)
    ):
        existing_user = (
            await db.execute(
                select(User).where(
                    User.tenant_id == tenant_id,
                    User.email == email,
                )
            )
        ).scalar_one_or_none()
        if existing_user is not None:
            user = existing_user
        else:
            user = User(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                email=email,
                password_hash=shared_demo_password_hash,
                first_name=first,
                last_name=last,
                email_verified_at=now,
                is_active=assignment["status"] != "inactive",
            )
            db.add(user)
            await db.flush()
        # HRP-619: seeded users used to end up with no role at all, so the
        # demo's own "switch to an employee" persona had roles == [] and
        # every role-gated surface behaved as if the account was broken.
        await ensure_baseline_employee_role(db, user.id)
        ctx.employee_users.append(user)

        existing_emp = (
            await db.execute(
                select(Employee).where(
                    Employee.tenant_id == tenant_id,
                    Employee.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        if existing_emp is not None:
            ctx.employees.append(existing_emp)
            continue

        division = ctx.divisions[assignment["division_key"]]
        position = ctx.positions[assignment["position_key"]]
        hire_date_value: date = today - timedelta(
            days=hire_days_back(
                idx,
                assignment["status"],
                recent_hire=assignment.get("recent_hire", False),
            )
        )
        status_value = assignment["status"]
        employee = Employee(
            tenant_id=tenant_id,
            user_id=user.id,
            division_id=division.id,
            position_id=position.id,
            position_title=position.title,
            hire_date=hire_date_value,
            status=status_value,
            status_changed_at=now if status_value != "active" else None,
        )
        db.add(employee)
        await db.flush()
        ctx.employees.append(employee)

        # HRP-682: the Current Employment spell the employee is actually
        # in. The talent-market experience axis reads WorkExperience rows
        # (position → specialization × grade) and nothing else, so without
        # one no card can carry an experience floor and the Match cell
        # falls back to the HRP-210 "current position matches" chip. Left
        # open-ended (``end_date=None``) so tenure equals time since hire —
        # except for a former teammate, whose spell is closed on the day
        # the seed marks them inactive (``status_changed_at``): an
        # "Inactive" card showing "hire date — present" contradicts itself.
        db.add(
            WorkExperience(
                tenant_id=tenant_id,
                employee_id=employee.id,
                division_id=division.id,
                position_id=position.id,
                start_date=hire_date_value,
                end_date=today if status_value == "inactive" else None,
            )
        )

    # ── Grant the remaining system roles ────────────────────────────────
    # Before the leadership pass on purpose (HRP-1032): a live workspace
    # holds one tier role per person - `sync_role_on_assign` skips anyone
    # already manager-or-higher, and a role change replaces the role. Granted
    # after it, `hr` landed on top of `manager`, and the People head and
    # deputy turned up under the Manager filter while the Role column said HR.
    for assignment, employee in zip(EMPLOYEE_ASSIGNMENTS, ctx.employees, strict=True):
        code = assignment.get("rbac_role")
        if code:
            await grant_role(db, employee.user_id, code)

    # ── Wire division leadership ────────────────────────────────────────
    for assignment, employee in zip(EMPLOYEE_ASSIGNMENTS, ctx.employees, strict=True):
        role = assignment["manager_role"]
        if role is None:
            continue
        division = ctx.divisions[assignment["division_key"]]
        if role == "division_head" and division.manager_id is None:
            division.manager_id = employee.id
        elif role == "division_deputy" and division.deputy_manager_id is None:
            division.deputy_manager_id = employee.id
        else:
            continue
        # Same upgrade the division editor performs when leadership is
        # assigned through the UI (HRP-196) — a demo division head without
        # the manager role sees none of the team surfaces.
        await sync_role_on_assign(db, tenant_id, employee.id)

    # HRP-303: the Engineering parent division has no direct headcount
    # (sub-divisions hold all eng employees), so the sub-division heads
    # above leave Engineering.manager_id / deputy_manager_id NULL. Without
    # leadership wired up, any employee landed under ``engineering`` (or a
    # new hire dragged there in the UI) breaks downstream flows that need
    # a Division Manager — assessment Participants, PDP routing, the
    # 180/360 rubric. Borrow the Backend EM as Engineering head and the
    # Frontend EM as deputy: they already exist, already manage engineers,
    # and only their division-parent leadership pointers need a value.
    engineering = ctx.divisions.get("engineering")
    if engineering is not None:
        eng_backend = ctx.divisions.get("eng-backend")
        eng_frontend = ctx.divisions.get("eng-frontend")
        if engineering.manager_id is None and eng_backend is not None:
            engineering.manager_id = eng_backend.manager_id
        if engineering.deputy_manager_id is None and eng_frontend is not None:
            engineering.deputy_manager_id = eng_frontend.manager_id
    await db.flush()


def _seeded_ai_score(
    tenant_id: uuid.UUID, candidate_vacancy_id: uuid.UUID, spec: dict
) -> float | None:
    """HRP-1003 review: a seeded candidate's AI score is what the product
    computes from the analysis rows (``aggregate_ai_score_sync``: the mean
    of the scored competences, clamped), not a number typed beside them.
    ``ai_score_normalized`` is the same value — demo tenants carry no
    active ScaleConfig (HRP-274 identity rebase).

    Every seeded analysis scores something (``test_demo_vacancy_profiles``),
    so the function never reaches its fallback — the last completed run,
    which needs a database session; ``None`` stands in for one.
    """
    from app.modules.recruitment.resume_analysis_service import (
        aggregate_ai_score_sync,
    )

    scores = analysis_scores(spec)
    if not scores:
        return None
    return aggregate_ai_score_sync(None, tenant_id, candidate_vacancy_id, scores)


# HRP-1076: the statuses ``change_pdp_status`` snapshots (its
# ``PDP_VERSION_STATUSES``) on the way to each seeded status. The plan page's
# "Progress dynamics" chart is drawn from these versions only, so a seeded
# plan without them opened with no chart at all. ``in_progress`` is reached
# from ``sent`` without a snapshot and ``cancelled`` takes none either, so
# a plan under way shows its "Sent" point only — exactly what the product
# draws for one; a live point of current progress would be a product change
# to the chart, not seed data.
PDP_VERSION_PATH: dict[str, tuple[str, ...]] = {
    "sent": ("sent",),
    "in_progress": ("sent",),
    "review": ("sent", "review"),
    "returned": ("sent", "review", "returned"),
    "done": ("sent", "review", "done"),
    "cancelled": ("sent",),
}


async def _seed_pdp_versions(
    db: AsyncSession,
    pdp: PDP,
    items: list[tuple[PDPItem, bool]],
    *,
    sent_at: datetime,
    last_at: datetime,
) -> None:
    """Write the version history the plan's path would have left: "sent"
    with nothing done yet; "review" with what the employee reported — all of
    it on a plan the reviewer then returned, which reopens items; every
    later point with the items as seeded. Built by the product's own
    snapshot, dated along the plan."""
    from app.modules.assessment.pdp_service import _create_version_snapshot

    path = PDP_VERSION_PATH[pdp.status]
    for number, version_status in enumerate(path, start=1):
        for item, passed in items:
            item.is_passed = (
                False
                if version_status == "sent"
                else True
                if version_status == "review" and pdp.status == "returned"
                else passed
            )
        await db.flush()
        await _create_version_snapshot(db, pdp.id, version_status)
        await db.flush()
        version = (
            await db.execute(
                select(PDPVersion).where(
                    PDPVersion.pdp_id == pdp.id,
                    PDPVersion.version_number == number,
                )
            )
        ).scalar_one()
        # The review lands three days before the version that answers it.
        version.created_at = (
            sent_at
            if number == 1
            else last_at
            if number == len(path)
            else last_at - timedelta(days=3)
        )
    for item, passed in items:
        item.is_passed = passed
    await db.flush()


async def _seed_assessments_and_pdps(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> tuple[int, int]:
    """Materialise the demo assessment cycles and PDPs (HRP-281 / S4).

    Returns ``(assessment_count, pdp_count)`` for the seed-summary
    payload. Idempotent: looks up each assessment by ``(tenant_id,
    title)`` before inserting; PDPs by ``(tenant_id, employee_id,
    title)``.
    """
    # Look up the origin reference rows shipped by migration
    # ``c3fc300775f8``. If any of them are missing (e.g. a stripped-
    # down test database that didn't run those migrations) bail out —
    # the seed still produces a useful tenant without assessments.
    status_rows = (await db.execute(select(AssessmentStatus))).scalars().all()
    statuses_by_code = {s.code: s for s in status_rows}
    type_rows = (await db.execute(select(AssessmentType))).scalars().all()
    types_by_code = {t.code: t for t in type_rows}
    default_scale = (
        await db.execute(
            select(AnswerScale).where(
                AnswerScale.is_default.is_(True),
                AnswerScale.tenant_id.is_(None),
                AnswerScale.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    scoring_options: list[AnswerOption] = []
    if default_scale is not None:
        scoring_options = list(
            (
                await db.execute(
                    select(AnswerOption)
                    .where(
                        AnswerOption.scale_id == default_scale.id,
                        AnswerOption.is_neutral.is_(False),
                        AnswerOption.weight.is_not(None),
                    )
                    .order_by(AnswerOption.weight.asc())
                )
            ).scalars()
        )
    # HRP-314: assessments are back in the demo tenant. The previous
    # seed (HRP-281) created cycles without an Evaluation criterion and
    # without a real Division Manager as a 180/360 participant, which
    # made the Draft → Sent transition fail (service.py requires
    # ``criteria_type IS NOT NULL``) and rendered broken cards. Each
    # spec now declares an explicit ``criteria_type`` and the loop
    # mirrors ``service.py::_auto_assign_manager`` for 180/360.
    assessment_count = 0
    # Only ``done`` assessments are referenced from the PDP linker
    # below — linking a review-stage PDP back to a draft assessment
    # would render a "derived from <draft, no results>" pointer on the
    # PDP detail page, which contradicts the demo narrative.
    done_assessment_by_employee: dict[int, Assessment] = {}
    supported_type_codes = {"180", "360", "self"}
    supported_status_codes = {
        "draft",
        "in_progress",
        # HRP-713: the state ``_maybe_auto_move_to_on_review`` leaves
        # behind — every participant finished, preliminary results
        # computed, nothing approved yet.
        "on_review",
        "done",
        "cancelled",
    }
    for spec in localize(ASSESSMENTS):
        # Fail-loud on specs the seed does not know how to materialise —
        # silent fall-through used to leave half-shaped Assessment rows.
        if spec["type_code"] not in supported_type_codes:
            raise RuntimeError(
                f"demo seed: spec {spec['title']!r} uses unsupported "
                f"type_code {spec['type_code']!r} (expected one of "
                f"{sorted(supported_type_codes)})"
            )
        if spec["status_code"] not in supported_status_codes:
            raise RuntimeError(
                f"demo seed: spec {spec['title']!r} uses unsupported "
                f"status_code {spec['status_code']!r} (expected one of "
                f"{sorted(supported_status_codes)})"
            )
        employee = ctx.employees[spec["employee_index"]]
        employee_user = ctx.employee_users[spec["employee_index"]]
        title = spec["title"]
        existing = (
            await db.execute(
                select(Assessment).where(
                    Assessment.tenant_id == tenant_id,
                    Assessment.title == title,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if spec["status_code"] == "done":
                done_assessment_by_employee[spec["employee_index"]] = existing
            continue
        status = statuses_by_code.get(spec["status_code"])
        type_ = types_by_code.get(spec["type_code"])
        if status is None or type_ is None:
            continue

        started_at = ended_at = finished_at = None
        if spec["status_code"] in {"in_progress", "on_review", "done", "cancelled"}:
            started_at = now - timedelta(days=21)
            ended_at = now + timedelta(days=14)
        if spec["status_code"] == "done":
            # ``finished_days_ago`` lets a spec plant a historical done
            # assessment (re-assessment storyline); dates shift with it so
            # the cycle stays internally consistent (started < finished).
            finished_at = now - timedelta(days=spec.get("finished_days_ago", 3))
            started_at = finished_at - timedelta(days=18)
            ended_at = finished_at + timedelta(days=17)
        if spec["status_code"] == "cancelled":
            finished_at = now - timedelta(days=5)

        # Mirror ``service.py::_apply_criteria_to_assessment`` +
        # ``_resolve_passing_score``: ``competences`` mode forces
        # specialization_id, grade_id and passing_score to NULL on the
        # Assessment row. Without this, the first Edit-criteria click
        # in the UI silently strips the visible spec/grade chips.
        criteria_type = spec.get("criteria_type", "competences")
        if criteria_type == "competences":
            assessment_specialization_id = None
            assessment_grade_id = None
            assessment_passing_score = None
        else:
            assessment_specialization_id = ctx.specializations[
                spec["specialization_key"]
            ].id
            assessment_grade_id = ctx.grades[spec["grade_key"]].id
            assessment_passing_score = 75
        assessment = Assessment(
            tenant_id=tenant_id,
            title=title,
            employee_id=employee.id,
            type_id=type_.id,
            status_id=status.id,
            specialization_id=assessment_specialization_id,
            grade_id=assessment_grade_id,
            scale_id=default_scale.id if default_scale else None,
            criteria_type=criteria_type,
            initiator_id=owner_user_id,
            started_at=started_at,
            ended_at=ended_at,
            finished_at=finished_at,
            passing_score=assessment_passing_score,
        )
        db.add(assessment)
        await db.flush()
        if spec["status_code"] == "done":
            done_assessment_by_employee[spec["employee_index"]] = assessment
        assessment_count += 1

        # HRP-1171: individual competences carry their level, as the
        # criteria drawer now requires. The seeded questionnaires run every
        # indicator up to Advanced, the top of the demo ladder.
        advanced = ctx.skill_levels["sl-l3"]
        for comp_key in spec["competence_keys"]:
            competence = ctx.competences.get(comp_key)
            if competence is None:
                continue
            db.add(
                AssessmentCompetence(
                    assessment_id=assessment.id,
                    competence_id=competence.id,
                    skill_level_id=advanced.id,
                )
            )

        # Participants: the assessee is always added as self (mirrors
        # service.py::_auto_assign_self). For 180/360 we resolve the
        # line manager (company.line_manager, the same call as
        # service.py::_auto_assign_manager) and add them as ``manager``.
        # The check fails loud if nobody is assigned up the chain — that
        # produces an empty scoring matrix and contradicts the cycle type.
        everyone_answered = spec["status_code"] in {"on_review", "done"}
        self_participant = AssessmentParticipant(
            assessment_id=assessment.id,
            user_id=employee_user.id,
            role="self",
            is_completed=everyone_answered,
        )
        db.add(self_participant)

        manager_participant: AssessmentParticipant | None = None
        if spec["type_code"] in {"180", "360"}:
            manager_employee = await resolve_line_manager(db, employee)
            if manager_employee is None:
                raise RuntimeError(
                    f"demo seed: 180/360 spec {spec['title']!r} cannot "
                    f"resolve a Division Manager for employee_index="
                    f"{spec['employee_index']} — pick a sub-division "
                    f"employee whose Division.manager_id is wired and "
                    f"distinct from the assessee."
                )
            manager_participant = AssessmentParticipant(
                assessment_id=assessment.id,
                user_id=manager_employee.user_id,
                role="manager",
                is_completed=everyone_answered,
            )
            db.add(manager_participant)

        # Scoring matrix: self cycles get answers from the assessee; 180/360
        # get them from the Division Manager (and, when finished, from the
        # assessee as well so the comparison view has both columns).
        scoring_participants: list[AssessmentParticipant] = []
        if spec["status_code"] in {"in_progress", "on_review", "done"}:
            if spec["type_code"] == "self":
                scoring_participants.append(self_participant)
            else:
                assert manager_participant is not None  # enforced above for 180/360
                scoring_participants.append(manager_participant)
                if everyone_answered:
                    scoring_participants.append(self_participant)
        await db.flush()

        # Answers are generated before the result rows: the recorded
        # percent must equal what ``_recompute_assessment_results`` would
        # derive from these very answers — otherwise the first status
        # re-transition (or a calibration reset) silently rewrites the
        # storyline numbers, e.g. every "below the bar" 65 snapping to 75
        # and the whole dev-loop story vanishing (review finding).
        achieved: dict[str, float] = {}
        max_scale_weight = (
            max((o.weight or 0) for o in scoring_options) if scoring_options else 0
        )
        if scoring_participants and scoring_options:
            avg_by_competence = {
                comp_key: avg for comp_key, avg, _ in spec.get("result_overrides", [])
            }
            n_parts = len(scoring_participants)
            for comp_key in spec["competence_keys"]:
                competence = ctx.competences.get(comp_key)
                if competence is None:
                    continue
                indicators = list(
                    (
                        await db.execute(
                            select(Indicator)
                            .where(Indicator.competence_id == competence.id)
                            .order_by(Indicator.sort_index.asc())
                        )
                    ).scalars()
                )
                if not indicators:
                    continue
                target_avg = avg_by_competence.get(comp_key)
                n_inds = len(indicators)
                self_bias = spec.get("self_bias")
                biased = bool(self_bias) and n_parts == 2
                per_participant_totals: list[int] = []
                if target_avg is not None:
                    # Closest achievable integer answer set: distribute
                    # round(target · participants · indicators) points
                    # across participants, then across indicators, so
                    # every participant's (= role's) mean lands on the
                    # same achievable value instead of the old ±1 nudges
                    # that cancelled back to round(target).
                    total = round(target_avg * n_parts * n_inds)
                    base_t, rem = divmod(total, n_parts)
                    per_participant_totals = [
                        base_t + (1 if idx < rem else 0) for idx in range(n_parts)
                    ]
                    if everyone_answered:
                        # Every scoring role answered every indicator, so
                        # the flat mean here equals what
                        # ``_recompute_assessment_results`` derives (one
                        # indicator per skill level → the per-level and
                        # per-role averages collapse to it).
                        achieved[comp_key] = total / (n_parts * n_inds)
                    if biased:
                        # Move ``self_bias`` scale points per indicator off
                        # the manager's running total and onto the
                        # assessee's, so the self column sits above the
                        # manager column while the mean — and therefore the
                        # approved result — stays exactly put.
                        # ``scoring_participants`` is [manager, self].
                        #
                        # The gap lands on the totals, not on each answer:
                        # near the top of the scale a literal +1 per
                        # indicator would clamp on the ceiling and quietly
                        # move the mean. The clamp below is two-sided so a
                        # negative bias (manager rates higher) is just as
                        # safe, and the aligned ``pos`` in the answer loop
                        # keeps the ordering true indicator by indicator.
                        shift = round(self_bias * n_inds / 2)
                        ceiling = n_inds * max_scale_weight
                        shift = max(
                            min(
                                shift,
                                ceiling - per_participant_totals[1],
                                per_participant_totals[0],
                            ),
                            -min(
                                per_participant_totals[1],
                                ceiling - per_participant_totals[0],
                            ),
                        )
                        per_participant_totals = [
                            per_participant_totals[0] - shift,
                            per_participant_totals[1] + shift,
                        ]
                for ind_idx, indicator in enumerate(indicators):
                    # in_progress: leave the top indicator unanswered so
                    # the form still looks partially completed.
                    if (
                        spec["status_code"] == "in_progress"
                        and ind_idx == len(indicators) - 1
                    ):
                        continue
                    for part_idx, participant in enumerate(scoring_participants):
                        if target_avg is not None:
                            t_total = per_participant_totals[part_idx]
                            base, extra = divmod(t_total, n_inds)
                            # Rotate which indicators carry the +1 per
                            # participant: the comparison view still shows
                            # different answers while the averages hold.
                            # Under ``self_bias`` both roles put their +1s
                            # on the same indicators instead, so the self
                            # column stays at or above the manager column
                            # on every single row — a stagger there reads
                            # as "the manager rated this one higher", which
                            # is the opposite of the story.
                            pos = ind_idx if biased else (ind_idx + part_idx) % n_inds
                            target_weight = base + (1 if pos < extra else 0)
                        else:
                            # in_progress / no override: deterministic
                            # spread across the scale's actual weights
                            # (0..len-1 since options are 0-indexed by
                            # sort_index in the default 5-point scale),
                            # keyed on indicator + participant index so
                            # re-runs stay stable.
                            target_weight = (ind_idx + part_idx * 2) % max(
                                1, len(scoring_options)
                            )

                        def _option_key(
                            o: AnswerOption, t: int = target_weight
                        ) -> tuple[int, int]:
                            return (abs((o.weight or 0) - t), o.sort_index)

                        option = min(scoring_options, key=_option_key)
                        db.add(
                            AssessmentAnswer(
                                assessment_id=assessment.id,
                                participant_id=participant.id,
                                indicator_id=indicator.id,
                                answer_option_id=option.id,
                                score=option.weight,
                            )
                        )

        for comp_key, avg_score, percent in spec.get("result_overrides", []):
            competence = ctx.competences.get(comp_key)
            if competence is None:
                continue
            if comp_key in achieved and max_scale_weight > 0:
                # The recompute-stable value wins over the fixture: the
                # fixture's percent is the *target*, the answers are the
                # source of truth once the assessment lives its life.
                #
                # ``avg_score`` is written the way
                # ``_recompute_assessment_results`` writes it — the 0..1
                # ratio, not the 0..4 scale mean the fixture quotes. The
                # seed used to store the scale mean, so the Avg Score
                # column flipped from 3.33 to 0.83 the moment anyone
                # pressed Finish: live, on stage, in the middle of the
                # demo's climax (HRP-713).
                value = achieved[comp_key]
                avg_score = round(value / max_scale_weight, 4)
                percent = round(value / max_scale_weight * 100)
            db.add(
                AssessmentResult(
                    assessment_id=assessment.id,
                    competence_id=competence.id,
                    avg_score=avg_score,
                    percent=percent,
                )
            )

        await db.flush()

    # (grade_key, specialization_key, competence_key) -> the target skill
    # level's sort_index on the seeded ladder. ``GRADE_COMPETENCE_LINKS`` is
    # the same fixture ``_seed_competences`` writes the GradeCompetenceLink
    # rows from, so this reproduces the product's material cap without a
    # query per plan item. A triple that is not on the ladder yields None =
    # no cap, which is what the product does for an off-ladder competence.
    ladder_level_sort: dict[tuple[str, str, str], int] = {}
    for link_spec in GRADE_COMPETENCE_LINKS:
        level = ctx.skill_levels.get(link_spec["skill_level_key"])
        if level is None:
            continue
        ladder_level_sort[
            (
                link_spec["grade_key"],
                link_spec["specialization_key"],
                link_spec["competence_key"],
            )
        ] = level.sort_index

    pdp_count = 0
    for spec in localize(PDPS):
        employee = ctx.employees[spec["employee_index"]]
        title = spec["title"]
        existing_pdp = (
            await db.execute(
                select(PDP).where(
                    PDP.tenant_id == tenant_id,
                    PDP.employee_id == employee.id,
                    PDP.title == title,
                )
            )
        ).scalar_one_or_none()
        if existing_pdp is not None:
            continue

        started_at = finished_at = None
        if spec["status"] in {"in_progress", "review", "returned"}:
            started_at = now - timedelta(days=30)
        if spec["status"] in {"done", "cancelled"}:
            # HRP-766: ``finished_days_ago`` spreads the finished plans over
            # the year. Without it every closed plan landed in the same week
            # and the dashboard's 30 / 90 / 365 switch reported one number
            # three times — a filter that visibly does nothing.
            finished_at = now - timedelta(days=spec.get("finished_days_ago", 7))
            started_at = finished_at - timedelta(days=83)

        if spec["status"] == "cancelled":
            deadline = None
        elif finished_at is not None:  # done
            # Comfortably ahead of its own finish date — feeds the Closed
            # stage's "plans done on time" sub-line whatever period it
            # was finished in.
            deadline = finished_at + timedelta(days=30)
        elif spec.get("overdue"):
            # Dev-loop storyline: an open plan two weeks past its
            # deadline so the dashboard's action queue has a real row.
            deadline = now - timedelta(days=14)
        else:
            deadline = now + timedelta(days=60)

        items = spec.get("items", [])
        passed = sum(1 for it in items if it.get("is_passed"))
        total = max(1, len(items))
        total_progress = int(round(passed / total * 100)) if items else 0

        # Only link the PDP back to an assessment that has actually
        # produced results (status='done'). Linking a review-stage PDP
        # to a draft assessment, as the earlier code did, surfaces a
        # broken "derived from <draft, no results>" chip on the PDP
        # detail page.
        linked_assessment = done_assessment_by_employee.get(spec["employee_index"])
        pdp = PDP(
            tenant_id=tenant_id,
            title=title,
            employee_id=employee.id,
            assessment_id=linked_assessment.id if linked_assessment else None,
            author_id=owner_user_id,
            reviewer_id=owner_user_id,
            status=spec["status"],
            specialization_id=ctx.specializations[spec["specialization_key"]].id,
            grade_id=ctx.grades[spec["grade_key"]].id,
            total_progress=total_progress,
            deadline=deadline,
            started_at=started_at,
            finished_at=finished_at,
        )
        if started_at is not None and started_at < now:
            # HRP-766: a plan finished eight months ago cannot have been
            # created today. The list sorts finished plans by finish date
            # and the detail page prints Created — both would contradict
            # the dates the dashboard counts.
            pdp.created_at = started_at
        if spec["status"] == "sent":
            # Its "Sent" version is dated two days back; the plan cannot be
            # younger than that (HRP-1076 review).
            pdp.created_at = now - timedelta(days=2)
        if spec.get("stuck"):
            # Dev-loop storyline: pin updated_at three weeks back so the
            # review/returned plan reads as stalled on the dashboard
            # (analytics.dev_loop flags no movement for >14 days).
            pdp.updated_at = now - timedelta(days=21)
        db.add(pdp)
        await db.flush()
        pdp_count += 1

        pdp_specialization_id = ctx.specializations[spec["specialization_key"]].id
        items_with_competence: list[tuple[PDPItem, uuid.UUID, str]] = []
        # Items start undone: the "sent" version shows the plan as handed
        # over, and ``_seed_pdp_versions`` brings them to the seeded state.
        seeded_items: list[tuple[PDPItem, bool]] = []
        for idx, item_spec in enumerate(items):
            competence = ctx.competences.get(item_spec["competence_key"])
            item = PDPItem(
                pdp_id=pdp.id,
                competence_id=competence.id if competence is not None else None,
                # HRP-737: an item built from an assessment is the
                # competence itself, as the HRP-731 button names it.
                title=item_spec.get("title")
                or (competence.title if competence is not None else ""),
                description=item_spec.get("description"),
                sort_index=idx * 10,
                is_passed=False,
                entity_type="competence" if competence is not None else "custom",
            )
            db.add(item)
            seeded_items.append((item, item_spec.get("is_passed", False)))
            if competence is not None:
                items_with_competence.append(
                    (item, competence.id, item_spec["competence_key"])
                )
        await db.flush()

        # HRP-713: the seeded plans used to carry items with no materials
        # at all, so every in_progress / review plan in the demo opened
        # empty while a plan the presenter creates on stage arrives full.
        # Reuse the product's own filler rather than a copy of it, capped
        # at the plan grade's target level exactly the way
        # ``_auto_generate_items_from_grade_link`` caps it (HRP-189).
        from app.modules.assessment.pdp_service import _attach_default_materials

        for item, competence_id, competence_key in items_with_competence:
            # HRP-737: a plan built from an assessment stops at the level the
            # assessment measured, as the HRP-731 button does. The seeded
            # reviews pin no level, so they ran every indicator up to
            # Advanced — every material of the competence belongs in it.
            target_sort = (
                None
                if spec.get("from_assessment")
                else ladder_level_sort.get(
                    (spec["grade_key"], spec["specialization_key"], competence_key)
                )
            )
            await _attach_default_materials(
                db,
                tenant_id,
                item.id,
                competence_id,
                pdp_specialization_id,
                up_to_skill_level_sort_index=target_sort,
            )
        await db.flush()

        await _seed_pdp_versions(
            db,
            pdp,
            seeded_items,
            sent_at=started_at or pdp.created_at,
            last_at=finished_at
            or (pdp.updated_at if spec.get("stuck") else now - timedelta(days=1)),
        )

    return (assessment_count, pdp_count)


async def _seed_exams(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> int:
    """Materialise MassExams + Questions + Options + PassMarks + Exam
    assignments (HRP-281 / S5).

    Returns the number of MassExam rows seeded for the summary
    payload. Idempotent on ``(tenant_id, title)`` for MassExam.
    """
    seeded = 0
    for spec in localize(MASS_EXAMS):
        existing = (
            await db.execute(
                select(MassExam).where(
                    MassExam.tenant_id == tenant_id,
                    MassExam.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue

        started_at = ended_at = finished_at = None
        status = spec["status"]
        if status in {"sent", "in_progress", "done", "cancelled"}:
            started_at = now - timedelta(days=14)
            ended_at = now + timedelta(days=14)
        if status in {"done", "cancelled"}:
            finished_at = now - timedelta(days=2)

        mass_exam = MassExam(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec.get("description"),
            initiator_id=owner_user_id,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            finished_at=finished_at,
        )
        db.add(mass_exam)
        await db.flush()
        seeded += 1

        question_objs: list[ExamQuestion] = []
        for q_idx, q_spec in enumerate(spec["questions"]):
            question = ExamQuestion(
                mass_exam_id=mass_exam.id,
                title=q_spec["title"],
                question_type=q_spec["type"],
                sort_index=q_idx * 10,
                weight=1,
                is_active=True,
            )
            db.add(question)
            await db.flush()
            question_objs.append(question)

            for o_idx, opt_spec in enumerate(q_spec["options"]):
                db.add(
                    QuestionOption(
                        question_id=question.id,
                        title=opt_spec["title"],
                        sort_index=o_idx,
                        is_correct=opt_spec["is_correct"],
                    )
                )

        db.add(
            ExamPassMark(
                mass_exam_id=mass_exam.id,
                grade_id=None,
                specialization_id=None,
                min_score_percent=spec["pass_mark_percent"],
                min_score_points=None,
            )
        )
        await db.flush()

        total_questions = len(question_objs)
        for emp_idx, assignment_status, score_percent in spec["employee_indices"]:
            employee = ctx.employees[emp_idx]
            exam_started_at = exam_finished_at = None
            if assignment_status in {"in_progress", "done"}:
                exam_started_at = now - timedelta(days=5)
            if assignment_status == "done":
                exam_finished_at = now - timedelta(days=1)

            exam_score = None
            if score_percent is not None and total_questions:
                exam_score = int(round(score_percent * total_questions / 100))
            exam = Exam(
                tenant_id=tenant_id,
                mass_exam_id=mass_exam.id,
                employee_id=employee.id,
                status=assignment_status,
                score=exam_score,
                max_score=total_questions if total_questions else None,
                started_at=exam_started_at,
                finished_at=exam_finished_at,
            )
            db.add(exam)
            await db.flush()

            if assignment_status != "done":
                continue

            # For done assignments seed one ExamAnswer per question — pick
            # the first option (deterministically) and mark it correct
            # only when ``score_percent`` says we should hit it.
            target_correct = exam_score or 0
            for idx, question in enumerate(question_objs):
                # Re-fetch the question's first option via the existing
                # session — avoids a cross-relationship round-trip from
                # the seed.
                first_option = (
                    await db.execute(
                        select(QuestionOption)
                        .where(QuestionOption.question_id == question.id)
                        .order_by(QuestionOption.sort_index)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                is_correct = idx < target_correct
                db.add(
                    ExamAnswer(
                        exam_id=exam.id,
                        question_id=question.id,
                        selected_option_ids=(
                            [str(first_option.id)] if first_option else []
                        ),
                        is_correct=is_correct,
                        score=1 if is_correct else 0,
                    )
                )
            await db.flush()

    return seeded


async def _seed_talent_market(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> int:
    """Materialise the Talent Market cards + relations (HRP-281 / S6).

    Returns the number of TalentCard rows seeded. Idempotent on
    ``(tenant_id, title)``.
    """
    today = now.date()
    seeded = 0
    for spec in localize(TALENT_CARDS):
        existing = (
            await db.execute(
                select(TalentCard).where(
                    TalentCard.tenant_id == tenant_id,
                    TalentCard.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue

        status = spec["status"]
        is_published = status in {"published", "completed"}
        published_at = now - timedelta(days=21) if is_published else None
        completed_at = now - timedelta(days=4) if status == "completed" else None
        cancelled_at = now - timedelta(days=10) if status == "cancelled" else None
        last_matched_at = (
            now - timedelta(days=2) if status in {"published", "completed"} else None
        )

        card = TalentCard(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec.get("description"),
            card_type=spec["card_type"],
            status=status,
            author_id=owner_user_id,
            division_id=ctx.divisions[spec["division_key"]].id,
            is_published=is_published,
            published_at=published_at,
            completed_at=completed_at,
            cancelled_at=cancelled_at,
            start_date=today - timedelta(days=30),
            end_date=(
                today + timedelta(days=90)
                if status != "cancelled"
                else today - timedelta(days=5)
            ),
            match_percent=spec["match_percent"],
            last_matched_at=last_matched_at,
        )
        db.add(card)
        await db.flush()
        seeded += 1

        for s_spec in spec.get("specializations", []):
            db.add(
                TalentCardSpecialization(
                    card_id=card.id,
                    specialization_id=ctx.specializations[
                        s_spec["specialization_key"]
                    ].id,
                    grade_id=(
                        ctx.grades[s_spec["grade_key"]].id
                        if s_spec.get("grade_key")
                        else None
                    ),
                    min_experience_years=s_spec.get("min_years"),
                )
            )

        for c_spec in spec.get("competences", []):
            competence = ctx.competences.get(c_spec["competence_key"])
            skill_level = ctx.skill_levels.get(c_spec["skill_level_key"])
            if competence is None or skill_level is None:
                continue
            db.add(
                TalentCardCompetence(
                    card_id=card.id,
                    competence_id=competence.id,
                    skill_level_id=skill_level.id,
                    match_percent=c_spec.get("match_percent"),
                )
            )

        for r_spec in spec.get("requirements", []):
            db.add(
                TalentCardRequirement(
                    card_id=card.id,
                    description=r_spec["description"],
                    min_experience_years=r_spec.get("min_years"),
                )
            )

        for cand_spec in spec.get("candidates", []):
            employee = ctx.employees[cand_spec["employee_index"]]
            cand_status = cand_spec["status"]
            reacted = cand_spec.get("reacted", cand_status in {"matched", "appointed"})
            response_at = now - timedelta(days=7) if reacted else None
            appointed_at = (
                now - timedelta(days=3) if cand_status == "appointed" else None
            )
            db.add(
                TalentCandidate(
                    card_id=card.id,
                    employee_id=employee.id,
                    status=cand_status,
                    match_score=cand_spec.get("match_score"),
                    response_at=response_at,
                    appointed_at=appointed_at,
                )
            )
        await db.flush()

    return seeded


async def _seed_recruitment_extras(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    legacy_vacancies: dict[str, Vacancy],
    now: datetime,
    with_interviews: bool = True,
) -> tuple[int, int, int]:
    """Layer additional recruitment fixtures onto the base seed (S7).

    Returns ``(extra_vacancy_count, extra_candidate_count,
    extra_interview_count)``. Idempotent: vacancies are looked up by
    ``(tenant_id, title)``, candidates by ``(tenant_id, email,
    archived_at IS NULL)`` (which matches the partial unique index
    shipped by the recruitment migration).
    """
    extra_vacancies: dict[str, Vacancy] = dict(legacy_vacancies)
    vacancy_count = candidate_count = interview_count = 0

    for spec in localize(EXTRA_VACANCIES):
        existing_vac = (
            await db.execute(
                select(Vacancy).where(
                    Vacancy.tenant_id == tenant_id,
                    Vacancy.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing_vac is not None:
            extra_vacancies[spec["key"]] = existing_vac
            continue
        anchor_division = ctx.divisions.get(spec.get("anchor_division_key", ""))
        vacancy = Vacancy(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec["description"],
            status=spec["status"],
            owner_id=owner_user_id,
            language=spec["language"],
            location=spec["location"],
            employment_type=spec["employment_type"],
            salary_min=_seed_salary(spec["salary_min"]),
            salary_max=_seed_salary(spec["salary_max"]),
            salary_currency=installation_currency(),
            division_id=anchor_division.id if anchor_division is not None else None,
            position_id=_position_id(ctx, spec),
            **_vacancy_overview(ctx, spec),
        )
        db.add(vacancy)
        await db.flush()
        await _link_position_pool(db, ctx, vacancy, spec)
        extra_vacancies[spec["key"]] = vacancy
        vacancy_count += 1

        db.add(
            VacancyProfile(
                tenant_id=tenant_id,
                vacancy_id=vacancy.id,
                profile_data=spec["profile"],
                version=1,
                language=spec["language"],
                generated_by="ai",
            )
        )
        # HRP-726: same library-linked requirements the headline vacancy
        # has carried since HRP-667. Without them the vacancy opens on
        # the "add competences from the library first" banner and the
        # internal-candidate match has nothing to score.
        _add_library_competences(db, tenant_id, ctx, vacancy, spec)
        await db.flush()

    # Keyed by candidate email → ``(CandidateVacancy, spec)`` so the
    # interview-creation pass below can pull the original spec without a
    # second lookup. The legacy ``_create_candidates`` helper at line
    # 1409 stores bare ``CandidateVacancy`` values under the same local
    # name; the shapes are intentionally different so don't unify the
    # two locals without rewriting both call sites.
    cv_for_interview: dict[str, tuple[CandidateVacancy, dict]] = {}
    # Keyed by the *fixture* email so the manager-round and analysis
    # passes below can look a row up by the spec they came from — the
    # internal applicant's Candidate carries his employee address, not
    # the fixture one.
    cv_by_spec_email: dict[str, CandidateVacancy] = {}
    extra_resumes = localize(EXTRA_PARSED_RESUMES)
    localized_candidates = localize(EXTRA_CANDIDATES)
    stage_ids = await _seed_funnel_stages(db, tenant_id)
    for spec in localized_candidates:
        extra_vac = extra_vacancies.get(spec["vacancy_key"])
        if extra_vac is None:
            # Legacy vacancy key the base seed didn't carry — skip
            # rather than fan out a misleading orphan candidate.
            continue
        # HRP-679: an ``employee_index`` spec is the internal applicant —
        # someone already on staff here applying for an open role. Both
        # halves of his identity come off the seeded ``User`` rather than
        # the spec: ``localized_name_pool`` translates the name *and* the
        # email, so a de/ru demo would otherwise pair an English candidate
        # with a localized employee and the two would read as strangers.
        employee_index = spec.get("employee_index")
        internal_user = (
            ctx.employee_users[employee_index] if employee_index is not None else None
        )
        if internal_user is not None:
            cand_email = internal_user.email
            cand_name = f"{internal_user.first_name} {internal_user.last_name}"
        else:
            # HRP-666 / HRP-1000: name and email both follow the seed
            # locale (see ``_create_candidates``).
            cand_email = translate(spec["email"])
            cand_name = translate(f"{spec['first_name']} {spec['last_name']}")
        existing_cand = (
            await db.execute(
                select(Candidate).where(
                    Candidate.tenant_id == tenant_id,
                    Candidate.email == cand_email,
                    Candidate.archived_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if existing_cand is not None:
            continue
        # HRP-679: ``is_employee`` is a join Candidate.person_id →
        # persons.id ← User.person_id, so the badge needs one Person row
        # shared by the candidate and the employee's user. Reusing an
        # already-linked Person keeps a re-seed of the same tenant from
        # minting a second one. Everyone else stays NULL (HRP-276 / H2
        # below): Person is a tenant-less registry, and only rows a
        # demo Candidate points at get swept by
        # ``purge_expired_demo_tenants``.
        person_id = None
        if internal_user is not None:
            if internal_user.person_id is None:
                person = Person(
                    email=cand_email,
                    first_name=internal_user.first_name,
                    last_name=internal_user.last_name,
                )
                db.add(person)
                await db.flush()
                internal_user.person_id = person.id
            person_id = internal_user.person_id
        candidate = Candidate(
            tenant_id=tenant_id,
            person_id=person_id,
            full_name=cand_name,
            email=cand_email,
            # HRP-1353: the card prints both; the catalog spells them for
            # the localized name, the internal applicant's included.
            phone=_translate_optional(spec.get("phone")),
            linkedin_url=_translate_optional(spec.get("linkedin")),
            location=spec.get("location"),
            current_position=spec.get("current_position"),
            years_of_experience=spec.get("years"),
            source=INVESTOR_MARKER,
            notes=spec.get("recruiter_note"),
        )
        # HRP-726: the candidate card's whole left column reads this
        # payload. Looked up by the *spec* email because the internal
        # applicant's real address comes off his seeded User row.
        resume = extra_resumes.get(spec["email"])
        if resume is not None:
            candidate.parsed_resume_jsonb = {
                **resume,
                "full_name": cand_name,
                "contacts": {
                    "email": cand_email,
                    "phone": _translate_optional(spec.get("phone")),
                    "linkedin": _translate_optional(spec.get("linkedin")),
                },
            }
        db.add(candidate)
        await db.flush()
        candidate_count += 1

        # ai_readiness is the funnel's signal that a transcript is
        # attached. When ``with_interviews=False`` the seed never
        # materialises the Interview row, so the badge must stay at
        # ``resume_only`` regardless of the spec's interview_kind —
        # otherwise the recruiter clicks through to a CV with no
        # corresponding Interview.
        #
        # HRP-726: a *scheduled* or still-uploading interview is not a
        # transcript. ``apply_ai_analysis_state`` recomputes this column
        # from the interviews it can see, so a mirror that claims more
        # than the data supports is a value the list overwrites on the
        # next read — the demo used to show both, depending on screen.
        # An archived interview does not count either: both product
        # derivations filter ``archived_at IS NULL``
        # (``apply_ai_analysis_state``, the reporting task), so a mirror
        # claiming a transcript here is overwritten on the next read.
        shape = INTERVIEW_SHAPES.get(spec["interview_kind"] or "")
        has_transcript = spec.get("analysis_mode") == "full" or (
            (shape or {}).get("transcription_status") == "completed"
            and (shape or {}).get("status") != "archived"
        )
        if has_transcript and with_interviews:
            ai_readiness_value = "resume_and_transcript"
        else:
            ai_readiness_value = "resume_only"
        cv = CandidateVacancy(
            tenant_id=tenant_id,
            candidate_id=candidate.id,
            vacancy_id=extra_vac.id,
            status=spec["status"],
            stage_id=stage_ids.get(_STATUS_TO_STAGE_CODE.get(spec["status"], "new")),
            attached_by=owner_user_id,
            ai_readiness=ai_readiness_value,
            ai_verdict=spec["ai_verdict"],
            ai_verdict_summary=spec["ai_summary"],
            ai_key_strength=spec["ai_strength"],
            ai_key_risk=spec["ai_risk"],
            ai_risk_mitigation=spec["ai_mitigation"],
        )
        db.add(cv)
        await db.flush()
        cv.ai_score = cv.ai_score_normalized = _seeded_ai_score(tenant_id, cv.id, spec)
        cv_by_spec_email[spec["email"]] = cv

        if spec["interview_kind"] is not None:
            cv_for_interview[cand_email] = (cv, spec)

    # HRP-726: manager rounds and analysis runs for the extras, through
    # exactly the same helpers the headline funnel uses. Rounds first,
    # same ordering reason as the base seed: the compact matrix and the
    # divergence badge read ``manager_score`` off the row.
    await _seed_manager_rounds(
        db,
        tenant_id,
        owner_user_id=owner_user_id,
        cv_by_email=cv_by_spec_email,
        now=now,
        specs=EXTRA_CANDIDATES,
    )

    for spec in localized_candidates:
        spec_cv = cv_by_spec_email.get(spec["email"])
        if spec_cv is None or not spec.get("analysis_mode"):
            continue
        interview_count += await _seed_spec_analysis(
            db,
            tenant_id,
            spec=spec,
            cv=spec_cv,
            owner_user_id=owner_user_id,
            now=now,
            with_interviews=with_interviews,
        )

    if not with_interviews:
        await db.flush()
        return (vacancy_count, candidate_count, 0)

    localized_shapes = localize(INTERVIEW_SHAPES)
    for cv, spec in cv_for_interview.values():
        shape = localized_shapes[spec["interview_kind"]]
        interview_date = now - timedelta(days=shape["days_ago"])
        duration_minutes = shape["duration_minutes"]
        duration_seconds = duration_minutes * 60 if duration_minutes else None
        title = f"{shape['title_prefix']}" + translate(
            f"{spec['first_name']} {spec['last_name']}"
        )
        # interview_service filters archived rows by archived_at IS NULL
        # (not by status), so a seeded 'archived' row needs both columns
        # set to stay out of normal list/detail responses.
        archived_at = interview_date if shape["status"] == "archived" else None
        archived_by = owner_user_id if shape["status"] == "archived" else None
        db.add(
            Interview(
                tenant_id=tenant_id,
                candidate_vacancy_id=cv.id,
                interviewer_id=owner_user_id,
                interview_date=interview_date,
                duration_minutes=duration_minutes,
                duration_seconds=duration_seconds,
                title=title,
                type=shape["type"],
                status=shape["status"],
                transcript=shape["transcript"],
                transcription_status=shape["transcription_status"],
                transcription_provider=(
                    "seeded" if shape["transcription_status"] == "completed" else None
                ),
                analysis_status=shape["analysis_status"],
                analysis_data=None,
                archived_at=archived_at,
                archived_by=archived_by,
                notes=translate("Investor demo interview (S7 extras)."),
            )
        )
        interview_count += 1
    await db.flush()

    return (vacancy_count, candidate_count, interview_count)


async def _seeded_candidacies(
    db: AsyncSession, tenant_id: uuid.UUID
) -> list[tuple[CandidateVacancy, Candidate, dict]]:
    """HRP-1353: the seed's own candidacies, in fixture order, each with
    its candidate's fixture spec (empty when none matches).

    Only candidates tagged ``INVESTOR_MARKER`` - the long-lived investor
    tenant (``seed_demo_investor.py``) keeps the candidacies its users
    added by hand, and the passes below must not rewrite them. Fixture
    order keeps the per-candidate variety stable from seed to seed. The
    internal applicant's employee email is his fixture email in every
    seed locale, so he keeps his fixture place too.
    """
    specs = {
        translate(spec["email"]): (n, spec)
        for n, spec in enumerate([*candidates(), *EXTRA_CANDIDATES])
    }
    rows = (
        await db.execute(
            select(CandidateVacancy, Candidate)
            .join(Candidate, Candidate.id == CandidateVacancy.candidate_id)
            .where(
                CandidateVacancy.tenant_id == tenant_id,
                Candidate.source == INVESTOR_MARKER,
            )
            .order_by(Candidate.email)
        )
    ).tuples()
    unknown: tuple[int, dict] = (len(specs), {})
    ranked = [
        (specs.get(candidate.email or "", unknown), cv, candidate)
        for cv, candidate in rows
    ]
    ranked.sort(key=lambda row: row[0][0])
    return [(cv, candidate, spec) for (_n, spec), cv, candidate in ranked]


def _held_interview_stage(spec: dict) -> str:
    """HRP-1353: the stage code the candidate's held interview took place
    on. The Interview row has no stage, so the fixture names it - on the
    spec or on its interview shape; a technical round when it does not."""
    shape = INTERVIEW_SHAPES.get(spec.get("interview_kind") or "") or {}
    return (
        spec.get("held_interview_stage")
        or shape.get("held_interview_stage")
        or "tech_interview"
    )


# HRP-1353: days a seeded candidate spent on each stage behind them.
_DAYS_ON_PASSED_STAGE = 4


async def _seed_stage_history(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> None:
    """HRP-1353: the stage moves that brought each candidate where they are.

    The vacancy Analytics tab reads the time on a stage off
    ``status_history`` and printed "---" on every stage while the seed
    wrote none. Each candidacy walks the default funnel's working stages
    up to the one it stands on, a few days apiece, and is added the day
    the walk starts - the Added date and the moves tell one story. The
    moves into the stages up to the one the first held interview took
    place on come before it; the moves past that stage follow it and end
    by yesterday. The stage it stands on does not change. The candidate
    is added with the earliest of their candidacies.
    """
    stages = (
        await db.execute(
            select(VacancyStage.id, VacancyStage.code)
            .where(
                VacancyStage.tenant_id == tenant_id,
                VacancyStage.vacancy_id.is_(None),
                VacancyStage.stage_type == "active",
            )
            .order_by(VacancyStage.sort_order)
        )
    ).all()
    order = [stage_id for stage_id, _code in stages]
    codes = [code for _id, code in stages]
    first_held = dict(
        (
            await db.execute(
                select(
                    Interview.candidate_vacancy_id, func.min(Interview.interview_date)
                )
                .where(Interview.tenant_id == tenant_id, Interview.interview_date < now)
                .group_by(Interview.candidate_vacancy_id)
            )
        )
        .tuples()
        .all()
    )
    added: dict[uuid.UUID, tuple[Candidate, datetime]] = {}
    for i, (cv, candidate, spec) in enumerate(await _seeded_candidacies(db, tenant_id)):
        if cv.stage_id not in order:
            continue
        path = order[: order.index(cv.stage_id) + 1]
        end = now - timedelta(days=1 + i % 5)
        held = first_held.get(cv.id)
        # The stage the interview took place on; one a self-hosted tenant
        # switched off puts every move before the interview.
        held_code = _held_interview_stage(spec)
        held_on = codes.index(held_code) if held_code in codes else len(codes)
        # Move k enters path[k + 1]: the first ``before`` moves precede
        # the held interview, the rest spread out between it and the end.
        before = len(path) - 1 if held is None else min(len(path) - 1, held_on)
        stays = [
            timedelta(days=_DAYS_ON_PASSED_STAGE + (i + k) % 3) for k in range(before)
        ]
        moves: list[datetime] = []
        if held is not None:
            after = len(path) - 1 - before
            last = end if end > held else now - timedelta(days=1)
            if last <= held:  # An interview from the last day: still after it.
                last = held + (now - held) / 2
            moves = [held + (last - held) * (j + 1) / after for j in range(after)]
            end = min(end, held - timedelta(days=1))
        at = end - sum(stays, timedelta())
        cv.created_at = cv.added_at = at
        if candidate.id not in added or at < added[candidate.id][1]:
            added[candidate.id] = (candidate, at)
        moves[:0] = [at + sum(stays[: k + 1], timedelta()) for k in range(before)]
        history = []
        for (from_id, to_id), changed in zip(
            itertools.pairwise(path), moves, strict=True
        ):
            history.append(
                {
                    "from_stage_id": str(from_id),
                    "to_stage_id": str(to_id),
                    "changed_at": changed.isoformat(),
                    "comment": None,
                    "changed_by": str(owner_user_id),
                }
            )
        cv.status_history = history
    # The candidates list's Added column.
    for candidate, at in added.values():
        candidate.created_at = at
    await db.flush()


# HRP-1353: profile criticality -> question priority, and the generator's
# upper bound on a set (``question_service._validate_question_count``).
_PRIORITY_BY_CRITICALITY = {
    "critical": "must_ask",
    "important": "should_ask",
    "desirable": "nice_to_ask",
}
_SEED_SET_SIZE = 15


async def _seed_question_sets(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
) -> None:
    """HRP-1353: a pre-interview question set for every seeded candidacy.

    The vacancy Questions tab and the candidate's question block read
    ``QuestionSet`` rows, which only the AI generator writes - so the demo,
    which calls no model, showed both empty everywhere. The set is the
    vacancy's latest competency profile, already in the seed locale: the
    first question of every competence, then the second, up to the
    generator's 15, each with the profile's good answer as what to listen
    for. Prepared the day the candidate is added, so after the stage
    history; a candidacy that has a set keeps it.
    """
    from app.modules.recruitment.common import normalize_competence_id
    from app.modules.recruitment.models import Question, QuestionSet

    profiles = dict(
        (
            await db.execute(
                select(VacancyProfile.vacancy_id, VacancyProfile.profile_data)
                .join(Vacancy, Vacancy.id == VacancyProfile.vacancy_id)
                .where(Vacancy.tenant_id == tenant_id)
                .order_by(VacancyProfile.version)
            )
        )
        .tuples()
        .all()
    )
    with_set = set(
        (
            await db.execute(
                select(QuestionSet.candidate_vacancy_id).where(
                    QuestionSet.tenant_id == tenant_id
                )
            )
        ).scalars()
    )
    for cv, _candidate, _spec in await _seeded_candidacies(db, tenant_id):
        if cv.id in with_set:
            continue
        competences = (profiles.get(cv.vacancy_id) or {}).get("competences") or []
        depth = max((len(c.get("questions") or []) for c in competences), default=0)
        picked = [
            (comp, question)
            for i in range(depth)
            for comp in competences
            for question in (comp.get("questions") or [])[i : i + 1]
        ][:_SEED_SET_SIZE]
        if not picked:
            continue
        question_set = QuestionSet(
            tenant_id=tenant_id,
            candidate_vacancy_id=cv.id,
            set_type="pre_interview",
            # Stored in English like the generator's default; the screen
            # names it in the interface language (``questionSetName``).
            name="Pre-interview set",
            status="ready",
            generation_mode="initial",
            created_by=owner_user_id,
            created_at=cv.added_at,
            generated_at=cv.added_at,
        )
        db.add(question_set)
        await db.flush()
        db.add_all(
            Question(
                tenant_id=tenant_id,
                question_set_id=question_set.id,
                text=question["text"],
                goal="verify_skill",
                priority=_PRIORITY_BY_CRITICALITY.get(
                    comp.get("criticality"), "should_ask"
                ),
                competence_id=normalize_competence_id(comp.get("id")),
                expected_answer_indicators=[question["good_answer"]],
                rationale=comp.get("why_important"),
                source="from_competency_indicator",
                sort_order=position,
                status="active",
            )
            for position, (comp, question) in enumerate(picked)
        )
    await db.flush()


async def _seed_misc(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> tuple[int, int]:
    """Drop in the small dictionary + notification fixtures (S8).

    Returns ``(dictionary_item_count, notification_count)``.

    Idempotent: dictionary items are upserted by
    ``(tenant_id, type, title)``; notifications by ``(tenant_id,
    recipient_id, template_id, context.subject_data)`` — the seed
    re-runs as a no-op for any row already present.
    """
    dict_count = 0
    for bucket in localize(CUSTOM_DICTIONARIES):
        for spec in bucket["items"]:
            existing = (
                await db.execute(
                    select(DictionaryItem).where(
                        DictionaryItem.tenant_id == tenant_id,
                        DictionaryItem.type == bucket["type"],
                        DictionaryItem.title == spec["title"],
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                continue
            db.add(
                DictionaryItem(
                    tenant_id=tenant_id,
                    type=bucket["type"],
                    title=spec["title"],
                    description=None,
                    sort_index=spec["sort_index"],
                    metadata_=DEMO_SEED_METADATA_MARKER,
                )
            )
            dict_count += 1
    await db.flush()

    # Cache template lookups so the loop doesn't do 10 round-trips.
    # Templates are pinned per locale (i18n F4); prefer the seed-locale
    # row per code and fall back to the English one so a template
    # missing its localized variant still produces a notification.
    template_codes = {n["template_code"] for n in NOTIFICATIONS}
    locale = seed_locale()
    template_rows = (
        (
            await db.execute(
                select(NotificationTemplate).where(
                    NotificationTemplate.code.in_(template_codes),
                    NotificationTemplate.locale.in_({locale, "en"}),
                )
            )
        )
        .scalars()
        .all()
    )
    templates_by_code: dict[str, NotificationTemplate] = {}
    for t in template_rows:
        current = templates_by_code.get(t.code)
        if current is None or (t.locale == locale and current.locale != locale):
            templates_by_code[t.code] = t

    notification_count = 0
    for spec in localize(NOTIFICATIONS):
        template = templates_by_code.get(spec["template_code"])
        if template is None:
            continue
        sent_at = (
            now - timedelta(days=spec["days_ago"]) if spec["status"] == "sent" else None
        )
        # ``recipient_index`` lets a future NOTIFICATIONS entry target a
        # non-owner recipient (e.g. an employee user) without making the
        # dedup check miss and grow duplicate rows on every reseed. The
        # default points at the demo owner.
        recipient_index = spec.get("recipient_index")
        if recipient_index is None or not (
            0 <= recipient_index < len(ctx.employee_users)
        ):
            recipient_id = owner_user_id
        else:
            recipient_id = ctx.employee_users[recipient_index].id
        # Idempotency check: same tenant + recipient + template +
        # subject_data already in the table = skip. The recipient_id
        # comes from spec, not a hard-coded owner_user_id, so future
        # employee-recipient rows stay dedup-correct.
        existing_row: Any = (
            await db.execute(
                select(Notification.id).where(
                    Notification.tenant_id == tenant_id,
                    Notification.recipient_id == recipient_id,
                    Notification.template_id == template.id,
                    Notification.context["subject_data"].astext == spec["subject_data"],
                )
            )
        ).first()
        if existing_row is not None:
            continue
        db.add(
            Notification(
                tenant_id=tenant_id,
                template_id=template.id,
                recipient_id=recipient_id,
                status=spec["status"],
                context={"subject_data": spec["subject_data"]},
                is_read=spec["is_read"],
                sent_at=sent_at,
            )
        )
        notification_count += 1
    await db.flush()

    return (dict_count, notification_count)


async def _seed_work(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> tuple[int, int]:
    """Competence → primitive mapping + the work containers Coverage reads.

    Returns ``(mapped_competence_count, container_count)``.

    Idempotent on both halves: the mapping is upserted per competence, the
    containers are matched by ``(tenant_id, title)``. The mapping goes in
    first — a container is useless to the human layer without it.
    """
    primitives = {
        p.code: p
        for p in (
            (await db.execute(select(Primitive).where(Primitive.retired_in.is_(None))))
            .scalars()
            .all()
        )
    }
    # An empty catalog means migration ``v2prim01`` has not run on this
    # database. Nothing to link to, so the work fixtures are skipped whole
    # rather than half-seeded.
    if not primitives:
        logger.warning("demo seed: primitive catalog is empty, skipping work fixtures")
        return (0, 0)

    mapped = 0
    for competence_key, codes in COMPETENCE_PRIMITIVES.items():
        competence = ctx.competences.get(competence_key)
        if competence is None:
            continue
        existing = (
            await db.execute(
                select(CompetenceMappingState).where(
                    CompetenceMappingState.competence_id == competence.id
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue
        # Through the service, so the seed cannot drift from the invariant
        # it keeps (``tenant_id`` on both tables mirrors the competence).
        # ``reviewed``, not ``ai_suggested``: the demo tenant must look
        # like a company that has confirmed its mapping, and coverage
        # leaves a confirmed mapping alone instead of scheduling an LLM
        # run the moment a visitor opens the page.
        await apply_mapping(
            db,
            competence,
            [code for code in codes if code in primitives],
            status="reviewed",
            reviewed_by_id=owner_user_id,
            commit=False,
        )
        mapped += 1
    await db.flush()

    # HRP-1194: the agents the company already runs - the row "I already use
    # this" writes, a name and a built-in agent type. Before the containers:
    # the summary stored below counts the work they do.
    packs = {
        p.code: p.id
        for p in (
            await db.execute(
                select(AIAgentPack).where(
                    AIAgentPack.tenant_id.is_(None), AIAgentPack.is_active.is_(True)
                )
            )
        ).scalars()
    }
    agent_ids: dict[str, uuid.UUID] = {}
    keyed = set(
        (
            await db.execute(
                select(AIAgentKey.agent_id).where(
                    AIAgentKey.tenant_id == tenant_id, AIAgentKey.revoked_at.is_(None)
                )
            )
        ).scalars()
    )
    for agent_spec in localize(DEMO_AGENTS):
        if agent_spec["pack"] not in packs:
            continue
        taken = (
            await db.execute(
                select(AIAgent.id).where(
                    AIAgent.tenant_id == tenant_id,
                    func.lower(AIAgent.name) == agent_spec["name"].lower(),
                )
            )
        ).scalar()
        if taken is None:
            agent = AIAgent(
                tenant_id=tenant_id,
                name=agent_spec["name"],
                pack_id=packs[agent_spec["pack"]],
                category=agent_spec["category"],
                data_classification=agent_spec["data_classification"],
            )
            db.add(agent)
            await db.flush()
            taken = agent.id
        agent_ids[agent_spec["key"]] = taken
        # HRP-1295: reporting, with a key nobody holds - the hash of bytes
        # thrown away here.
        if agent_spec.get("run_key") and taken not in keyed:
            raw = RUN_KEY_PREFIX + secrets.token_urlsafe(32)
            db.add(
                AIAgentKey(
                    tenant_id=tenant_id,
                    agent_id=taken,
                    key_hash=run_key_hash(raw),
                    prefix=raw[:RUN_KEY_SHOWN],
                    created_by=owner_user_id,
                )
            )
    await db.flush()

    container_count = 0
    for spec in localize(WORK_CONTAINERS):
        existing_id = (
            await db.execute(
                select(WorkContainer.id).where(
                    WorkContainer.tenant_id == tenant_id,
                    WorkContainer.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing_id is not None:
            continue
        accepted = spec["status"] == "active"
        container = WorkContainer(
            tenant_id=tenant_id,
            type=spec["type"],
            title=spec["title"],
            description=spec["description"],
            goal=spec["goal"],
            status=spec["status"],
            owner_id=owner_user_id,
            created_by_id=owner_user_id,
            source=spec["source"],
            catalog_version=CATALOG_VERSION,
            gap_default_label=spec["gap_default_label"],
            # HRP-810: the demo shows Coverage to every persona.
            visibility="company",
        )
        db.add(container)
        await db.flush()
        # 1-based, like every other writer of WorkStep.position: the UI
        # prints the position verbatim.
        for position, step_spec in enumerate(spec["steps"], start=1):
            step = WorkStep(
                tenant_id=tenant_id,
                container_id=container.id,
                position=position,
                title=step_spec["title"],
                description=step_spec["description"],
                phase=step_spec["phase"],
                subject_area=step_spec["subject_area"],
                responsibility=step_spec["responsibility"],
                hours_per_run=Decimal(str(step_spec["hours_per_run"])),
                runs_per_year=step_spec["runs_per_year"],
                output_type=step_spec["output_type"],
                state="accepted" if accepted else "system_suggested",
                # HRP-1291 / HRP-1325: the bot the company put on the step,
                # with its role where that is not the one the step's
                # capabilities give - what the step's PATCH would store.
                manual_agent_id=agent_ids.get(step_spec.get("bot", "")),
                manual_pack_id=packs.get(step_spec.get("pack", "")),
            )
            db.add(step)
            await db.flush()
            # HRP-1295: what the bot reported over the 30 days before the
            # sandbox opened, spread a day apart.
            reported = step_spec.get("runs_30d")
            if reported and reported["agent"] in agent_ids:
                db.add_all(
                    WorkStepRun(
                        tenant_id=tenant_id,
                        container_id=container.id,
                        step_id=step.id,
                        agent_id=agent_ids[reported["agent"]],
                        status=status,
                        count=total // 30 + (day < total % 30),
                        finished_at=now - timedelta(days=day, hours=2),
                    )
                    for status, total in reported.items()
                    if status != "agent"
                    for day in range(30)
                    if total // 30 + (day < total % 30)
                )
            db.add_all(
                WorkStepPrimitive(
                    tenant_id=tenant_id,
                    step_id=step.id,
                    primitive_id=primitives[code].id,
                    source="system_suggested",
                    # The company confirmed the model's codes when it
                    # accepted the breakdown; a draft one is still the
                    # model's word alone.
                    confirmed_at=now if accepted else None,
                )
                for code in step_spec["primitives"]
                if code in primitives
            )
            # HRP-1278: the demo calls no model, so the "not about this
            # step" verdicts are authored; fresh, so nothing asks again.
            db.add_all(
                WorkStepCompetenceFit(
                    tenant_id=tenant_id,
                    step_id=step.id,
                    competence_id=ctx.competences[key].id,
                    fits=False,
                    fingerprint=fit_service.fingerprint_of(
                        container, step, ctx.competences[key]
                    ),
                )
                for key in step_spec.get("unfit", ())
                if key in ctx.competences
            )
        # HRP-862: the list column reads the summary stored on the
        # container, and nobody has opened a freshly seeded process yet -
        # without this the demo opens on a dash where the figures belong.
        # In the seed's own transaction, so it is one write, not a commit.
        # A process seeded without steps (HRP-1176) has no figures yet.
        await db.flush()
        if spec["steps"]:
            container.coverage_summary = coverage.summary_of(
                await coverage.compute(
                    db,
                    tenant_id,
                    container.id,
                    user_id=owner_user_id,
                    schedule_mapping=False,
                    # The summary follows the modes and the agents: the
                    # tenant's people are not queried once per container.
                    people=False,
                )
            )
        container_count += 1
    await db.flush()

    return (mapped, container_count)


async def _seed_consents(
    db: AsyncSession, tenant_id: uuid.UUID, *, now: datetime
) -> int:
    """Every seeded candidate has signed the consent (HRP-979).

    Recruitment refuses AI processing for a candidate without a signed,
    unrevoked ``ConsentRequest``; the demo's analysed candidates would
    otherwise fail on the first re-run. One signed request per seeded
    candidate on the tenant's active template (seeded when there is
    none — the table allows one active row per tenant), and the
    candidate's interviews carry the signature the way signing a real
    link stamps them. Signed a month back, before any seeded interview.
    """
    template = (
        await db.execute(
            select(ConsentTemplate).where(
                ConsentTemplate.tenant_id == tenant_id,
                ConsentTemplate.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if template is None:
        spec = localize(CONSENT_TEMPLATE)
        template = ConsentTemplate(
            tenant_id=tenant_id,
            name=spec["name"],
            body=spec["body"],
            language=seed_locale(),
            is_active=True,
        )
        db.add(template)
        await db.flush()

    signed_at = now - timedelta(days=30)
    seeded = (
        (
            await db.execute(
                select(Candidate).where(
                    Candidate.tenant_id == tenant_id,
                    Candidate.source == INVESTOR_MARKER,
                )
            )
        )
        .scalars()
        .all()
    )
    for candidate in seeded:
        db.add(
            ConsentRequest(
                tenant_id=tenant_id,
                candidate_id=candidate.id,
                template_id=template.id,
                token=secrets.token_urlsafe(32),
                email=candidate.email or "",
                status="signed",
                signed_at=signed_at,
                last_sent_at=signed_at - timedelta(hours=2),
                created_at=signed_at - timedelta(hours=2),
                # The signing link of a request signed long ago; a year
                # keeps it from reading as about to lapse in any demo.
                expires_at=now + timedelta(days=365),
            )
        )
    interviews = (
        (
            await db.execute(
                select(Interview)
                .join(
                    CandidateVacancy,
                    CandidateVacancy.id == Interview.candidate_vacancy_id,
                )
                .join(Candidate, Candidate.id == CandidateVacancy.candidate_id)
                .where(
                    Interview.tenant_id == tenant_id,
                    Candidate.source == INVESTOR_MARKER,
                )
            )
        )
        .scalars()
        .all()
    )
    for interview in interviews:
        interview.consent_signed_at = signed_at
        interview.consent_template_id = template.id
    await db.flush()
    return len(seeded)


async def _already_seeded(db: AsyncSession, tenant_id: uuid.UUID) -> bool:
    found = (
        await db.execute(
            select(Candidate.id)
            .where(
                Candidate.tenant_id == tenant_id,
                Candidate.source == INVESTOR_MARKER,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    return found is not None


def _division_id(ctx: CompanyContext, spec: dict) -> uuid.UUID | None:
    """Resolve a vacancy fixture's ``anchor_division_key``."""
    division = ctx.divisions.get(spec.get("anchor_division_key", ""))
    return division.id if division is not None else None


def _position_id(ctx: CompanyContext, spec: dict) -> uuid.UUID | None:
    """Resolve a vacancy fixture's ``position_key`` against the ladder."""
    position = ctx.positions.get(spec.get("position_key", ""))
    return position.id if position is not None else None


def _vacancy_overview(ctx: CompanyContext, spec: dict) -> dict[str, Any]:
    """HRP-1353: the Overview tab's text blocks and hiring manager.

    The tab prints every one of them and printed "---" for all of them.
    ``tasks_main`` keeps the investor marker ``seed_demo_investor.py
    --reset`` finds the vacancy by; the tab reads its ``text``.
    ``hiring_manager_index`` points into ``EMPLOYEE_ASSIGNMENTS``.
    """
    users = ctx.employee_users
    index = spec.get("hiring_manager_index")
    return {
        "requirements": spec.get("requirements"),
        "responsibilities": spec.get("responsibilities"),
        "conditions": spec.get("conditions"),
        "tasks_main": {
            "demo_investor": True,
            "key": spec["key"],
            "text": spec.get("tasks_main"),
        },
        "tasks_additional": {"text": spec.get("tasks_additional")},
        "tasks_kpi": {"text": spec.get("tasks_kpi")},
        "hiring_manager_id": (
            users[index].id if index is not None and index < len(users) else None
        ),
    }


async def _link_position_pool(
    db: AsyncSession, ctx: CompanyContext, vacancy: Vacancy, spec: dict
) -> None:
    """HRP-1353: the vacancy's specialization and grade are its position's -
    the only pair the Overview editor accepts for that position. The
    vacancy is new, so plain junction rows (the HRP-180 route: no load of
    the relationship collections)."""
    position = ctx.positions.get(spec.get("position_key", ""))
    if position is None:
        return
    if position.specialization_id is not None:
        await db.execute(
            insert(vacancy_specializations_table).values(
                vacancy_id=vacancy.id, specialization_id=position.specialization_id
            )
        )
    if position.grade_id is not None:
        await db.execute(
            insert(vacancy_grades_table).values(
                vacancy_id=vacancy.id, grade_id=position.grade_id
            )
        )


def _add_library_competences(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    vacancy: Vacancy,
    spec: dict,
) -> None:
    """HRP-667: library-linked requirements the internal matcher scores on.

    Silently skips a pair the competence ladder does not carry — a
    stripped-down seed should lose a requirement row, not the vacancy.
    """
    for c_spec in spec.get("library_competences", []):
        competence = ctx.competences.get(c_spec["competence_key"])
        skill_level = ctx.skill_levels.get(c_spec["skill_level_key"])
        if competence is None or skill_level is None:
            continue
        db.add(
            VacancyCompetence(
                tenant_id=tenant_id,
                vacancy_id=vacancy.id,
                competence_id=competence.id,
                skill_level_ids=[str(skill_level.id)],
                source="manual",
            )
        )


async def _create_vacancies(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    anchor_division_id: uuid.UUID | None,
) -> dict[str, Vacancy]:
    vacancy_objs: dict[str, Vacancy] = {}
    for spec in localize(VACANCIES):
        vacancy = Vacancy(
            tenant_id=tenant_id,
            title=spec["title"],
            description=spec["description"],
            status=spec["status"],
            owner_id=owner_user_id,
            language=spec["language"],
            location=spec["location"],
            employment_type=spec["employment_type"],
            salary_min=_seed_salary(spec["salary_min"]),
            salary_max=_seed_salary(spec["salary_max"]),
            salary_currency=installation_currency(),
            # The headline role anchors on the engineering division the
            # caller picked; HRP-726 gives the supporting roles their own
            # named division so the list stops printing "---" there too.
            # A tenant whose structure lacks the division still seeds —
            # the lookup just yields None.
            division_id=(
                anchor_division_id
                if spec["key"] == "senior-backend"
                else _division_id(ctx, spec)
            ),
            # HRP-726: the vacancy list's Position column reads this FK
            # and printed "---" on all seven roles while it stayed NULL.
            position_id=_position_id(ctx, spec),
            **_vacancy_overview(ctx, spec),
        )
        db.add(vacancy)
        await db.flush()
        await _link_position_pool(db, ctx, vacancy, spec)
        vacancy_objs[spec["key"]] = vacancy

        db.add(
            VacancyProfile(
                tenant_id=tenant_id,
                vacancy_id=vacancy.id,
                profile_data=spec["profile"],
                version=1,
                language=spec["language"],
                generated_by="ai",
            )
        )

        # HRP-667: library-linked requirements, so "search inside first"
        # has something the talent-market matcher can score employees on.
        _add_library_competences(db, tenant_id, ctx, vacancy, spec)

    await db.flush()
    return vacancy_objs


# HRP-666: the demo tenant is created outside ``auth.service.register``,
# so nothing ever seeded its funnel — every demo candidate sat in a Stage
# dropdown with zero options and an empty cell. Fixture ``status`` values
# map onto the canonical default funnel codes
# (``recruitment.common.DEFAULT_RECRUITMENT_STAGES``).
_STATUS_TO_STAGE_CODE: dict[str, str] = {
    "new": "new",
    "screen": "screening",
    "interview": "tech_interview",
    "offer": "offer",
}


async def _seed_funnel_stages(
    db: AsyncSession, tenant_id: uuid.UUID
) -> dict[str, uuid.UUID]:
    """Seed the tenant default funnel and return ``code -> stage id``."""
    from app.modules.recruitment.vacancy_service import (
        seed_default_recruitment_stages,
    )

    await seed_default_recruitment_stages(db, tenant_id)
    rows = (
        (
            await db.execute(
                select(VacancyStage).where(
                    VacancyStage.tenant_id == tenant_id,
                    VacancyStage.vacancy_id.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    return {row.code: row.id for row in rows}


async def _create_candidates(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    vacancy_objs: dict[str, Vacancy],
    with_interviews: bool = True,
) -> dict[str, CandidateVacancy]:
    """Seed the base candidates; returns every ``CandidateVacancy`` by email.

    HRP-666: the caller needs the rows for two follow-up passes (the
    completed interviews and the manager assessment rounds), so this
    returns all of them rather than only the interviewed ones — the
    ``interview`` / ``manager_scores`` flags on the spec decide who gets
    what.
    """
    cv_by_email: dict[str, CandidateVacancy] = {}
    stage_ids = await _seed_funnel_stages(db, tenant_id)
    for spec in localize(candidates()):
        # HRP-276 / H2: do not mint Person rows for demo seed candidates.
        # Person is a tenant-less global registry — every demo session
        # otherwise leaks 8 orphan rows that survive Tenant deletion
        # (CASCADE goes Person → Candidate, not the other way round).
        # Candidate.person_id has been nullable since HRP-181 REDO, and
        # all displayable fields (full_name, email, phone) are already
        # denormalised onto Candidate itself.
        candidate = Candidate(
            tenant_id=tenant_id,
            person_id=None,
            # HRP-666: candidate names are display text, same as employee
            # names — a ru/de demo staffed by a Latin cast reads as a bug.
            # HRP-1000: so is everything else on the card that names the
            # person — email, phone, LinkedIn follow the localized name
            # through explicit catalog entries, the way employee emails
            # do (HRP-647). The *spec* email stays the fixture's key
            # (``cv_by_email``, the resume lookup).
            full_name=translate(f"{spec['first_name']} {spec['last_name']}"),
            email=translate(spec["email"]),
            phone=_translate_optional(spec.get("phone")),
            location=spec.get("location"),
            current_position=spec.get("current_position"),
            years_of_experience=spec.get("years"),
            linkedin_url=_translate_optional(spec.get("linkedin")),
            source=INVESTOR_MARKER,
            notes=spec.get("recruiter_note"),
        )
        # HRP-680: the resume-only citation chips are click-to-locate
        # into this payload — without it the drill-down had nowhere to
        # go. ``full_name`` and ``contacts`` come off the row rather
        # than the fixture, so the localized name does not need a second
        # set of catalog entries.
        resume = PARSED_RESUMES.get(spec["email"])
        if resume is not None:
            candidate.parsed_resume_jsonb = {
                **localize(resume),
                "full_name": candidate.full_name,
                "contacts": {
                    "email": candidate.email,
                    "phone": candidate.phone,
                    "linkedin": candidate.linkedin_url,
                },
            }
        db.add(candidate)
        await db.flush()

        # HRP-726: with ``with_interviews=False`` an interview-backed
        # candidate is genuinely un-analysed — same rule as
        # ``_seed_spec_analysis`` and the extras: readiness stays
        # ``resume_only`` and the verdict mirror stays at the row default
        # instead of advertising a run no Interview row stands behind.
        analysed = with_interviews or not spec["interview"]
        cv = CandidateVacancy(
            tenant_id=tenant_id,
            candidate_id=candidate.id,
            vacancy_id=vacancy_objs[spec["vacancy_key"]].id,
            status=spec["status"],
            stage_id=stage_ids.get(_STATUS_TO_STAGE_CODE.get(spec["status"], "new")),
            attached_by=owner_user_id,
            ai_readiness=(
                "resume_and_transcript"
                if spec["interview"] and with_interviews
                else "resume_only"
            ),
            ai_verdict=spec["ai_verdict"] if analysed else "pending",
            ai_verdict_summary=spec["ai_summary"] if analysed else None,
            ai_key_strength=spec["ai_strength"] if analysed else None,
            ai_key_risk=spec["ai_risk"] if analysed else None,
            ai_risk_mitigation=spec["ai_mitigation"] if analysed else None,
        )
        db.add(cv)
        await db.flush()
        if analysed:
            cv.ai_score = cv.ai_score_normalized = _seeded_ai_score(
                tenant_id, cv.id, spec
            )

        # Key by the ASCII-only email instead of the display name so
        # locale-dependent ``Candidate.full_name`` (HRP-666) can't
        # silently break the lookups below.
        cv_by_email[spec["email"]] = cv

    return cv_by_email


async def _seed_manager_rounds(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    cv_by_email: dict[str, CandidateVacancy],
    now: datetime,
    specs: list[dict] | None = None,
) -> int:
    """Lay down completed manager assessment rounds (HRP-666).

    Without these the MANAGER column, the % match and the whole
    manager-vs-AI divergence story are empty on every demo row — the AI
    was the only voice in the product's headline comparison.

    Everything goes through the production path: a round, one submitted
    evaluation sheet per evaluator, ``AssessmentCompetenceScore`` rows,
    then ``recompute_manager_score`` — the same function the Submit
    button calls. The vacancy's scale is snapshotted first (also the
    production behaviour, ``_snapshot_vacancy_scale``): the Compact
    matrix rebases round levels through that snapshot, so without it a
    manager's ``4`` and the AI's ``4.5`` would be compared as if they
    lived on the same scale and every scored cell would read divergent.
    """
    from app.modules.recruitment.common import normalize_competence_id
    from app.modules.recruitment.manager_assessment_models import (
        AssessmentCompetenceScore,
        AssessmentRound,
        RecruitmentAssessment,
    )
    from app.modules.recruitment.manager_assessment_service import (
        _snapshot_vacancy_scale,
        recompute_manager_score,
    )

    scored = 0
    # HRP-726: the extras call this with their own fixture list — the
    # supporting funnels need the MANAGER column filled by the same
    # production path, not by a second hand-rolled writer.
    for spec in candidates() if specs is None else specs:
        levels: dict[str, int] = spec.get("manager_scores") or {}
        cv = cv_by_email.get(spec["email"])
        if not levels or cv is None:
            continue
        vacancy = await db.get(Vacancy, cv.vacancy_id)
        if vacancy is None:
            continue
        await _snapshot_vacancy_scale(db, vacancy)

        rd = AssessmentRound(
            tenant_id=tenant_id,
            candidate_vacancy_id=cv.id,
            type="interview",
            round_number=1,
            status="complete",
            created_by=owner_user_id,
            completed_at=now - timedelta(days=1),
        )
        db.add(rd)
        await db.flush()
        sheet = RecruitmentAssessment(
            tenant_id=tenant_id,
            round_id=rd.id,
            evaluator_type="user",
            evaluator_user_id=owner_user_id,
            status="submitted",
            submitted_at=now - timedelta(days=1),
        )
        db.add(sheet)
        await db.flush()
        for slug, level in levels.items():
            comp_uuid = normalize_competence_id(slug)
            if comp_uuid is None:
                logger.warning("demo seed: unknown manager-score slug %r", slug)
                continue
            db.add(
                AssessmentCompetenceScore(
                    tenant_id=tenant_id,
                    assessment_id=sheet.id,
                    competence_id=comp_uuid,
                    score_value=level,
                    score_source="manual",
                )
            )
        await db.flush()
        await recompute_manager_score(db, tenant_id, cv.id)
        scored += 1
    return scored


def _build_elena_interview(
    *,
    tenant_id: uuid.UUID,
    cv: CandidateVacancy,
    owner_user_id: uuid.UUID,
    now: datetime,
    transcript: str,
) -> Interview:
    from app.modules.recruitment.media_duration import get_audio_duration_seconds

    # HRP-980: as long as the recording the transcript's timecodes come
    # from, the way an upload is probed - also when no storage takes it.
    recording = elena_recording()
    seconds = get_audio_duration_seconds(str(recording)) if recording else None
    return Interview(
        tenant_id=tenant_id,
        candidate_vacancy_id=cv.id,
        interviewer_id=owner_user_id,
        interview_date=now - timedelta(days=2),
        duration_minutes=max(1, round(seconds / 60)) if seconds else None,
        duration_seconds=round(seconds) if seconds else None,
        title=translate("Technical + system design — Elena Volkova"),
        # HRP-980: a seeded transcript; ``_attach_seed_recording`` makes it
        # audio when the recording lands.
        type="text_transcript",
        status="completed",
        transcript=transcript,
        transcription_status="completed",
        transcription_provider="seeded",
        analysis_status="completed",
        analysis_data=localize(ELENA_INTERVIEW_ANALYSIS),
        notes=translate("Investor demo interview."),
    )


def elena_recording() -> Path | None:
    """The voiced recording of Elena's interview in the seed locale (HRP-980).

    The one seeded interview with media, so a click on one of its citations
    seeks the recording to the quoted line. Each transcript line is voiced
    on its own and starts at its ``[HH:MM:SS]``
    (``scripts/generate_demo_interview_audio.py``). The recordings ship
    with the enterprise edition only, in ``ee/demo_seed/``, where the demo
    sandbox lives: a community build has none, and the interview stays a
    text transcript.
    """
    from app.modules.demo.seed_i18n import ee_asset_path, seed_locale

    locale = seed_locale()
    names = ["interview-recording-elena.mp3"]
    if locale != "en":
        names.insert(0, f"interview-recording-elena.{locale}.mp3")
    for name in names:
        path = ee_asset_path(name)
        if path is not None and path.is_file():
            return path
    return None


async def _attach_seed_recording(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
    *,
    owner_user_id: uuid.UUID,
) -> bool:
    """Upload the seed recording for this tenant and attach it as audio.

    Stored under ``tenants/<id>/`` — the prefix the demo purge sweeps
    (``demo.tasks._purge_tenant_s3_assets``) — so it leaves with the
    tenant. Without object storage, or without the asset, the interview
    simply stays a text transcript and its citations render as text.
    """
    import asyncio

    from app.core.s3 import upload_file
    from app.modules.storage.models import File

    recording = elena_recording()
    if recording is None:
        return False
    data = recording.read_bytes()
    key = f"tenants/{tenant_id}/interviews/{interview.id}/recording.mp3"
    if await asyncio.to_thread(upload_file, data, key, "audio/mpeg") is None:
        return False
    file_row = File(
        tenant_id=tenant_id,
        name="recording.mp3",
        # The name a Download saves it under.
        original_name=f"{interview.title}.mp3",
        path=key,
        size=len(data),
        mime_type="audio/mpeg",
        uploaded_by=owner_user_id,
        entity_type="interview",
        entity_id=interview.id,
    )
    db.add(file_row)
    await db.flush()
    interview.audio_file_id = file_row.id
    interview.type = "audio"
    interview.file_s3_key = key
    interview.file_size_bytes = len(data)
    interview.file_mime = "audio/mpeg"
    # A file the seed generated itself; there is nothing to scan.
    interview.av_status = "skipped"
    return True


def _build_tomas_interview(
    *,
    tenant_id: uuid.UUID,
    cv: CandidateVacancy,
    owner_user_id: uuid.UUID,
    now: datetime,
    transcript: str,
) -> Interview:
    return Interview(
        tenant_id=tenant_id,
        candidate_vacancy_id=cv.id,
        interviewer_id=owner_user_id,
        interview_date=now - timedelta(days=5),
        duration_minutes=42,
        duration_seconds=42 * 60,
        title=translate("Recruiter screen — Tomás Becker"),
        type="text_transcript",
        status="completed",
        transcript=transcript,
        transcription_status="completed",
        transcription_provider="seeded",
        analysis_status="completed",
        analysis_data=localize(TOMAS_INTERVIEW_ANALYSIS),
        notes=translate("Investor demo interview."),
    )


def _build_seed_assessment_rows(analysis: dict) -> list[dict]:
    """AIAssessment payload rows for one seeded interview analysis.

    Single source for the three writers: the rows persisted on the seeded
    interview (so the compact matrix is populated before anyone clicks
    Analyze — HRP-250), the pre-populated cache payload a re-analyze
    replays (HRP-276 / L3), and the killswitch replay. The fixture is in
    the same shape the real LLM path writes (HRP-598), so score / status /
    citations / reasoning copy straight across; only ``competence_id`` is
    minted from the profile slug into the namespace the matrix reads back
    (HRP-275).
    """
    from app.modules.recruitment.common import normalize_competence_id

    rows: list[dict] = []
    for ca in analysis.get("competence_assessments", []) or []:
        slug = (ca.get("competence_id") or "").strip()
        if not slug:
            # HRP-275: every writer must key off the same slug the
            # killswitch and the Compact matrix use; without it the
            # cache-hit branch would resurrect the label-derived UUIDs
            # the rest of the system stopped recognising.
            logger.warning(
                "demo seed: skipping assessment without a competence_id slug"
            )
            continue
        comp_uuid = normalize_competence_id(slug)
        if comp_uuid is None:
            continue
        rows.append(
            {
                "competence_id": str(comp_uuid),
                "score": ca.get("score"),
                "status": ca.get("status") or "not_covered",
                "citations": ca.get("citations") or [],
                "reasoning": ca.get("reasoning"),
            }
        )
    return rows


def _seed_ai_assessments(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
) -> list[dict]:
    """Persist the ready AI assessment rows of a seeded interview.

    HRP-250 acceptance: a freshly cloned demo tenant shows the finished
    AI evaluation with citations straight away. The seed already stored
    ``analysis_status='completed'`` plus ``analysis_data``, but the
    compact matrix reads AIAssessment rows — without them every
    competence rendered ``--`` until someone pressed Analyze.
    """
    rows = _build_seed_assessment_rows(interview.analysis_data or {})
    for row in rows:
        db.add(
            AIAssessment(
                tenant_id=tenant_id,
                interview_id=interview.id,
                competence_id=uuid.UUID(row["competence_id"]),
                score=row["score"],
                status=row["status"],
                citations=row["citations"],
                reasoning=row["reasoning"],
            )
        )
    return rows


def _seed_analysis_run(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    cv: CandidateVacancy,
    owner_user_id: uuid.UUID,
    mode: str,
    analysis: dict[str, Any],
    interview: Interview | None = None,
    next_step: str | None = None,
) -> None:
    """Persist a finished ``AIAnalysisRun`` behind a seeded candidate.

    The candidate card's AI Insights block is driven by runs, so a demo
    without them offered "Analyze" on a candidate who had already been
    analysed. The raw ``analysis_data`` is the same payload the real
    finalizer writes, and ``AIAnalysisRunRead`` keeps its role-filtered
    halves (red flags, process findings) server-side.

    Two modes, one shape (HRP-710):

    * ``full`` — interview-backed, so it carries the ``interview_id`` and
      the caller picks the next step. The mirror columns on the candidate
      row are the same two the real finalizer stamps, so the candidates
      table renders the mode sub-badge next to the verdict instead of a
      bare chip.
    * ``resume_only`` — no interview (that is the point), and no
      ``resume_snapshot_hash``: the seed writes the parsed resume onto
      ``Candidate`` without a ``CandidateFile``, so the staleness check
      has no current hash to compare against and correctly stays quiet.
      The candidate card's resume citation chips only render for a run in
      this mode — ``extract_resume_excerpts`` returns ``[]`` for ``full``
      by design, because a full run cites the transcript instead — so
      without one the whole click-to-locate drill-down is unreachable on
      the demo.
    """
    cv.ai_analysis_mode = mode
    cv.ai_data_completeness = analysis.get("data_completeness")
    db.add(
        AIAnalysisRun(
            tenant_id=tenant_id,
            candidate_vacancy_id=cv.id,
            mode=mode,
            status="completed",
            data_completeness=analysis.get("data_completeness"),
            interview_id=interview.id if interview is not None else None,
            verdict=analysis.get("verdict"),
            verdict_summary=analysis.get("verdict_summary"),
            key_strength=analysis.get("key_strength"),
            key_risk=analysis.get("key_risk"),
            risk_mitigation=analysis.get("risk_mitigation"),
            recommendation_for_next_step=(
                next_step or analysis.get("recommendation_for_next_step")
            ),
            ai_score=cv.ai_score,
            analysis_data=analysis,
            credits_charged=0.0,
            created_by_id=owner_user_id,
        )
    )


async def _seed_spec_analysis(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    spec: dict,
    cv: CandidateVacancy,
    owner_user_id: uuid.UUID,
    now: datetime,
    with_interviews: bool = True,
) -> int:
    """Lay down the finished analysis behind one seeded candidate (HRP-726).

    Returns the number of Interview rows created (0 or 1).

    The ticket's complaint in one sentence: the candidates table read
    ``candidate_vacancies.ai_*`` while nothing stood behind those
    columns, so a row that promised a verdict opened on a blank card.
    Both halves now come from one fixture — ``build_candidate_analysis``
    reuses the spec's own ``ai_*`` strings for the verdict block, so the
    summary in the list and the run on the card are the same sentences.

    ``full`` mode additionally materialises the interview the run cites:
    a completed, transcribed row with diarized segments and the
    AIAssessment rows the compact matrix reads. ``resume_only`` writes
    the run alone — that is the point of the mode, and the resume-only
    citation chips need a run in it to render at all.

    With ``with_interviews=False`` (the pre-interview configuration) an
    interview-backed candidate is genuinely un-analysed, so the mirror
    columns are cleared rather than left advertising a verdict no run
    stands behind — which is the very inconsistency this ticket fixes.

    ``spec`` must already be localized; this only reshapes and persists.
    """
    if spec.get("analysis_mode") == "full" and not with_interviews:
        cv.ai_score = None
        cv.ai_score_normalized = None
        cv.ai_readiness = "resume_only"
        # ``ai_verdict`` is NOT NULL; ``pending`` is the row default and
        # the one value the model never emits — exactly "no verdict yet".
        cv.ai_verdict = "pending"
        cv.ai_verdict_summary = None
        cv.ai_key_strength = None
        cv.ai_key_risk = None
        cv.ai_risk_mitigation = None
        return 0

    analysis = build_candidate_analysis(spec)
    if spec.get("analysis_mode") != "full":
        _seed_analysis_run(
            db,
            tenant_id,
            cv=cv,
            owner_user_id=owner_user_id,
            mode="resume_only",
            analysis=analysis,
        )
        return 0

    duration_minutes = spec.get("duration_minutes")
    interview = Interview(
        tenant_id=tenant_id,
        candidate_vacancy_id=cv.id,
        interviewer_id=owner_user_id,
        interview_date=now - timedelta(days=spec.get("days_ago", 3)),
        duration_minutes=duration_minutes,
        duration_seconds=duration_minutes * 60 if duration_minutes else None,
        title=spec["title_prefix"]
        + translate(f"{spec['first_name']} {spec['last_name']}"),
        type="text_transcript",
        status="completed",
        transcript=spec["transcript"],
        transcription_status="completed",
        transcription_provider="seeded",
        analysis_status="completed",
        analysis_data=analysis,
        notes=translate(spec.get("interview_note", "Investor demo interview.")),
    )
    db.add(interview)
    await db.flush()
    analysis = await _seed_segments_and_citations(db, tenant_id, interview)
    _seed_ai_assessments(db, tenant_id, interview)
    _seed_analysis_run(
        db,
        tenant_id,
        cv=cv,
        owner_user_id=owner_user_id,
        mode="full",
        analysis=analysis,
        interview=interview,
        next_step=spec.get("next_step"),
    )
    return 1


def _seed_interview_segments(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
) -> list[InterviewSegment]:
    """Lay down the diarized segments of a seeded interview (HRP-275).

    The demo ships a transcript, not a recording, so nothing ever ran a
    provider over it — without these rows the transcript panel falls
    back to one undifferentiated blob and the progress checklist leaves
    "Diarization" unticked on an interview it calls transcribed.
    """
    segments = [
        InterviewSegment(
            tenant_id=tenant_id,
            interview_id=interview.id,
            speaker=row["speaker"],
            start_sec=row["start_sec"],
            end_sec=row["end_sec"],
            text=row["text"],
        )
        for row in parse_transcript_segments(interview.transcript or "")
    ]
    db.add_all(segments)
    return segments


async def _seed_segments_and_citations(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
) -> dict:
    """Lay down the segments, then anchor the analysis on them (HRP-980).

    The fixtures name each citation by its verbatim quote only — segment
    ids do not exist before this point. The same check the real analysis
    runs (HRP-981) gives every quote its segment and that segment's own
    timecodes, so a click on a demo citation lands where the quote is.
    Returns the anchored analysis, which every later writer (AI rows,
    the run, the cache) must use instead of the raw fixture.
    """
    from app.modules.recruitment.prompts_interview import check_analysis_citations

    segments = _seed_interview_segments(db, tenant_id, interview)
    await db.flush()
    analysis = deepcopy(interview.analysis_data or {})
    stats = check_analysis_citations(
        analysis,
        [
            {
                "id": segment.id,
                "start_sec": segment.start_sec,
                "end_sec": segment.end_sec,
                "text": segment.text,
            }
            for segment in segments
        ],
        interview.transcript,
    )
    if stats["dropped"]:
        logger.warning(
            "demo seed: %d of %d citations on interview %s are not in its transcript",
            stats["dropped"],
            stats["total"],
            interview.id,
        )
    interview.analysis_data = analysis
    return analysis


async def _maybe_seed_analysis_cache(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview,
) -> None:
    """Pre-populate ``InterviewAnalysisCache`` for the Elena seed.

    Skipped (no-op) when the cache key can't be computed — typically
    because the seed didn't lay down a ``VacancyProfile`` row for the
    target vacancy. A demo session then still works (re-analyze falls
    through to the killswitch path), it just doesn't get the cached
    fast-path on first click.
    """
    from app.modules.recruitment.analysis_cache_service import (
        compute_cache_key_for_interview,
        store_cached_analysis,
    )

    try:
        cache_key = await compute_cache_key_for_interview(db, tenant_id, interview)
    except Exception:  # noqa: BLE001
        logger.exception(
            "demo seed: cache-key compute failed for interview %s", interview.id
        )
        return
    if cache_key is None:
        return

    # The payload stored on the seeded row — localized, and with its
    # citations anchored on this interview's segments (HRP-980) — so a
    # cache hit replays exactly what the demo opened on.
    elena_analysis = interview.analysis_data or {}
    assessments = _build_seed_assessment_rows(elena_analysis)

    try:
        await store_cached_analysis(
            db,
            tenant_id,
            cache_key,
            elena_analysis,
            assessments,
            candidate_vacancy_id=interview.candidate_vacancy_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "demo seed: failed to pre-populate analysis cache for tenant %s",
            tenant_id,
        )


async def clone_seed_into_demo_tenant(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    owner_user_id: uuid.UUID,
    anchor_division_id: uuid.UUID | None = None,
    with_completed_interviews: bool = True,
    require_demo_tenant: bool = True,
) -> dict[str, int]:
    """Lay down the investor demo fixtures on the given tenant.

    Idempotent: a second call against the same tenant short-circuits
    after the marker check and returns the existing-marker summary so
    callers don't accidentally double-seed.

    Parameters
    ----------
    db:
        Async session owned by the caller. We do not commit; the caller
        owns the transaction boundary.
    tenant_id:
        Target tenant. Must already exist with at least one user.
    owner_user_id:
        Used as ``Vacancy.owner_id`` / ``CandidateVacancy.attached_by``
        / ``Interview.interviewer_id`` on every seeded row.
    anchor_division_id:
        Optional. When omitted we pick the first engineering-shaped
        division on the tenant (with a deterministic ordering fallback),
        or leave the headline vacancy without a division if none exists.
    with_completed_interviews:
        Toggle the two completed-interview rows (Elena + Tomás). Off by
        default would make the demo's "ready AI assessment" first-screen
        impossible — keep it on unless you specifically want the
        pre-interview state.
    require_demo_tenant:
        When True (default) raise ``ValueError`` if the target tenant is
        not flagged ``is_demo=True``. The hosted ``POST /api/demo/start``
        flow (D3) leaves this on — a misrouted call must NOT pollute a
        real customer tenant with fake candidates named "Elena Volkova".
        The self-hosted CLI seeds on top of the long-lived Pulsar
        Technologies tenant and explicitly passes False.

    Returns
    -------
    dict
        ``{"vacancies": int, "candidates": int, "interviews": int,
        "work_containers": int, "skipped": bool}``.
    """
    if require_demo_tenant:
        is_demo = (
            await db.execute(select(Tenant.is_demo).where(Tenant.id == tenant_id))
        ).scalar_one_or_none()
        if is_demo is None:
            raise ValueError(f"Tenant {tenant_id} not found.")
        if not is_demo:
            raise ValueError(
                f"Tenant {tenant_id} is not flagged is_demo=true; "
                "pass require_demo_tenant=False to seed an existing non-demo "
                "tenant (used by the self-hosted CLI)."
            )

    if await _already_seeded(db, tenant_id):
        logger.info(
            "demo seed: tenant %s already carries investor fixtures, skipping",
            tenant_id,
        )
        return {
            "vacancies": 0,
            "candidates": 0,
            "interviews": 0,
            "divisions": 0,
            "positions": 0,
            "competences": 0,
            "employees": 0,
            "assessments": 0,
            "pdps": 0,
            "mass_exams": 0,
            "talent_cards": 0,
            "extra_dictionary_items": 0,
            "notifications": 0,
            "mapped_competences": 0,
            "work_containers": 0,
            "skipped": True,
        }

    # HRP-281 / S1: lay down the company structure first so vacancies
    # have a real Engineering division to anchor on and downstream
    # employee seeders (S3) have positions to point at.
    company_ctx = await _seed_company_structure(db, tenant_id)

    # HRP-281 / S2: tenant-scoped competence ladder + skill levels +
    # grade × competence links (the Competences page is otherwise
    # empty in a fresh demo session).
    await _seed_competences(db, tenant_id, company_ctx)

    if anchor_division_id is None:
        anchor_division_id = company_ctx.anchor_division_id
    if anchor_division_id is None:
        anchor = await _pick_anchor_division(db, tenant_id)
        anchor_division_id = anchor.id if anchor is not None else None

    now = datetime.now(UTC)

    # HRP-281 / S3: 40 employees + their backing users, with division
    # leadership wired up (manager_id / deputy_manager_id).
    await _seed_employees(db, tenant_id, company_ctx, now=now)

    # HRP-281 / S4: assessment cycles + PDPs covering every status.
    assessment_count, pdp_count = await _seed_assessments_and_pdps(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        now=now,
    )

    # HRP-281 / S5: mass exams + questions + assignments + results.
    mass_exam_count = await _seed_exams(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        now=now,
    )

    # HRP-281 / S6: Talent Market cards with matched candidates.
    talent_card_count = await _seed_talent_market(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        now=now,
    )
    vacancy_objs = await _create_vacancies(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        anchor_division_id=anchor_division_id,
    )
    cv_by_email = await _create_candidates(
        db,
        tenant_id,
        owner_user_id=owner_user_id,
        vacancy_objs=vacancy_objs,
        with_interviews=with_completed_interviews,
    )
    # HRP-666: manager rounds before the interviews so the Compact matrix,
    # the Divergence badge and ``candidate_vacancies.manager_score`` are
    # populated on the vacancy the demo opens on.
    await _seed_manager_rounds(
        db,
        tenant_id,
        owner_user_id=owner_user_id,
        cv_by_email=cv_by_email,
        now=now,
    )

    # HRP-680: the one resume-only run. Outside the interview branch on
    # purpose — Priya has no interview in any configuration, and the
    # resume citation chips are the only place the demo shows the AI
    # pointing back at a source document.
    priya_cv = cv_by_email.get(_PRIYA_KEY)
    if priya_cv is not None:
        _seed_analysis_run(
            db,
            tenant_id,
            cv=priya_cv,
            owner_user_id=owner_user_id,
            mode="resume_only",
            analysis=localize(PRIYA_RESUME_ANALYSIS),
        )

    # HRP-726: the two supporting base funnels (Product Designer,
    # Customer Success) go through the same spec-driven helper the
    # extras use. Elena / Tomás / Priya are deliberately absent — they
    # carry hand-authored deep analyses (red flags, process findings,
    # eight competences) that the generic builder is not meant to
    # replace, and this ticket does not touch the headline funnel.
    interview_count = 0
    for base_spec in localize(candidates()):
        base_cv = cv_by_email.get(base_spec["email"])
        if base_cv is None or not base_spec.get("analysis_mode"):
            continue
        interview_count += await _seed_spec_analysis(
            db,
            tenant_id,
            spec=base_spec,
            cv=base_cv,
            owner_user_id=owner_user_id,
            now=now,
            with_interviews=with_completed_interviews,
        )

    elena_interview = None
    if with_completed_interviews:
        transcript = load_transcript()
        elena_cv = cv_by_email.get(_ELENA_KEY)
        if elena_cv is not None:
            elena_interview = _build_elena_interview(
                tenant_id=tenant_id,
                cv=elena_cv,
                owner_user_id=owner_user_id,
                now=now,
                transcript=transcript,
            )
            db.add(elena_interview)
            interview_count += 1
        tomas_cv = cv_by_email.get(_TOMAS_KEY)
        tomas_interview = None
        if tomas_cv is not None:
            tomas_interview = _build_tomas_interview(
                tenant_id=tenant_id,
                cv=tomas_cv,
                owner_user_id=owner_user_id,
                now=now,
                transcript=next(
                    spec["transcript"]
                    for spec in localize(candidates())
                    if spec["email"] == _TOMAS_KEY
                ),
            )
            db.add(tomas_interview)
            interview_count += 1
        await db.flush()

        if elena_interview is not None:
            await _attach_seed_recording(
                db, tenant_id, elena_interview, owner_user_id=owner_user_id
            )

        # HRP-250: both seeded interviews already carry
        # ``analysis_status='completed'``; give them the AIAssessment
        # rows the compact matrix reads so the demo opens on a finished
        # AI evaluation with citations instead of an empty matrix.
        for seeded_interview in (elena_interview, tomas_interview):
            if seeded_interview is not None:
                await _seed_segments_and_citations(db, tenant_id, seeded_interview)
                _seed_ai_assessments(db, tenant_id, seeded_interview)

        # HRP-666: the AI Insights block on the candidate card reads
        # ``AIAnalysisRun`` rows, not the interview. Without one the demo
        # showed an "Analyze this candidate" empty state on the very
        # candidate whose finished analysis the tour is about to discuss.
        for seeded_cv, seeded_interview, next_step in (
            (elena_cv, elena_interview, "final_decision"),
            (tomas_cv, tomas_interview, "second_interview"),
        ):
            if seeded_cv is not None and seeded_interview is not None:
                _seed_analysis_run(
                    db,
                    tenant_id,
                    cv=seeded_cv,
                    owner_user_id=owner_user_id,
                    mode="full",
                    analysis=seeded_interview.analysis_data or {},
                    interview=seeded_interview,
                    next_step=next_step,
                )

        # HRP-276 / L3: pre-populate the analysis cache for Elena so a
        # re-analyze from the demo SPA hits the cache instead of either
        # the LLM (cost) or the killswitch overwrite path (slower UX).
        # Skipped silently if the vacancy profile that drives the cache
        # key isn't present — the seed doesn't ship a VacancyProfile row.
        if elena_interview is not None:
            await _maybe_seed_analysis_cache(db, tenant_id, elena_interview)

    # HRP-281 / S7: extra vacancies + candidates + interview rows in
    # the non-completed states so the recruitment funnel is no longer
    # a two-row demo of the AI analysis screen alone. The
    # ``with_completed_interviews=False`` opt-out is respected — when
    # off, the extras still seed vacancies + candidates but skip every
    # Interview row.
    extra_vac_count, extra_cand_count, extra_iv_count = await _seed_recruitment_extras(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        legacy_vacancies=vacancy_objs,
        now=now,
        with_interviews=with_completed_interviews,
    )

    # HRP-1353: after every candidacy and interview exists — the stage
    # moves and the Added dates, then the question sets stamped with them.
    await _seed_stage_history(db, tenant_id, owner_user_id=owner_user_id, now=now)
    await _seed_question_sets(db, tenant_id, owner_user_id=owner_user_id)

    # HRP-979: after every candidate and interview exists — each seeded
    # candidate has signed the consent AI processing requires.
    await _seed_consents(db, tenant_id, now=now)

    # HRP-281 / S8: small page-finishers — custom DictionaryItem rows
    # in the language / certification / office_location types, plus
    # in-app Notification rows so the notification bell isn't empty.
    dict_count, notification_count = await _seed_misc(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        now=now,
    )

    # HRP-746 / W6: the competence → primitive mapping and the work
    # containers Coverage is about. Last, because the mapping needs the
    # competences of S2 and the containers say nothing without the
    # people of S3 behind them.
    mapped_count, work_container_count = await _seed_work(
        db,
        tenant_id,
        company_ctx,
        owner_user_id=owner_user_id,
        now=now,
    )

    return {
        "vacancies": len(vacancy_objs) + extra_vac_count,
        "candidates": len(candidates()) + extra_cand_count,
        "interviews": interview_count + extra_iv_count,
        "divisions": len(company_ctx.divisions),
        "positions": len(company_ctx.positions),
        "competences": len(company_ctx.competences),
        "employees": len(company_ctx.employees),
        "assessments": assessment_count,
        "pdps": pdp_count,
        "mass_exams": mass_exam_count,
        "talent_cards": talent_card_count,
        "extra_dictionary_items": dict_count,
        "notifications": notification_count,
        "mapped_competences": mapped_count,
        "work_containers": work_container_count,
        "skipped": False,
    }
