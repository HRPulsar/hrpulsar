"""Shared internal helpers for the recruitment services.

Canonical home of the cross-service primitives that used to live in
``service.py``: tenant-scoped entity fetchers, the best-effort event
publisher, role constants and the slug->uuid5 competence-id mapper.
Import from here inside the recruitment package instead of reaching
into a sibling service module.
"""

import logging
import uuid
from functools import lru_cache

from fastapi import status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import AppError
from app.core.i18n import catalog_locales, current_locale, translate
from app.modules.recruitment.models import (
    Candidate,
    CandidateVacancy,
    Interview,
    Vacancy,
    VacancyStage,
)

logger = logging.getLogger(__name__)

# Stable namespace for slug → uuid5 conversion. Fixed value so the same slug
# (e.g. "senior-python-skills") always maps to the same UUID across regenerations
# and across the canvas API. Do NOT change once data is in production.
COMPETENCE_NS = uuid.UUID("a4f1c2e3-0000-5000-8000-000000000001")


def normalize_competence_id(value: str | uuid.UUID | None) -> uuid.UUID | None:
    """Convert a competence id slug or UUID string to a stable UUID.

    AI-generated profiles emit kebab-case slugs as competence ids. We map
    each slug deterministically via uuid5 so the same competence stays
    addressable across regenerations and across question/score writes.
    """
    if value is None or value == "":
        return None
    if isinstance(value, uuid.UUID):
        return value
    s = str(value).strip()
    if not s:
        return None
    try:
        return uuid.UUID(s)
    except (ValueError, TypeError):
        return uuid.uuid5(COMPETENCE_NS, s)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _publish_event(
    event: str, payload: dict, *, db: AsyncSession | None = None
) -> None:
    """Best-effort event publish. Swallow errors so notifications never
    block business mutations — the same invariant the audit hook enforces.

    ``db``: deliver in that session rather than over the in-process bus,
    which has no subscribers inside a Celery worker. Code that may run in
    a worker passes it (``notifications.publish_in_session``).
    """
    try:
        if db is not None:
            from app.modules.recruitment.notifications import publish_in_session

            await publish_in_session(db, event, payload)
            return
        from app.core.events import publish

        await publish(event, payload)
    except Exception:  # noqa: BLE001
        if db is not None:
            await db.rollback()
        import logging

        logging.getLogger(__name__).exception(
            "recruitment event publish failed: %s", event
        )


async def _get_vacancy(
    db: AsyncSession, tenant_id: uuid.UUID, vacancy_id: uuid.UUID
) -> Vacancy:
    """Fetch vacancy with tenant check, raise 404 if not found."""
    result = await db.execute(
        select(Vacancy)
        .options(
            selectinload(Vacancy.candidates),
            selectinload(Vacancy.specializations),
            selectinload(Vacancy.grades),
        )
        .where(Vacancy.id == vacancy_id, Vacancy.tenant_id == tenant_id)
    )
    vacancy = result.scalar_one_or_none()
    if not vacancy:
        raise AppError("vacancy_not_found", status.HTTP_404_NOT_FOUND)
    return vacancy


# HRP-836: what a vacancy's status freezes, surface by surface. A paused
# vacancy stops the interview work on its candidates; a closed or cancelled
# one is read-only as a whole, AI Insights included. The frontend mirror is
# ``VACANCY_READ_ONLY_SURFACES`` in ``frontend/src/lib/vacancy-status.ts``.
_FROZEN_WHEN_ENDED = frozenset(
    {"vacancy", "ai_insights", "questions", "interviews", "manager_assessments"}
)
VACANCY_LOCKED_SURFACES: dict[str, frozenset[str]] = {
    "paused": frozenset({"questions", "interviews", "manager_assessments"}),
    "closed": _FROZEN_WHEN_ENDED,
    "cancelled": _FROZEN_WHEN_ENDED,
}


def vacancy_locks(vacancy_status: str | None, surface: str) -> bool:
    return surface in VACANCY_LOCKED_SURFACES.get(vacancy_status or "", frozenset())


async def ensure_vacancy_unlocked(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    surface: str,
    *,
    vacancy_id: uuid.UUID | None = None,
    cv_id: uuid.UUID | None = None,
    interview_id: uuid.UUID | None = None,
    round_id: uuid.UUID | None = None,
) -> None:
    """409 when the vacancy behind a mutation freezes ``surface`` (HRP-836).

    Pass exactly one of the ids. Only the vacancy status is checked - the
    role checks stay where they are. An id that resolves to nothing passes
    through, so the service answers its own 404.
    """
    query = select(Vacancy.status).where(Vacancy.tenant_id == tenant_id)
    if vacancy_id is not None:
        query = query.where(Vacancy.id == vacancy_id)
    else:
        query = query.join(CandidateVacancy, CandidateVacancy.vacancy_id == Vacancy.id)
        if cv_id is not None:
            query = query.where(CandidateVacancy.id == cv_id)
        elif interview_id is not None:
            query = query.join(
                Interview, Interview.candidate_vacancy_id == CandidateVacancy.id
            ).where(Interview.id == interview_id)
        else:
            from app.modules.recruitment.manager_assessment_models import (
                AssessmentRound,
            )

            query = query.join(
                AssessmentRound,
                AssessmentRound.candidate_vacancy_id == CandidateVacancy.id,
            ).where(AssessmentRound.id == round_id)
    if vacancy_locks(await db.scalar(query), surface):
        raise AppError("vacancy_status_read_only", status.HTTP_409_CONFLICT)


async def _get_candidate(
    db: AsyncSession, tenant_id: uuid.UUID, candidate_id: uuid.UUID
) -> Candidate:
    """Fetch candidate with tenant check, raise 404 if not found."""
    result = await db.execute(
        select(Candidate)
        .options(selectinload(Candidate.person), selectinload(Candidate.files))
        .where(Candidate.id == candidate_id, Candidate.tenant_id == tenant_id)
    )
    candidate = result.scalar_one_or_none()
    if not candidate:
        raise AppError("candidate_not_found", status.HTTP_404_NOT_FOUND)
    return candidate


async def _get_applicable_stages(
    db: AsyncSession, tenant_id: uuid.UUID, vacancy_id: uuid.UUID | None = None
) -> list[VacancyStage]:
    """Return the funnel for a vacancy or tenant per FR-08.

    HRP-181 REDO: the override is **all-or-nothing** — a vacancy with any
    override rows replaces the tenant defaults wholesale (no merging).
    Without this guard ``_first_non_terminal_stage_id`` could land a new
    candidate on a tenant-default stage that the vacancy funnel doesn't
    even display.
    """
    base = select(VacancyStage).where(
        or_(
            VacancyStage.tenant_id.is_(None),
            VacancyStage.tenant_id == tenant_id,
        )
    )

    if vacancy_id:
        override_q = base.where(VacancyStage.vacancy_id == vacancy_id)
        overrides = list(
            (await db.execute(override_q.order_by(VacancyStage.sort_order)))
            .scalars()
            .all()
        )
        if overrides:
            return overrides

    defaults_q = base.where(VacancyStage.vacancy_id.is_(None))
    result = await db.execute(defaults_q.order_by(VacancyStage.sort_order))
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Role helpers (R3a) — see RECRUITING_MODULE.md §13
# ---------------------------------------------------------------------------


_HM_ROLES = {"hiring_manager"}

_FULL_ROLES = {"admin", "recruiter", "hr"}


def candidate_display_name(
    candidate: Candidate | None, *, fallback: str = "Unknown"
) -> str:
    """Display name for a candidate row (HRP-361).

    Prefers the denormalised ``Candidate.full_name`` — resume-sourced
    candidates have no Person row (``person_id`` optional since HRP-181
    REDO) — and falls back to the linked person's first/last name. Both
    ``candidate`` and ``candidate.person`` are ``lazy="selectin"``
    relationships, so callers holding a loaded row pay no extra query.
    """
    if candidate is None:
        return fallback
    name = (candidate.full_name or "").strip()
    if not name and candidate.person is not None:
        person = candidate.person
        name = (
            f"{(person.first_name or '').strip()} "
            f"{(person.last_name or '').strip()}"
        ).strip()
    return name or fallback


def resolve_user_role(user, *, full: bool) -> str | None:
    """The audience ``user`` reads the AI payload as (R3a).

    Read paths in the recruitment services accept a single role string
    and filter the AI payload by it. ``full`` is the caller's
    ``RecruitmentScope.full_payload`` - the whole hiring surface (admin level,
    recruiter) or ``manage`` on recruitment (HRP-830) - and reads the
    full payload; that used to be the admin/recruiter/hr role list. The
    ``hiring_manager`` role gets its slice, anyone else ``None``, which
    strips the AI payload (defence in depth on top of the section gate).
    """

    if full:
        return "recruiter"  # any member of _FULL_ROLES
    codes = {r.code for r in (getattr(user, "roles", None) or [])}
    if "hiring_manager" in codes:
        return "hiring_manager"
    return None


# HRP-181 REDO: canonical default funnel (FR-08). Order, names, codes,
# colors and terminal classification are spec-mandated — keep aligned
# with the seed in ``hrp181redo02_seed_default_stages``. Tuples are
# ``(code, en_name, sort_order, stage_type, color)``.
#
# HRP-781: ``en_name`` is the English baseline only — it is what
# ``recruitment.stage.<code>`` holds in the en catalog (pinned by
# ``test_hrp781_stage_name_locale.py``) and what the migration matches on
# to recognise an untouched row. Seeded rows take the name from the
# catalog in the tenant's locale; HRP-1357: whoever shows a name to a
# person passes it through ``stage_display_name``, which reads an untouched
# one in the reader's language.
DEFAULT_RECRUITMENT_STAGES: tuple[tuple[str, str, int, str, str], ...] = (
    ("new", "New", 10, "active", "slate"),
    ("screening", "Screening", 20, "active", "blue"),
    ("tech_interview", "Tech interview", 30, "active", "indigo"),
    ("manager_interview", "Interview with manager", 40, "active", "violet"),
    ("final_interview", "Final interview", 50, "active", "purple"),
    ("offer", "Offer", 60, "active", "amber"),
    # HRP-790: the two post-offer steps. Existing tenants get them from
    # ``hrp790stages01``. ``hired`` stays terminal-positive.
    ("offer_accepted", "Offer accepted", 65, "active", "teal"),
    ("hired", "Hired", 70, "terminal_positive", "emerald"),
    ("probation_completed", "Probation completed", 75, "terminal_positive", "green"),
    ("rejected", "Rejected", 80, "terminal_negative", "rose"),
    ("withdrew", "Withdrew", 90, "terminal_neutral", "gray"),
)


@lru_cache(maxsize=1)
def _catalog_stage_names() -> dict[str, frozenset[str]]:
    """Default stage code -> its name in every shipped catalog (HRP-1357).

    A stored default name can come from any of them - whatever the
    tenant's locale was at seed time. ``catalog_locales`` lists the
    catalogs this build can load, ee ones included where ee is installed,
    so a language added later is recognised without touching this code.
    """
    return {
        code: frozenset(
            translate(f"recruitment.stage.{code}", locale)
            for locale in catalog_locales()
        )
        for code, *_ in DEFAULT_RECRUITMENT_STAGES
    }


def stage_display_name(code: str | None, name: str, locale: str | None = None) -> str:
    """A funnel stage's name in the reader's language (HRP-1357).

    The seed writes default names once, in the tenant's locale (HRP-781),
    but one workspace has readers in several languages. A stage nobody
    renamed - a default code still named as some catalog names it - reads
    in ``locale``; any other name is the company's own and reads as stored.
    ``locale`` defaults to the serving request's interface locale; callers
    outside a request (emails, XLSX reports) pass the reader's.
    """
    if code is None or name not in _catalog_stage_names().get(code, ()):
        return name
    return translate(f"recruitment.stage.{code}", locale or current_locale())


def _stage_to_read_dict(stage: VacancyStage | None) -> dict | None:
    if stage is None:
        return None
    return {
        "id": stage.id,
        "tenant_id": stage.tenant_id,
        "vacancy_id": stage.vacancy_id,
        "name": stage_display_name(stage.code, stage.name),
        "code": stage.code,
        "sort_order": stage.sort_order,
        "is_terminal": stage.is_terminal,
        "stage_type": stage.stage_type,
        "color": stage.color,
    }
