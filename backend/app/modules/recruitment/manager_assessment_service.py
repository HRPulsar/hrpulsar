"""HRP-186: service layer for the manager-assessment subsystem.

The flow is:

* tenant owns one or more :class:`AssessmentScale` rows (one default).
* a vacancy holds an ``assessment_scale_id`` FK; on the first assessment
  write the scale is snapshotted into ``assessment_scale_snapshot``.
* each candidate-vacancy can have many :class:`AssessmentRound` rows;
  every round has one or more :class:`RecruitmentAssessment` sheets,
  one per evaluator (user or invited).
* the round aggregates competence scores; the candidate-vacancy carries
  the denormalized ``manager_score`` from the latest complete round
  (or last with any scores) — recomputed by :func:`recompute_manager_score`.

Token security for invited evaluators lives in
:mod:`app.modules.recruitment.manager_assessment_public`.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, case, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError
from app.core.redis import redis_client
from app.modules.recruitment import audit_service
from app.modules.recruitment.common import (
    candidate_display_name,
    ensure_vacancy_unlocked,
    normalize_competence_id,
)
from app.modules.recruitment.manager_assessment_models import (
    AssessmentCompetenceScore,
    AssessmentIndicatorScore,
    AssessmentRound,
    AssessmentRoundEvaluator,
    AssessmentScale,
    AssessmentScaleLevel,
    RecruitmentAssessment,
)
from app.modules.recruitment.manager_assessment_schemas import (
    CompetenceScoreIn,
    IndicatorScoreIn,
    ManagerAssessmentInviteCreate,
    RoundCreate,
    ScaleCreate,
    ScaleUpdate,
)
from app.modules.recruitment.models import (
    AssessmentInvite,
    Candidate,
    CandidateVacancy,
    Vacancy,
    VacancyProfile,
)
from app.modules.recruitment.scope import fenced_users, refuse_fenced_assignees
from app.modules.recruitment.score_normalization import scale_percent, weighted_levels

log = logging.getLogger(__name__)


#: HRP-383: invite states that drop their sheet out of every aggregate.
#:
#: Deliberately the same pair that frees the pre_interview slot in
#: :func:`_assert_pre_interview_slot_free` — the two rules have to agree.
#: Once a revoked evaluator's scores stop holding the slot, an internal
#: user can claim it, and if those scores still counted the round would
#: silently aggregate two evaluators. ``expired`` and ``submitted`` are
#: absent on purpose: neither withdraws the evaluation, and a submitted
#: external assessment must keep counting.
_UNCOUNTED_INVITE_STATUSES = ("revoked", "declined")

#: HRP-374: which evaluation sheets feed an aggregate.
#:
#: An internal evaluator's own sheet counts while still a draft — it is the
#: recruiter's live work and the round header has to move as they score.
#: An invited (external) evaluator's sheet only counts once they submitted:
#: a half-filled external draft must not drag the candidate's average.
#:
#: HRP-383: and only while the invitation behind it still stands. The
#: NOT EXISTS is correlated rather than a join so this stays a drop-in
#: predicate for callers that never mention ``AssessmentInvite``; a sheet
#: with no invite (every internal one) matches nothing and is unaffected.
_COUNTABLE_SHEET = and_(
    or_(
        RecruitmentAssessment.evaluator_type == "user",
        RecruitmentAssessment.status == "submitted",
    ),
    ~exists(
        select(AssessmentInvite.id).where(
            AssessmentInvite.id == RecruitmentAssessment.evaluator_invite_id,
            AssessmentInvite.status.in_(_UNCOUNTED_INVITE_STATUSES),
        )
    ),
)


# ---------------------------------------------------------------------------
# Token helpers
# ---------------------------------------------------------------------------


def hash_token(token: str) -> str:
    """SHA-256 digest of a token, hex-encoded.

    A static SHA-256 is fine here because tokens are 32-byte random
    ``secrets.token_urlsafe`` strings — there is no low-entropy secret to
    harden against brute force. It does not protect a DB dump: the invite
    row keeps the plain token too.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_token() -> tuple[str, str]:
    """Return ``(plaintext, hash)`` for a brand-new invite token."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


# ---------------------------------------------------------------------------
# Default seed (used in tests + bootstrap)
# ---------------------------------------------------------------------------


DEFAULT_SCALE_NAME = "Standard 1-4"
DEFAULT_SCALE_DESCRIPTION = "Default scale shipped with HRPulsar."
DEFAULT_SCALE_LEVELS = [
    {
        "value": 1,
        "label": "Not suitable",
        "description": "Cannot perform required tasks",
        "weight": 0,
        "color": "rose",
        "sort_order": 0,
    },
    {
        "value": 2,
        "label": "Below expectations",
        "description": "Significant gaps",
        "weight": 33,
        "color": "amber",
        "sort_order": 1,
    },
    {
        "value": 3,
        "label": "Meets expectations",
        "description": "Acceptable level",
        "weight": 66,
        "color": "blue",
        "sort_order": 2,
    },
    {
        "value": 4,
        "label": "Exceeds expectations",
        "description": "Top performer",
        "weight": 100,
        "color": "emerald",
        "sort_order": 3,
    },
]


async def ensure_default_scale(
    db: AsyncSession, tenant_id: uuid.UUID
) -> AssessmentScale:
    """Return the tenant default scale, creating the seed if none exists."""

    result = await db.execute(
        select(AssessmentScale).where(
            AssessmentScale.tenant_id == tenant_id,
            AssessmentScale.archived_at.is_(None),
        )
    )
    scales = result.scalars().all()
    for scale in scales:
        if scale.is_default:
            return scale
    if scales:
        scales[0].is_default = True
        await db.commit()
        await db.refresh(scales[0])
        log.info(
            "existing scale made the default: tenant=%s scale=%s",
            tenant_id,
            scales[0].id,
        )
        return scales[0]

    scale = AssessmentScale(
        tenant_id=tenant_id,
        name=DEFAULT_SCALE_NAME,
        description=DEFAULT_SCALE_DESCRIPTION,
        is_default=True,
        divergence_threshold=2,
        version=1,
    )
    db.add(scale)
    await db.flush()
    for level in DEFAULT_SCALE_LEVELS:
        db.add(
            AssessmentScaleLevel(
                scale_id=scale.id,
                value=level["value"],
                label=level["label"],
                description=level["description"],
                weight=level["weight"],
                color=level["color"],
                sort_order=level["sort_order"],
            )
        )
    await db.commit()
    await db.refresh(scale)
    log.info("default scale created: tenant=%s scale=%s", tenant_id, scale.id)
    return scale


# ---------------------------------------------------------------------------
# Scales — CRUD
# ---------------------------------------------------------------------------


async def list_scales(db: AsyncSession, tenant_id: uuid.UUID) -> list[dict[str, Any]]:
    result = await db.execute(
        select(AssessmentScale)
        .where(AssessmentScale.tenant_id == tenant_id)
        .order_by(
            AssessmentScale.archived_at.is_(None).desc(),
            AssessmentScale.is_default.desc(),
            AssessmentScale.name,
        )
    )
    scales = result.scalars().all()
    if not scales:
        await ensure_default_scale(db, tenant_id)
        result = await db.execute(
            select(AssessmentScale).where(AssessmentScale.tenant_id == tenant_id)
        )
        scales = result.scalars().all()
    return [await _scale_to_dict(db, s) for s in scales]


async def get_scale(
    db: AsyncSession, tenant_id: uuid.UUID, scale_id: uuid.UUID
) -> dict[str, Any]:
    scale = await _load_scale(db, tenant_id, scale_id)
    return await _scale_to_dict(db, scale)


async def create_scale(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    payload: ScaleCreate,
) -> dict[str, Any]:
    if payload.is_default:
        await _clear_default(db, tenant_id)

    scale = AssessmentScale(
        tenant_id=tenant_id,
        name=payload.name,
        description=payload.description,
        is_default=payload.is_default,
        divergence_threshold=payload.divergence_threshold,
        version=1,
    )
    db.add(scale)
    await db.flush()
    for lvl in payload.levels:
        db.add(
            AssessmentScaleLevel(
                scale_id=scale.id,
                value=lvl.value,
                label=lvl.label,
                description=lvl.description,
                weight=lvl.weight,
                color=lvl.color,
                sort_order=lvl.sort_order,
            )
        )
    await db.commit()
    await db.refresh(scale)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_scale.create",
        entity_type="assessment_scale",
        entity_id=scale.id,
        payload_diff={"name": scale.name, "levels": len(payload.levels)},
    )
    return await _scale_to_dict(db, scale)


async def update_scale(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    scale_id: uuid.UUID,
    payload: ScaleUpdate,
) -> dict[str, Any]:
    scale = await _load_scale(db, tenant_id, scale_id)
    if scale.archived_at is not None:
        raise AppError("archived_scales_read_only", status.HTTP_409_CONFLICT)

    if payload.is_default is True:
        await _clear_default(db, tenant_id, except_id=scale.id)
        scale.is_default = True
    elif payload.is_default is False:
        scale.is_default = False

    if payload.name is not None:
        scale.name = payload.name
    if payload.description is not None:
        scale.description = payload.description
    if payload.divergence_threshold is not None:
        scale.divergence_threshold = payload.divergence_threshold

    if payload.levels is not None:
        if await _scale_in_use(db, tenant_id, scale.id):
            raise AppError("scale_levels_locked", status.HTTP_409_CONFLICT)
        await db.execute(
            delete(AssessmentScaleLevel).where(
                AssessmentScaleLevel.scale_id == scale.id
            )
        )
        for lvl in payload.levels:
            db.add(
                AssessmentScaleLevel(
                    scale_id=scale.id,
                    value=lvl.value,
                    label=lvl.label,
                    description=lvl.description,
                    weight=lvl.weight,
                    color=lvl.color,
                    sort_order=lvl.sort_order,
                )
            )

    scale.version += 1
    await db.commit()
    await db.refresh(scale)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_scale.update",
        entity_type="assessment_scale",
        entity_id=scale.id,
        payload_diff={"version": scale.version},
    )
    return await _scale_to_dict(db, scale)


async def archive_scale(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    scale_id: uuid.UUID,
) -> dict[str, Any]:
    scale = await _load_scale(db, tenant_id, scale_id)
    if scale.archived_at is not None:
        return await _scale_to_dict(db, scale)
    scale.archived_at = datetime.now(UTC)
    if scale.is_default:
        scale.is_default = False
        # Promote the next non-archived scale as default if any exists.
        other = await db.execute(
            select(AssessmentScale)
            .where(
                AssessmentScale.tenant_id == tenant_id,
                AssessmentScale.id != scale.id,
                AssessmentScale.archived_at.is_(None),
            )
            .order_by(AssessmentScale.name)
        )
        promote = other.scalars().first()
        if promote is not None:
            promote.is_default = True
    await db.commit()
    await db.refresh(scale)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_scale.archive",
        entity_type="assessment_scale",
        entity_id=scale.id,
    )
    return await _scale_to_dict(db, scale)


async def delete_scale(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    scale_id: uuid.UUID,
) -> None:
    scale = await _load_scale(db, tenant_id, scale_id)
    if await _scale_in_use(db, tenant_id, scale.id):
        raise AppError("scale_in_use_archive_only", status.HTTP_409_CONFLICT)
    await db.execute(
        delete(AssessmentScaleLevel).where(AssessmentScaleLevel.scale_id == scale.id)
    )
    await db.delete(scale)
    await db.commit()
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_scale.delete",
        entity_type="assessment_scale",
        entity_id=scale.id,
    )


# ---------------------------------------------------------------------------
# Vacancy ↔ scale binding
# ---------------------------------------------------------------------------


async def set_vacancy_scale(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    vacancy_id: uuid.UUID,
    scale_id: uuid.UUID,
) -> dict[str, Any]:
    vacancy = await _load_vacancy(db, tenant_id, vacancy_id)
    if vacancy.assessment_scale_snapshot is not None:
        raise AppError("vacancy_scale_frozen", status.HTTP_409_CONFLICT)
    scale = await _load_scale(db, tenant_id, scale_id)
    vacancy.assessment_scale_id = scale.id
    await db.commit()
    await db.refresh(vacancy)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="vacancy.scale_set",
        entity_type="vacancy",
        entity_id=vacancy.id,
        payload_diff={"scale_id": str(scale.id)},
    )
    return {
        "vacancy_id": vacancy.id,
        "assessment_scale_id": vacancy.assessment_scale_id,
        "assessment_scale_snapshot": vacancy.assessment_scale_snapshot,
    }


async def _snapshot_vacancy_scale(
    db: AsyncSession, vacancy: Vacancy
) -> dict[str, Any] | None:
    """Freeze the vacancy's scale into a JSONB snapshot if not already.

    Returns the snapshot dict, or None if no scale is bound.
    """

    if vacancy.assessment_scale_snapshot is not None:
        return vacancy.assessment_scale_snapshot
    scale_id = vacancy.assessment_scale_id
    scale: AssessmentScale | None
    if scale_id is None:
        scale = await ensure_default_scale(db, vacancy.tenant_id)
        vacancy.assessment_scale_id = scale.id
    else:
        scale = await db.get(AssessmentScale, scale_id)
    if scale is None:
        return None
    snapshot = await _scale_to_dict(db, scale)
    # snapshot stores only the fields needed to render the form
    snap_payload = {
        "scale_id": str(snapshot["id"]),
        "name": snapshot["name"],
        "divergence_threshold": snapshot["divergence_threshold"],
        "levels": [
            {
                "value": lvl["value"],
                "label": lvl["label"],
                "description": lvl["description"],
                "weight": lvl["weight"],
                "color": lvl["color"],
                "sort_order": lvl["sort_order"],
            }
            for lvl in snapshot["levels"]
        ],
    }
    vacancy.assessment_scale_snapshot = snap_payload
    await db.commit()
    await db.refresh(vacancy)
    return vacancy.assessment_scale_snapshot


# ---------------------------------------------------------------------------
# Rounds
# ---------------------------------------------------------------------------


#: HRP-372: hiring order of the round types, used to sort the tab strip.
#: ``created_at`` only accidentally matches it — a Pre-interview added
#: after Interview 2, or a Final created before the last interview, made
#: the tabs read as random. The rank is the same one the client applies.
_ROUND_TYPE_RANK = case(
    (AssessmentRound.type == "pre_interview", 0),
    (AssessmentRound.type == "interview", 1),
    (AssessmentRound.type == "final", 2),
    else_=3,
)


#: Python-side twin of :data:`_ROUND_TYPE_RANK`.
_ROUND_TYPE_ORDER = {"pre_interview": 0, "interview": 1, "final": 2}


def round_order_key(rd: AssessmentRound) -> tuple[int, int]:
    """Sort key for the hiring order: Pre-interview < Interview N < Final."""
    return (_ROUND_TYPE_ORDER.get(rd.type, 3), rd.round_number or 0)


def select_manager_score_round(
    rounds: Sequence[AssessmentRound], scored_round_ids: set[uuid.UUID]
) -> AssessmentRound | None:
    """Pick the round the vacancy's Manager score is computed from.

    HRP-727 — one rule for every surface that names or uses that score
    (the recompute, the vacancy candidates table, the candidate page):

    (a) an archived round never counts;
    (b) "last" means last in hiring order — Pre-interview, Interview 1..N,
        Final — not last by date. A Final closed before the interview that
        follows it still wins, and an Interview N closed after the Final
        does not;
    (c) once any round is complete only complete rounds are eligible, and
        the last of them carrying a score wins; with no complete round the
        last scored round does.

    ``scored_round_ids`` must be built with the same "counted sheet"
    predicate :func:`_round_average` uses, so a round it names always
    yields an average.
    """
    live = sorted((r for r in rounds if r.archived_at is None), key=round_order_key)
    scored = [r for r in live if r.id in scored_round_ids]
    if any(r.status == "complete" for r in live):
        complete = [r for r in scored if r.status == "complete"]
        return complete[-1] if complete else None
    return scored[-1] if scored else None


async def scored_round_ids(
    db: AsyncSession, round_ids: Sequence[uuid.UUID]
) -> set[uuid.UUID]:
    """Which of ``round_ids`` carry at least one counted competence score."""
    if not round_ids:
        return set()
    result = await db.execute(
        select(RecruitmentAssessment.round_id)
        .join(
            AssessmentCompetenceScore,
            AssessmentCompetenceScore.assessment_id == RecruitmentAssessment.id,
        )
        .where(
            RecruitmentAssessment.round_id.in_(round_ids),
            AssessmentCompetenceScore.score_value.is_not(None),
            _COUNTABLE_SHEET,
        )
        .distinct()
    )
    return set(result.scalars().all())


async def resolve_score_rounds(
    db: AsyncSession, tenant_id: uuid.UUID, cv_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, AssessmentRound]:
    """Bulk :func:`select_manager_score_round`, keyed by candidate-vacancy.

    Read-side twin of :func:`recompute_manager_score`: the source round is
    derived on read (two queries for a whole page) rather than stored, so
    the tooltip can never name a round the score no longer comes from.
    Candidate-vacancies with no eligible round are absent from the map.
    """
    if not cv_ids:
        return {}
    rounds = (
        (
            await db.execute(
                select(AssessmentRound).where(
                    AssessmentRound.candidate_vacancy_id.in_(cv_ids),
                    AssessmentRound.tenant_id == tenant_id,
                    AssessmentRound.archived_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if not rounds:
        return {}
    scored = await scored_round_ids(db, [r.id for r in rounds])
    by_cv: dict[uuid.UUID, list[AssessmentRound]] = {}
    for rd in rounds:
        by_cv.setdefault(rd.candidate_vacancy_id, []).append(rd)
    out: dict[uuid.UUID, AssessmentRound] = {}
    for cv_id, cv_rounds in by_cv.items():
        chosen = select_manager_score_round(cv_rounds, scored)
        if chosen is not None:
            out[cv_id] = chosen
    return out


def round_ref(rd: AssessmentRound | None) -> dict[str, Any] | None:
    """Round descriptor for read payloads — the client owns the label."""
    if rd is None:
        return None
    return {"id": rd.id, "type": rd.type, "round_number": rd.round_number}


async def list_rounds(
    db: AsyncSession, tenant_id: uuid.UUID, cv_id: uuid.UUID
) -> list[dict[str, Any]]:
    await _load_cv(db, tenant_id, cv_id)
    result = await db.execute(
        select(AssessmentRound)
        .where(
            AssessmentRound.candidate_vacancy_id == cv_id,
            AssessmentRound.tenant_id == tenant_id,
        )
        .order_by(
            _ROUND_TYPE_RANK,
            # Only ``interview`` carries a number; the NULLs of the other
            # two types never collide because each is unique per CV.
            AssessmentRound.round_number.nulls_first(),
            AssessmentRound.created_at,
            AssessmentRound.id,
        )
    )
    rounds = result.scalars().all()
    return [await _round_to_dict(db, r) for r in rounds]


async def create_round(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    cv_id: uuid.UUID,
    payload: RoundCreate,
) -> dict[str, Any]:
    # HRP-1322: the candidacy's row lock, as the candidacy PATCH takes it
    # before it checks for a round - a score typed into the short dialog
    # and the first round cannot both land.
    cv = await _load_cv(db, tenant_id, cv_id, for_update=True)

    rounds = await db.execute(
        select(AssessmentRound).where(
            AssessmentRound.candidate_vacancy_id == cv.id,
            AssessmentRound.tenant_id == tenant_id,
        )
    )
    existing = rounds.scalars().all()

    if payload.type == "pre_interview":
        if any(r.type == "pre_interview" for r in existing):
            raise AppError("pre_interview_round_exists", status.HTTP_409_CONFLICT)
        round_number = None
    elif payload.type == "final":
        if any(r.type == "final" for r in existing):
            raise AppError("final_round_exists", status.HTTP_409_CONFLICT)
        round_number = None
    else:
        existing_iv = [r for r in existing if r.type == "interview"]
        max_num = max((r.round_number or 0) for r in existing_iv) if existing_iv else 0
        round_number = payload.round_number or max_num + 1

    rd = AssessmentRound(
        tenant_id=tenant_id,
        candidate_vacancy_id=cv.id,
        type=payload.type,
        round_number=round_number,
        status="in_progress",
        created_by=user_id,
    )
    db.add(rd)
    await db.commit()
    await db.refresh(rd)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_round.create",
        entity_type="assessment_round",
        entity_id=rd.id,
        payload_diff={"type": rd.type, "round_number": rd.round_number},
    )
    return await _round_to_dict(db, rd)


#: HRP-376: the kebab actions a round tab offers, keyed by what they do
#: rather than by a target status — "restore" has to land on ``complete``
#: or ``in_progress`` depending on where the round was archived from, so
#: a bare status write cannot express it.
ROUND_ACTIONS = ("complete", "reopen", "archive", "restore")

#: Legacy PATCH shape (``{"status": ...}``) mapped onto the actions.
_STATUS_TO_ACTION = {
    "complete": "complete",
    "in_progress": "reopen",
    "archived": "archive",
}


async def update_round_status(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    round_id: uuid.UUID,
    new_status: str,
    archived_reason: str | None = None,
) -> dict[str, Any]:
    """Legacy entry point — ``{"status": ...}`` mapped onto an action."""
    action = _STATUS_TO_ACTION.get(new_status)
    if action is None:
        raise AppError("invalid_round_status", status.HTTP_400_BAD_REQUEST)
    return await apply_round_action(
        db, tenant_id, user_id, round_id, action, archived_reason=archived_reason
    )


async def apply_round_action(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    round_id: uuid.UUID,
    action: str,
    *,
    archived_reason: str | None = None,
) -> dict[str, Any]:
    """Run one round-lifecycle transition (HRP-376).

    * ``complete`` — freezes the round: the acting evaluator's own sheet is
      submitted, and every non-terminal external invite is revoked so a
      link that is already in someone's inbox stops working. The evaluator
      who follows it sees "This invitation was revoked".
    * ``reopen`` — hands scoring back. Revoked invites are deliberately
      *not* resurrected: the token was handed out as dead, so bringing it
      back would silently re-open a link its holder was told was closed,
      and we would have no record of who still has it. Re-inviting is one
      click and leaves an audit trail (decision recorded on HRP-376 §7c).
    * ``archive`` — drops the round out of the candidate's aggregate while
      keeping every score readable, and revokes its live invites for the
      same reason ``complete`` does.
    * ``restore`` — returns the round to whichever side of complete it was
      archived from.
    """
    if action not in ROUND_ACTIONS:
        raise AppError("invalid_round_status", status.HTTP_400_BAD_REQUEST)
    # Every guard below is read-then-write on the same row, so the round
    # has to be locked *before* they run — otherwise a concurrent
    # archive + complete both pass and the loser's write lands on top.
    rd = await _load_round(db, tenant_id, round_id, for_update=True)

    if action == "complete":
        if rd.archived_at is not None:
            raise AppError("round_archived_read_only", status.HTTP_409_CONFLICT)
        if rd.status == "complete":
            raise AppError("round_already_complete", status.HTTP_409_CONFLICT)
        # HRP-1075: the same rule that lights the button (round_completion).
        if not (await round_completion(db, tenant_id, rd))["can_complete"]:
            raise AppError("round_not_completable", status.HTTP_409_CONFLICT)
        rd.status = "complete"
        rd.completed_at = datetime.now(UTC)
        if user_id is not None:
            await _submit_own_sheet(db, tenant_id, rd, user_id)
        await _revoke_round_invites(db, rd, user_id)
    elif action == "reopen":
        if rd.archived_at is not None:
            raise AppError("round_archived_read_only", status.HTTP_409_CONFLICT)
        rd.status = "in_progress"
        rd.completed_at = None
    elif action == "archive":
        # Archiving twice would restamp ``archived_at`` and drop the
        # original reason when the second call carries none — the kebab
        # only offers Restore at that point, so a second archive is a
        # stale tab or a double click.
        if rd.archived_at is not None:
            raise AppError("round_already_archived", status.HTTP_409_CONFLICT)
        rd.status = "archived"
        rd.archived_at = datetime.now(UTC)
        rd.archived_reason = archived_reason
        # REDO 04.09: archiving closes the round to writes exactly like
        # completing it, so the links handed out for it have to die the
        # same way — otherwise an evaluator opens a sheet whose scores
        # are already excluded from the candidate's aggregate.
        await _revoke_round_invites(db, rd, user_id)
    else:  # restore
        if rd.archived_at is None:
            raise AppError("round_not_archived", status.HTTP_409_CONFLICT)
        rd.archived_at = None
        rd.archived_reason = None
        rd.status = "complete" if rd.completed_at is not None else "in_progress"

    await db.commit()
    await db.refresh(rd)
    # Archiving/restoring changes which rounds feed the candidate's
    # Average score, so it always has to be recomputed here.
    await recompute_manager_score(db, tenant_id, rd.candidate_vacancy_id)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action=f"assessment_round.{action}",
        entity_type="assessment_round",
        entity_id=rd.id,
    )
    return await _round_to_dict(db, rd)


async def _submit_own_sheet(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    rd: AssessmentRound,
    user_id: uuid.UUID,
) -> None:
    """Mark the acting evaluator's sheet submitted when they complete.

    "Mark as complete" *is* the internal evaluator's submit — there is no
    separate button — so the sheet has to record it, otherwise the round
    would close with everyone's work still flagged as a draft.
    """
    result = await db.execute(
        select(RecruitmentAssessment).where(
            RecruitmentAssessment.round_id == rd.id,
            RecruitmentAssessment.evaluator_user_id == user_id,
        )
    )
    own = result.scalar_one_or_none()
    if own is None or own.status == "submitted":
        return
    own.status = "submitted"
    own.submitted_at = datetime.now(UTC)
    own.version += 1


async def _revoke_round_invites(
    db: AsyncSession, rd: AssessmentRound, user_id: uuid.UUID | None
) -> int:
    """Kill every still-live external invite on a round. Returns the count.

    Terminal invites (submitted / declined / expired) are left alone: a
    submitted evaluation must keep counting towards the aggregate, and
    rewriting a declined one would lose why it ended.
    """
    result = await db.execute(
        select(AssessmentInvite).where(
            AssessmentInvite.round_id == rd.id,
            AssessmentInvite.status.in_(INVITE_ACTIVE_STATUSES),
            AssessmentInvite.revoked_at.is_(None),
        )
    )
    revoked = 0
    now = datetime.now(UTC)
    for inv in result.scalars().all():
        # An invite past its deadline is already dead; leaving it as
        # ``expired`` keeps the recruiter-facing history honest.
        if inv.expires_at < now:
            continue
        inv.status = "revoked"
        inv.revoked_at = now
        inv.revoked_by = user_id
        revoked += 1
    return revoked


async def _assert_pre_interview_slot_free(
    db: AsyncSession,
    rd: AssessmentRound,
    *,
    evaluator_user_id: uuid.UUID | None = None,
    evaluator_invite_id: uuid.UUID | None = None,
) -> None:
    """HRP-369: a pre_interview round holds exactly one evaluator.

    Called on every path that can claim the slot (internal evaluator row,
    invite creation, sheet creation on invite acceptance). Locks the round
    row to serialize concurrent claims; ``rd`` may be a pre-lock read —
    only the immutable ``id``/``type`` are used. The caller's own claim
    (matching ``evaluator_user_id`` / ``evaluator_invite_id``) stays
    idempotent. Sheets of revoked or declined invites no longer occupy the
    slot, and a sheet orphaned by user deletion (both evaluator columns
    NULL) never does — otherwise a dead sheet would brick the round.
    """
    if rd.type != "pre_interview":
        return
    await db.execute(
        select(AssessmentRound.id).where(AssessmentRound.id == rd.id).with_for_update()
    )
    evaluator_q = select(AssessmentRoundEvaluator.user_id).where(
        AssessmentRoundEvaluator.round_id == rd.id
    )
    if evaluator_user_id is not None:
        evaluator_q = evaluator_q.where(
            AssessmentRoundEvaluator.user_id != evaluator_user_id
        )
    other_evaluator = await db.execute(evaluator_q)

    sheet_q = (
        select(RecruitmentAssessment.id)
        .outerjoin(
            AssessmentInvite,
            RecruitmentAssessment.evaluator_invite_id == AssessmentInvite.id,
        )
        .where(
            RecruitmentAssessment.round_id == rd.id,
            or_(
                # Another internal evaluator's sheet (NULL user never matches).
                RecruitmentAssessment.evaluator_user_id.is_not(None),
                # A live invited evaluator's sheet. Same tuple the
                # aggregates exclude — the slot rule and the counting rule
                # must not be able to drift apart (HRP-383).
                AssessmentInvite.status.notin_(_UNCOUNTED_INVITE_STATUSES),
            ),
        )
    )
    # NULL-safe own-claim exclusion: a plain ``~(col == own)`` would drop
    # NULL-column rows (invited sheets when checking a user, and vice
    # versa) because the negation evaluates to NULL.
    if evaluator_user_id is not None:
        sheet_q = sheet_q.where(
            or_(
                RecruitmentAssessment.evaluator_user_id.is_(None),
                RecruitmentAssessment.evaluator_user_id != evaluator_user_id,
            )
        )
    if evaluator_invite_id is not None:
        sheet_q = sheet_q.where(
            or_(
                RecruitmentAssessment.evaluator_invite_id.is_(None),
                RecruitmentAssessment.evaluator_invite_id != evaluator_invite_id,
            )
        )
    other_sheet = await db.execute(sheet_q)

    if other_evaluator.first() is not None or other_sheet.first() is not None:
        # HRP-383: an invited evaluator meets this on the public consent
        # page, where "pre_interview round allows a single evaluator"
        # describes an internal data-model rule they can neither see nor
        # act on. Same 409, copy written for the person reading it. Two
        # literal raises rather than one computed code, so the i18n scan
        # can still verify both catalog keys exist.
        if evaluator_invite_id is not None:
            raise AppError(
                "pre_interview_slot_taken_external", status.HTTP_409_CONFLICT
            )
        raise AppError("pre_interview_single_evaluator", status.HTTP_409_CONFLICT)


#: HRP-373: who may be picked in the `+ Add evaluator` dialog. Taken
#: verbatim from the ticket — the hiring decision belongs to the people
#: who own the org chart, not to every account that can open a vacancy.
#: A user adding *themselves* bypasses this list: "Start scoring this
#: round" is gated by the router's own require_role and must keep working
#: for recruiters.
#: HRP-630: on top of the roles, the vacancy's own hiring manager - whatever
#: role they hold - may be named an evaluator on its rounds: they already
#: read the vacancy, and fill in their own sheet there at ``view``.
ELIGIBLE_EVALUATOR_ROLES = ("platform_admin", "admin", "manager")


async def _vacancy_hiring_manager_id(
    db: AsyncSession, vacancy_id: uuid.UUID
) -> uuid.UUID | None:
    return await db.scalar(
        select(Vacancy.hiring_manager_id).where(Vacancy.id == vacancy_id)
    )


async def list_eligible_evaluators(
    db: AsyncSession, tenant_id: uuid.UUID, round_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Tenant users that can be added as evaluators on ``round_id``.

    Rows already on the round are returned with ``already_evaluator`` set
    so the picker can grey them out rather than silently drop them (a
    missing colleague reads as a bug to the recruiter).
    """
    from app.modules.auth.models import Role, User, user_roles

    rd = await _load_round(db, tenant_id, round_id)
    existing_rows = await db.execute(
        select(AssessmentRoundEvaluator.user_id).where(
            AssessmentRoundEvaluator.round_id == rd.id
        )
    )
    existing = set(existing_rows.scalars().all())
    vacancy_id = await _round_vacancy_id(db, rd)
    # HRP-971: nobody the fence keeps off the vacancy scores on it.
    fenced = {u.id for u in await fenced_users(db, tenant_id, vacancy_id)}
    eligible: ColumnElement[bool] = Role.code.in_(ELIGIBLE_EVALUATOR_ROLES)
    hiring_manager_id = await _vacancy_hiring_manager_id(db, vacancy_id)
    if hiring_manager_id is not None:
        eligible = or_(eligible, User.id == hiring_manager_id)

    rows = await db.execute(
        select(User)
        .join(user_roles, user_roles.c.user_id == User.id)
        .join(Role, Role.id == user_roles.c.role_id)
        .where(
            User.tenant_id == tenant_id,
            User.is_active.is_(True),
            eligible,
        )
        .distinct()
        .order_by(User.first_name, User.last_name, User.email)
    )
    return [
        {
            "id": u.id,
            "email": u.email,
            "first_name": u.first_name,
            "last_name": u.last_name,
            "full_name": _user_full_name(u),
            "already_evaluator": u.id in existing,
        }
        for u in rows.scalars().all()
        if u.id not in fenced
    ]


async def _assert_evaluator_eligible(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    evaluator_user_id: uuid.UUID,
    vacancy_id: uuid.UUID,
) -> Any:
    """Load the target user and refuse anyone outside the allowed roles."""
    from app.modules.auth.models import Role, User, user_roles

    target = await db.get(User, evaluator_user_id)
    if target is None or target.tenant_id != tenant_id or not target.is_active:
        raise AppError("evaluator_user_not_found", status.HTTP_404_NOT_FOUND)
    if evaluator_user_id == await _vacancy_hiring_manager_id(db, vacancy_id):
        return target
    allowed = await db.execute(
        select(Role.code)
        .join(user_roles, user_roles.c.role_id == Role.id)
        .where(
            user_roles.c.user_id == evaluator_user_id,
            Role.code.in_(ELIGIBLE_EVALUATOR_ROLES),
        )
        .limit(1)
    )
    if allowed.first() is None:
        raise AppError("evaluator_role_not_eligible", status.HTTP_403_FORBIDDEN)
    return target


async def add_evaluator(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    round_id: uuid.UUID,
    evaluator_user_id: uuid.UUID,
) -> dict[str, Any]:
    # The membership row has a composite PK, so the check-then-insert
    # below is a race: two parallel adds of the same evaluator would both
    # see "not there yet" and the loser would 500 on the unique index.
    # Locking the round first makes the pair atomic (and keeps the lock
    # ordering identical to apply_round_action's).
    rd = await _load_round(db, tenant_id, round_id, for_update=True)
    # HRP-376: a completed or archived round takes no new evaluators —
    # reopening it is the documented way back in.
    _assert_round_open(rd)
    # HRP-373: adding a *colleague* is role-gated and notifies them;
    # claiming your own sheet ("Start scoring this round") is neither.
    is_self = user_id is not None and user_id == evaluator_user_id
    vacancy_id = await _round_vacancy_id(db, rd)
    target = None
    if not is_self:
        target = await _assert_evaluator_eligible(
            db, tenant_id, evaluator_user_id, vacancy_id
        )
    # HRP-369: the FIRST user to start scoring becomes the round's only
    # evaluator (re-adding themselves stays idempotent); any other claim
    # on the slot is rejected.
    await refuse_fenced_assignees(
        db, tenant_id, vacancy_id, user_ids={evaluator_user_id}
    )
    await _assert_pre_interview_slot_free(db, rd, evaluator_user_id=evaluator_user_id)
    existing = await db.execute(
        select(AssessmentRoundEvaluator).where(
            AssessmentRoundEvaluator.round_id == rd.id,
            AssessmentRoundEvaluator.user_id == evaluator_user_id,
        )
    )
    is_new = existing.scalar_one_or_none() is None
    if is_new:
        db.add(AssessmentRoundEvaluator(round_id=rd.id, user_id=evaluator_user_id))
        await db.commit()
    # Pre-create the draft assessment sheet so PATCH endpoints can hit it.
    await get_or_create_assessment(
        db, tenant_id, rd.id, evaluator_user_id=evaluator_user_id
    )
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_round.add_evaluator",
        entity_type="assessment_round",
        entity_id=rd.id,
        payload_diff={"evaluator_user_id": str(evaluator_user_id)},
    )
    if is_new and target is not None:
        # Re-adding an existing evaluator must not spam them again.
        await _notify_evaluator_invited(db, tenant_id, rd, evaluator_user_id)
    return await _round_to_dict(db, rd)


async def _notify_evaluator_invited(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    rd: AssessmentRound,
    evaluator_user_id: uuid.UUID,
) -> None:
    """Publish the "you were asked to evaluate X" notification (HRP-373).

    The link points at the candidate page in the vacancy's context — the
    surface that already renders the Manager assessments block (HRP-366)
    — with the round preselected. A dedicated ``/assess`` route would be a
    second copy of the same sheet with none of the surrounding context.

    Best-effort: a notification failure must never lose the evaluator that
    was just added.
    """
    from app.core.events import publish

    cv = await db.get(CandidateVacancy, rd.candidate_vacancy_id)
    if cv is None:
        return
    candidate = await db.get(Candidate, cv.candidate_id)
    vacancy = await db.get(Vacancy, cv.vacancy_id)
    try:
        await publish(
            "recruitment.assessment.evaluator_invited",
            {
                "tenant_id": str(tenant_id),
                "vacancy_id": str(cv.vacancy_id),
                "evaluator_user_id": str(evaluator_user_id),
                "candidate_name": candidate_display_name(candidate, fallback=""),
                "vacancy_title": vacancy.title if vacancy else None,
                # Type + number rather than a rendered label: the round
                # name is prose and belongs in the per-locale template.
                "round_type": rd.type,
                "round_number": rd.round_number,
                "link": (
                    f"/recruitment/candidates/{cv.candidate_id}"
                    f"?vacancyId={cv.vacancy_id}&round={rd.id}"
                ),
            },
        )
    except Exception:  # noqa: BLE001 - notification is not the transaction
        log.exception("evaluator_invited notification failed for round=%s", rd.id)


# ---------------------------------------------------------------------------
# Assessments — per-evaluator sheets
# ---------------------------------------------------------------------------


async def get_or_create_assessment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    round_id: uuid.UUID,
    *,
    evaluator_user_id: uuid.UUID | None = None,
    evaluator_invite_id: uuid.UUID | None = None,
    evaluator_display_name: str | None = None,
) -> RecruitmentAssessment:
    if evaluator_user_id is None and evaluator_invite_id is None:
        raise AppError("evaluator_user_or_invite_required", status.HTTP_400_BAD_REQUEST)
    rd = await _load_round(db, tenant_id, round_id)
    # Take the scale snapshot lazily — on the first sheet creation.
    cv = await db.get(CandidateVacancy, rd.candidate_vacancy_id)
    if cv is not None:
        vacancy = await db.get(Vacancy, cv.vacancy_id)
        if vacancy is not None:
            await _snapshot_vacancy_scale(db, vacancy)

    async def _find_existing() -> RecruitmentAssessment | None:
        if evaluator_user_id is not None:
            result = await db.execute(
                select(RecruitmentAssessment).where(
                    RecruitmentAssessment.round_id == rd.id,
                    RecruitmentAssessment.evaluator_user_id == evaluator_user_id,
                )
            )
        else:
            result = await db.execute(
                select(RecruitmentAssessment).where(
                    RecruitmentAssessment.round_id == rd.id,
                    RecruitmentAssessment.evaluator_invite_id == evaluator_invite_id,
                )
            )
        return result.scalar_one_or_none()

    existing = await _find_existing()
    if existing is not None:
        return existing
    # HRP-369: sheet creation also claims the pre_interview single slot —
    # the invite-acceptance path arrives here without add_evaluator.
    await _assert_pre_interview_slot_free(
        db,
        rd,
        evaluator_user_id=evaluator_user_id,
        evaluator_invite_id=evaluator_invite_id,
    )
    if rd.type == "pre_interview":
        # Re-check under the round lock: two simultaneous first loads of
        # the same evaluator's sheet would otherwise both pass the guard
        # (own claim excluded) and the loser would 500 on the unique index.
        existing = await _find_existing()
        if existing is not None:
            return existing
    a = RecruitmentAssessment(
        tenant_id=tenant_id,
        round_id=rd.id,
        evaluator_type="user" if evaluator_user_id is not None else "invited",
        evaluator_user_id=evaluator_user_id,
        evaluator_invite_id=evaluator_invite_id,
        evaluator_display_name=evaluator_display_name,
        status="draft",
        version=1,
    )
    db.add(a)
    await db.commit()
    await db.refresh(a)
    return a


async def list_assessments_for_round(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    round_id: uuid.UUID,
    *,
    viewer_user_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """Evaluation sheets on a round, filtered for the requesting viewer.

    HRP-373: an evaluator must not read a colleague's scores before their
    own sheet is in. Seeing someone else's answers first anchors your own
    — the whole point of collecting several independent opinions. The gate
    lifts once the viewer's own sheet is submitted (which is also what
    completing the round does), or once the round itself is closed.

    Invited (external) sheets are never hidden: they are the recruiter's
    collected material, and HRP-377's "View submission" reads them.
    ``viewer_user_id=None`` keeps the unfiltered view for internal callers
    (aggregates, exports) that have already done their own gating.

    HRP-629 REDO: the gate is membership-aware (:func:`_anchoring_gate_active`)
    — a viewer who holds no sheet and is not on the evaluator list (a manager
    at ``view``, an admin watching) has nothing to anchor, so they read every
    sheet even while the round is live. The role gate and the vacancy scope
    guard on the route decide who gets here at all.
    """
    rd = await _load_round(db, tenant_id, round_id)
    result = await db.execute(
        select(RecruitmentAssessment).where(
            RecruitmentAssessment.round_id == round_id,
            RecruitmentAssessment.tenant_id == tenant_id,
        )
    )
    assessments = list(result.scalars().all())
    if viewer_user_id is not None and await _anchoring_gate_active(
        db, rd, viewer_user_id
    ):
        assessments = [
            a
            for a in assessments
            if a.evaluator_user_id is None or a.evaluator_user_id == viewer_user_id
        ]
    return [await _assessment_to_dict(db, a) for a in assessments]


def _round_is_closed(rd: AssessmentRound) -> bool:
    """True once the round no longer accepts scoring (HRP-376)."""
    return rd.archived_at is not None or rd.status in ("complete", "archived")


def _assert_round_open(rd: AssessmentRound) -> None:
    """Refuse a mutation on a completed or archived round (HRP-376)."""
    if rd.archived_at is not None or rd.status == "archived":
        raise AppError("round_archived_read_only", status.HTTP_409_CONFLICT)
    if rd.status == "complete":
        raise AppError("round_completed_read_only", status.HTTP_409_CONFLICT)


async def assert_round_open(
    db: AsyncSession, tenant_id: uuid.UUID, round_id: uuid.UUID
) -> AssessmentRound:
    """Load ``round_id`` and refuse the call unless it still takes writes.

    The public (token) surface needs the same HRP-376 read-only rule the
    authenticated one enforces, but it never holds an ``AssessmentRound``
    of its own — it only knows the invite's ``round_id``.
    """
    rd = await _load_round(db, tenant_id, round_id)
    _assert_round_open(rd)
    return rd


async def _anchoring_gate_active(
    db: AsyncSession,
    rd: AssessmentRound,
    viewer_user_id: uuid.UUID | None,
) -> bool:
    """True while ``viewer_user_id`` must not read a colleague's scores.

    HRP-373: an evaluator who has not submitted yet would anchor their own
    judgement on whatever a colleague already entered, which defeats the
    point of collecting independent opinions. The gate lifts on their own
    submit, or once the round itself is closed — the same two conditions
    :func:`list_assessments_for_round` uses.

    Membership matters here in a way it does not there: an admin or
    recruiter *watching* the round (no sheet, not on the evaluator list)
    has nothing to anchor and keeps the full view.
    """
    if viewer_user_id is None or _round_is_closed(rd):
        return False
    own = (
        await db.execute(
            select(RecruitmentAssessment).where(
                RecruitmentAssessment.round_id == rd.id,
                RecruitmentAssessment.evaluator_user_id == viewer_user_id,
            )
        )
    ).scalar_one_or_none()
    if own is not None:
        return own.status != "submitted"
    listed = await db.execute(
        select(AssessmentRoundEvaluator.user_id).where(
            AssessmentRoundEvaluator.round_id == rd.id,
            AssessmentRoundEvaluator.user_id == viewer_user_id,
        )
    )
    return listed.first() is not None


async def get_assessment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    assessment_id: uuid.UUID,
    *,
    viewer_user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """One evaluation sheet, gated the same way the round listing is.

    HRP-373: fetching a colleague's sheet by id is the same disclosure
    :func:`list_assessments_for_round` filters out, so it is refused while
    the anti-anchoring gate is up. ``viewer_user_id=None`` keeps the
    unfiltered read for internal callers (the public token flow reads its
    own external sheet through here).
    """
    a = await _load_assessment(db, tenant_id, assessment_id)
    if viewer_user_id is not None and a.evaluator_user_id not in (
        None,
        viewer_user_id,
    ):
        rd = await _load_round(db, tenant_id, a.round_id)
        if await _anchoring_gate_active(db, rd, viewer_user_id):
            raise AppError(
                "assessment_hidden_until_own_submitted", status.HTTP_403_FORBIDDEN
            )
    return await _assessment_to_dict(db, a)


async def set_competence_score(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    assessment_id: uuid.UUID,
    competence_id: uuid.UUID,
    payload: CompetenceScoreIn,
) -> dict[str, Any]:
    a = await _load_assessment(db, tenant_id, assessment_id)
    await ensure_vacancy_unlocked(
        db, tenant_id, "manager_assessments", round_id=a.round_id
    )
    if (
        a.evaluator_user_id is not None
        and user_id is not None
        and a.evaluator_user_id != user_id
    ):
        raise AppError("assessment_sheet_owner_only", status.HTTP_403_FORBIDDEN)
    # HRP-376: once the round is complete or archived every sheet on it is
    # read-only — including the external ones still holding a live token.
    # The round is locked for the (short) write transaction so a score
    # cannot slip in between another request's "is it open?" check and its
    # complete/archive write.
    _assert_round_open(await _load_round(db, tenant_id, a.round_id, for_update=True))
    result = await db.execute(
        select(AssessmentCompetenceScore).where(
            AssessmentCompetenceScore.assessment_id == a.id,
            AssessmentCompetenceScore.competence_id == competence_id,
        )
    )
    row = result.scalar_one_or_none()
    # The score and the comment are independent fields: a PATCH touches only
    # what it actually sends. Without this the comment textarea — which saves
    # through this same endpoint — would have to replay the current score,
    # and any client whose mirror of it lagged (the common case while an
    # indicator save is still in flight) would silently rewrite the score.
    scores_touched = bool(payload.model_fields_set & {"score_value", "score_source"})
    comment_touched = "comment" in payload.model_fields_set
    # HRP-378: a *manual* overall edit resets the competence's indicator
    # answers, so the two can never disagree. Only a real score edit counts —
    # a note left on a competence scored through its indicators must not
    # discard those indicators.
    resets_indicators = (
        scores_touched
        and payload.score_source == "manual"
        and (
            row is None
            or row.score_value != payload.score_value
            or row.score_source != payload.score_source
        )
    )
    if row is None:
        row = AssessmentCompetenceScore(
            tenant_id=tenant_id,
            assessment_id=a.id,
            competence_id=competence_id,
            score_value=payload.score_value,
            score_source=payload.score_source,
            comment=payload.comment,
        )
        db.add(row)
    else:
        if scores_touched:
            row.score_value = payload.score_value
            row.score_source = payload.score_source
        if comment_touched:
            row.comment = payload.comment
    if resets_indicators:
        # Delete rather than NULL the rows: an explicitly-stored NULL is
        # the "Not assessed" answer and would render as a selected chip,
        # while the spec asks for nothing selected at all.
        await db.execute(
            delete(AssessmentIndicatorScore).where(
                AssessmentIndicatorScore.assessment_id == a.id,
                AssessmentIndicatorScore.competence_id == competence_id,
            )
        )
    a.version += 1
    round_id = a.round_id
    assessment_id = a.id
    await db.commit()
    await db.refresh(row)
    cv_id = await _cv_id_for_round(db, round_id)
    if cv_id is not None:
        await recompute_manager_score(db, tenant_id, cv_id)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment.competence_score_set",
        entity_type="assessment",
        entity_id=assessment_id,
        payload_diff={
            "competence_id": str(competence_id),
            "score_value": payload.score_value,
            "source": payload.score_source,
        },
    )
    return _competence_score_to_dict(row)


async def set_indicator_score(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    assessment_id: uuid.UUID,
    indicator_id: uuid.UUID,
    payload: IndicatorScoreIn,
) -> dict[str, Any]:
    a = await _load_assessment(db, tenant_id, assessment_id)
    await ensure_vacancy_unlocked(
        db, tenant_id, "manager_assessments", round_id=a.round_id
    )
    if (
        a.evaluator_user_id is not None
        and user_id is not None
        and a.evaluator_user_id != user_id
    ):
        raise AppError("assessment_sheet_owner_only", status.HTTP_403_FORBIDDEN)
    _assert_round_open(await _load_round(db, tenant_id, a.round_id, for_update=True))
    result = await db.execute(
        select(AssessmentIndicatorScore).where(
            AssessmentIndicatorScore.assessment_id == a.id,
            AssessmentIndicatorScore.indicator_id == indicator_id,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        row = AssessmentIndicatorScore(
            tenant_id=tenant_id,
            assessment_id=a.id,
            indicator_id=indicator_id,
            competence_id=payload.competence_id,
            score_value=payload.score_value,
            comment=payload.comment,
        )
        db.add(row)
    else:
        row.score_value = payload.score_value
        row.comment = payload.comment
        row.competence_id = payload.competence_id

    # HRP-378: indicators are the finer-grained answer, so whenever any of
    # them carries a score the overall is derived from them — a previously
    # hand-picked overall is overwritten rather than left to contradict
    # them. The reverse direction (manual overall wipes the indicators)
    # lives in ``set_competence_score``; together they keep exactly one of
    # the two sides authoritative at any moment.
    indicator_result = await db.execute(
        select(AssessmentIndicatorScore).where(
            AssessmentIndicatorScore.assessment_id == a.id,
            AssessmentIndicatorScore.competence_id == payload.competence_id,
        )
    )
    indicators = [
        i for i in indicator_result.scalars().all() if i.score_value is not None
    ]
    overall_result = await db.execute(
        select(AssessmentCompetenceScore).where(
            AssessmentCompetenceScore.assessment_id == a.id,
            AssessmentCompetenceScore.competence_id == payload.competence_id,
        )
    )
    overall = overall_result.scalar_one_or_none()
    if indicators:
        avg = round(
            sum(i.score_value for i in indicators if i.score_value is not None)
            / len(indicators)
        )
        if overall is None:
            overall = AssessmentCompetenceScore(
                tenant_id=tenant_id,
                assessment_id=a.id,
                competence_id=payload.competence_id,
                score_value=avg,
                score_source="computed_from_indicators",
            )
            db.add(overall)
        else:
            overall.score_value = avg
            overall.score_source = "computed_from_indicators"
    elif overall is not None and overall.score_source != "manual":
        # HRP-348: the last indicator score was cleared — a stale computed
        # overall must not keep the competence looking assessed.
        overall.score_value = None
    a.version += 1
    round_id = a.round_id
    assessment_id = a.id
    await db.commit()
    await db.refresh(row)
    cv_id = await _cv_id_for_round(db, round_id)
    if cv_id is not None:
        await recompute_manager_score(db, tenant_id, cv_id)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment.indicator_score_set",
        entity_type="assessment",
        entity_id=assessment_id,
        payload_diff={
            "indicator_id": str(indicator_id),
            "score_value": payload.score_value,
        },
    )
    return _indicator_score_to_dict(row)


async def submit_assessment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    assessment_id: uuid.UUID,
    *,
    final_notes: str | None = None,
) -> dict[str, Any]:
    a = await _load_assessment(db, tenant_id, assessment_id)
    await ensure_vacancy_unlocked(
        db, tenant_id, "manager_assessments", round_id=a.round_id
    )
    # HRP-830: the sheet's scores are its evaluator's (``set_*_score``), so
    # is submitting it - ``runs_rounds`` reaches every sheet in scope.
    if (
        a.evaluator_user_id is not None
        and user_id is not None
        and a.evaluator_user_id != user_id
    ):
        raise AppError("assessment_sheet_owner_only", status.HTTP_403_FORBIDDEN)
    a.status = "submitted"
    a.submitted_at = datetime.now(UTC)
    if final_notes is not None:
        a.final_notes = final_notes
    a.version += 1
    await db.commit()
    await db.refresh(a)
    cv_id = await _cv_id_for_round(db, a.round_id)
    if cv_id is not None:
        await recompute_manager_score(db, tenant_id, cv_id)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment.submit",
        entity_type="assessment",
        entity_id=a.id,
    )
    return await _assessment_to_dict(db, a)


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


async def recompute_manager_score(
    db: AsyncSession, tenant_id: uuid.UUID, cv_id: uuid.UUID
) -> None:
    """Recompute ``candidate_vacancies.manager_score`` for one CV.

    The round it aggregates is chosen by :func:`select_manager_score_round`
    (HRP-727: hiring order, not chronology); ``manager_score`` is the mean
    of the ``score_value`` levels across every counted evaluator and
    competence in that one round, and the CV's snapshot scale weights
    rebase it onto ``manager_score_weight``.
    """

    cv = await db.get(CandidateVacancy, cv_id)
    if cv is None or cv.tenant_id != tenant_id:
        return

    chosen = (await resolve_score_rounds(db, tenant_id, [cv_id])).get(cv_id)
    chosen_avg = await _round_average(db, chosen.id) if chosen is not None else None
    if chosen is None or chosen_avg is None:
        cv.manager_score = None
        cv.manager_score_weight = None
        cv.manager_score_source_round_id = None
        cv.manager_score_updated_at = datetime.now(UTC)
        await db.commit()
        log.info("manager score cleared: tenant=%s cv=%s", tenant_id, cv_id)
        return
    cv.manager_score = float(chosen_avg)
    cv.manager_score_source_round_id = chosen.id
    cv.manager_score_updated_at = datetime.now(UTC)
    # convert avg level → weight via vacancy snapshot
    vacancy = await db.get(Vacancy, cv.vacancy_id)
    snapshot = vacancy.assessment_scale_snapshot if vacancy else None
    cv.manager_score_weight = _level_to_weight(snapshot, chosen_avg)
    await db.commit()
    log.info(
        "manager score recomputed: tenant=%s cv=%s round=%s",
        tenant_id,
        cv_id,
        chosen.id,
    )


async def round_completion(
    db: AsyncSession, tenant_id: uuid.UUID, rd: AssessmentRound
) -> dict[str, Any]:
    """HRP-1075: may ``Mark as complete`` close the round - one rule for the
    button (read off :func:`round_aggregate`) and the ``complete`` action.

    At least one profile competence is scored, and every Critical one by at
    least one counted sheet: an internal evaluator's (a draft too) or a
    submitted external one. Whose sheet does not matter - the caller's own
    half-filled sheet never takes the button away from what colleagues
    already scored. Computed over every sheet, past the HRP-373 anchoring
    gate: it says which Critical competences nobody scored, never a score.
    """
    competences = await list_vacancy_profile_competences(
        db, tenant_id, await _round_vacancy_id(db, rd)
    )
    scored = set(
        (
            await db.execute(
                select(AssessmentCompetenceScore.competence_id)
                .join(
                    RecruitmentAssessment,
                    RecruitmentAssessment.id == AssessmentCompetenceScore.assessment_id,
                )
                .where(
                    RecruitmentAssessment.round_id == rd.id,
                    RecruitmentAssessment.tenant_id == tenant_id,
                    AssessmentCompetenceScore.score_value.is_not(None),
                    _COUNTABLE_SHEET,
                )
            )
        )
        .scalars()
        .all()
    )
    ids = [(normalize_competence_id(c["id"] or c["name"]), c) for c in competences]
    unscored_critical = [
        str(cid)
        for cid, c in ids
        if c["criticality"] == "critical" and cid not in scored
    ]
    return {
        "can_complete": any(cid in scored for cid, _ in ids) and not unscored_critical,
        "unscored_critical_ids": unscored_critical,
    }


async def round_aggregate(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    round_id: uuid.UUID,
    *,
    viewer_user_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Round-level and per-competence averages for the round header.

    HRP-374: the round ``average`` is the same number the vacancy's
    Candidates block shows (:func:`_round_average` — the mean level across
    every counted evaluator and competence), plus ``average_weight``, that
    level rebased onto the scale's weights the same way
    ``candidate_vacancies.manager_score_weight`` is. Both are ``None`` when
    nothing has been scored yet, which the UI renders as an em dash.

    HRP-373: this payload names every scorer and their individual score,
    so it obeys the same anti-anchoring gate as
    :func:`list_assessments_for_round` — while the gate is up for
    ``viewer_user_id`` the aggregate is computed over *only* the sheets
    that listing would show them (their own plus the external ones).
    Hiding ``scorers`` alone would not be enough: with two evaluators the
    colleague's exact score is recoverable from ``average``/``min``/``max``
    and the viewer's own number. ``viewer_user_id=None`` keeps the
    unfiltered aggregate for internal callers.
    """
    rd = await _load_round(db, tenant_id, round_id)
    a_result = await db.execute(
        select(RecruitmentAssessment).where(
            RecruitmentAssessment.round_id == rd.id,
            RecruitmentAssessment.tenant_id == tenant_id,
            _COUNTABLE_SHEET,
        )
    )
    assessments = list(a_result.scalars().all())
    visible_ids: set[uuid.UUID] | None = None
    if await _anchoring_gate_active(db, rd, viewer_user_id):
        assessments = [
            a
            for a in assessments
            if a.evaluator_user_id is None or a.evaluator_user_id == viewer_user_id
        ]
        visible_ids = {a.id for a in assessments}
    evaluator_names = await _resolve_evaluator_names(db, tenant_id, assessments)

    by_competence: dict[str, list[dict[str, Any]]] = {}
    for a in assessments:
        scores_result = await db.execute(
            select(AssessmentCompetenceScore).where(
                AssessmentCompetenceScore.assessment_id == a.id,
                AssessmentCompetenceScore.score_value.is_not(None),
            )
        )
        is_internal = a.evaluator_user_id is not None
        for sc in scores_result.scalars().all():
            assert sc.score_value is not None
            by_competence.setdefault(str(sc.competence_id), []).append(
                {
                    # HRP-374 REDO (11.09): the tooltip names every
                    # evaluator in full, colleague or external alike.
                    "evaluator": evaluator_names[a.id],
                    "evaluator_type": "internal" if is_internal else "external",
                    "score": sc.score_value,
                }
            )

    # threshold from scale snapshot or vacancy default
    cv = await db.get(CandidateVacancy, rd.candidate_vacancy_id)
    vacancy = await db.get(Vacancy, cv.vacancy_id) if cv else None
    snapshot = vacancy.assessment_scale_snapshot if vacancy else None
    threshold = 2
    if snapshot:
        threshold = snapshot.get("divergence_threshold", 2)
    competences = []
    for cid, entries in by_competence.items():
        scores = [e["score"] for e in entries]
        avg = round(sum(scores) / len(scores), 2)
        spread = max(scores) - min(scores)
        competences.append(
            {
                "competence_id": cid,
                "average": avg,
                "average_weight": _level_to_weight(snapshot, avg),
                "min": min(scores),
                "max": max(scores),
                # A single evaluator can never disagree with anyone.
                "diverges": len(scores) > 1 and spread >= threshold,
                "scorers": entries,
            }
        )
    overall = await _round_average(db, rd.id, only_assessment_ids=visible_ids)
    return {
        **await round_completion(db, tenant_id, rd),
        "round_id": rd.id,
        "average": overall,
        "average_weight": (
            _level_to_weight(snapshot, overall) if overall is not None else None
        ),
        "competences": competences,
        "divergence_threshold": threshold,
    }


async def _resolve_evaluator_names(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    assessments: Sequence[RecruitmentAssessment],
) -> dict[uuid.UUID, str]:
    """Map assessment id → human evaluator name for divergence tooltips.

    Internal evaluators are named from their user row; invited ones carry
    the name they gave on the public sheet (or the one the recruiter typed
    on the invite). Falls back to the opaque id so a deleted user never
    blanks out the tooltip.
    """
    from app.modules.auth.models import User

    user_ids = {a.evaluator_user_id for a in assessments if a.evaluator_user_id}
    invite_ids = {a.evaluator_invite_id for a in assessments if a.evaluator_invite_id}

    by_user: dict[uuid.UUID, str] = {}
    if user_ids:
        rows = await db.execute(
            select(User).where(User.id.in_(user_ids), User.tenant_id == tenant_id)
        )
        for u in rows.scalars().all():
            by_user[u.id] = f"{u.first_name} {u.last_name}".strip()
    by_invite: dict[uuid.UUID, str] = {}
    if invite_ids:
        rows_i = await db.execute(
            select(AssessmentInvite).where(
                AssessmentInvite.id.in_(invite_ids),
                AssessmentInvite.tenant_id == tenant_id,
            )
        )
        for inv in rows_i.scalars().all():
            if inv.evaluator_name:
                by_invite[inv.id] = inv.evaluator_name

    out: dict[uuid.UUID, str] = {}
    for a in assessments:
        name = a.evaluator_display_name
        if not name and a.evaluator_user_id:
            name = by_user.get(a.evaluator_user_id)
        if not name and a.evaluator_invite_id:
            name = by_invite.get(a.evaluator_invite_id)
        out[a.id] = name or (
            f"user:{a.evaluator_user_id}"
            if a.evaluator_user_id
            else f"invited:{a.evaluator_invite_id}"
        )
    return out


# ---------------------------------------------------------------------------
# Manager-assessment invites (public flow)
# ---------------------------------------------------------------------------


async def list_vacancy_profile_competences(
    db: AsyncSession, tenant_id: uuid.UUID, vacancy_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Return the vacancy profile's competence list (empty when no profile).

    Entries are whitelisted to the fields the evaluation sheet needs —
    ``profile_data`` also carries salary and other recruiter-only blocks
    that must never leak through the public token endpoint.
    """
    result = await db.execute(
        select(VacancyProfile).where(
            VacancyProfile.vacancy_id == vacancy_id,
            VacancyProfile.tenant_id == tenant_id,
        )
    )
    profile = result.scalar_one_or_none()
    raw = (profile.profile_data or {}).get("competences") if profile else None
    if not isinstance(raw, list):
        return []
    competences: list[dict[str, Any]] = []
    for comp in raw:
        if not isinstance(comp, dict):
            continue
        if not (comp.get("id") or comp.get("name")):
            continue
        competences.append(
            {
                "id": comp.get("id"),
                "name": comp.get("name"),
                "criticality": comp.get("criticality"),
                "indicators": comp.get("indicators") or [],
            }
        )
    return competences


async def create_invites(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    cv_id: uuid.UUID,
    payload: ManagerAssessmentInviteCreate,
) -> list[dict[str, Any]]:
    cv = await _load_cv(db, tenant_id, cv_id)
    await ensure_vacancy_unlocked(db, tenant_id, "manager_assessments", cv_id=cv.id)
    await refuse_fenced_assignees(
        db, tenant_id, cv.vacancy_id, emails={i.email for i in payload.invitees}
    )
    round_id = payload.round_id
    rd: AssessmentRound | None = None
    if round_id is not None:
        rd = await _load_round(db, tenant_id, round_id)
        if rd.candidate_vacancy_id != cv.id:
            raise AppError(
                "round_id_candidate_vacancy_mismatch", status.HTTP_400_BAD_REQUEST
            )
        # HRP-376: no new external links on a closed round — the ones
        # already out there were just revoked.
        _assert_round_open(rd)
        if rd.type == "pre_interview":
            # HRP-369: refuse upfront instead of letting the evaluator
            # discover the occupied slot at consent time. A live invite
            # (submitted, or active and unexpired) also holds the slot;
            # expired/revoked/declined ones can be replaced.
            if len(payload.invitees) > 1:
                raise AppError(
                    "pre_interview_single_evaluator", status.HTTP_409_CONFLICT
                )
            await _assert_pre_interview_slot_free(db, rd)
            live_invite = await db.execute(
                select(AssessmentInvite.id).where(
                    AssessmentInvite.round_id == rd.id,
                    or_(
                        AssessmentInvite.status == "submitted",
                        and_(
                            AssessmentInvite.status.in_(INVITE_ACTIVE_STATUSES),
                            AssessmentInvite.expires_at > datetime.now(UTC),
                        ),
                    ),
                )
            )
            if live_invite.first() is not None:
                raise AppError(
                    "pre_interview_single_evaluator", status.HTTP_409_CONFLICT
                )
    # HRP-352: an invite without a filled vacancy profile would land the
    # evaluator on an empty sheet — refuse upfront with an actionable error.
    if not await list_vacancy_profile_competences(db, tenant_id, cv.vacancy_id):
        raise AppError("vacancy_profile_no_competences", status.HTTP_400_BAD_REQUEST)
    # HRP-576: claimed for the whole batch before the first row is
    # written — a refusal mid-loop would leave part of the batch invited
    # and part not, with no way for the caller to tell which.
    await _claim_invite_mail_budget([i.email for i in payload.invitees])
    expires_at = datetime.now(UTC) + timedelta(days=payload.expires_in_days)

    candidate = await db.get(Candidate, cv.candidate_id)
    vacancy = await db.get(Vacancy, cv.vacancy_id)
    vacancy_title = vacancy.title if vacancy else None

    # i18n F4: invitees are external evaluators without an account, so
    # every invite email of this batch uses the tenant default locale.
    from app.core.i18n import resolve_locale, translate
    from app.modules.company.models import Tenant

    tenant = await db.get(Tenant, tenant_id)
    locale = resolve_locale(tenant_default=tenant.default_locale if tenant else None)
    candidate_name = candidate_display_name(
        candidate, fallback=translate("email.fallback.unnamed", locale)
    )

    results: list[dict[str, Any]] = []
    for invitee in payload.invitees:
        token, token_h = issue_token()
        invite = AssessmentInvite(
            tenant_id=tenant_id,
            candidate_vacancy_id=cv.id,
            token=token,
            token_hash=token_h,
            email=invitee.email,
            evaluator_name=invitee.name,
            status="pending",
            expires_at=expires_at,
            round_id=rd.id if rd is not None else None,
            allow_reediting=payload.allow_reediting,
            personal_message=payload.personal_message,
            delivery_status="queued",
            invited_by=user_id,
        )
        db.add(invite)
        await db.flush()

        try:
            from app.core.email import enqueue_email
            from app.core.email_templates import (
                render_manager_assessment_invite_email,
            )

            # HRP-351: the subject/body must name the candidate being
            # evaluated (not the evaluator) and carry the personal message.
            subject, html_body = render_manager_assessment_invite_email(
                token,
                candidate_name,
                vacancy_title,
                evaluator_name=invitee.name,
                personal_message=payload.personal_message,
                expires_in_days=payload.expires_in_days,
                locale=locale,
            )
            enqueue_email(
                invitee.email,
                subject,
                html_body,
                tenant_id=str(tenant_id),
                template_code="recruitment.assessment_invite",
            )
            invite.delivery_status = "sent"
        except Exception:
            log.exception("Failed to enqueue recruitment invite email for cv=%s", cv_id)
            await _refund_invite_mail_budget([invitee.email])
            invite.delivery_status = "delivery_failed"
            invite.delivery_error = "Email backend rejected the send"

        await db.commit()
        await db.refresh(invite)
        await audit_service.record_event(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            action="assessment_invite.create",
            entity_type="assessment_invite",
            entity_id=invite.id,
            payload_diff={
                "email": invitee.email,
                "round_id": str(rd.id) if rd else None,
            },
        )
        results.append(_invite_to_dict(invite))
    return results


async def list_manager_invites(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    cv_id: uuid.UUID,
) -> list[dict[str, Any]]:
    await _load_cv(db, tenant_id, cv_id)
    result = await db.execute(
        select(AssessmentInvite)
        .where(
            AssessmentInvite.candidate_vacancy_id == cv_id,
            AssessmentInvite.tenant_id == tenant_id,
        )
        .order_by(AssessmentInvite.created_at)
    )
    return [_invite_to_dict(inv) for inv in result.scalars().all()]


async def revoke_invite(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    invite_id: uuid.UUID,
) -> dict[str, Any]:
    inv = await _load_invite(db, tenant_id, invite_id)
    if inv.revoked_at is not None:
        return _invite_to_dict(inv)
    inv.revoked_at = datetime.now(UTC)
    inv.revoked_by = user_id
    inv.status = "revoked"
    await db.commit()
    await db.refresh(inv)
    # HRP-383: revoking an evaluator who had already submitted drops their
    # scores out of the round, so the denormalized manager_score the
    # vacancy's Candidates block reads has to be rebuilt — otherwise the
    # stored number keeps quoting an evaluation that no longer counts.
    # (Declining needs no such call: public_decline refuses a submitted
    # invite, and an unsubmitted external draft never counted.)
    #
    # The revoke itself is already committed and is the thing the caller
    # asked for; a failed recompute must not undo it. Log loudly instead —
    # a silently stale manager_score is invisible otherwise.
    try:
        await recompute_manager_score(db, tenant_id, inv.candidate_vacancy_id)
    except Exception:  # noqa: BLE001
        log.exception(
            "recruitment: manager_score recompute failed after revoking "
            "invite %s — stored score may be stale for cv %s",
            inv.id,
            inv.candidate_vacancy_id,
        )
        # A failure mid-statement leaves the AsyncSession needing a
        # rollback; without one the audit write below raises
        # PendingRollbackError and turns the already-committed revoke
        # into a 500 (review fix).
        with contextlib.suppress(Exception):
            await db.rollback()
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_invite.revoke",
        entity_type="assessment_invite",
        entity_id=inv.id,
    )
    return _invite_to_dict(inv)


#: HRP-377: statuses whose invite can still be mailed again. ``opened`` /
#: ``in_progress`` are excluded on purpose — the evaluator already has the
#: link open, and a second copy reads as a nag.
RESENDABLE_INVITE_STATUSES = ("pending",)

#: Statuses whose token is already dead. Re-mailing one of these sends a
#: link that answers 410 the moment it is followed — and the email would
#: claim it "expires in 1 day" on top of that.
TERMINAL_INVITE_STATUSES = ("submitted", "declined", "revoked", "expired")

#: Window of the per-recipient mail cap (HRP-576 (e)).
INVITE_MAIL_WINDOW_SECONDS = 3600

#: What to put in ``Retry-After`` when the throttle store itself is down
#: (HRP-576 (a)): the client should come back soon — the refusal is about
#: a missing dependency, not about an exhausted budget.
THROTTLE_OUTAGE_RETRY_AFTER_SECONDS = 30


#: Header the 503 carries so a client knows the refusal is temporary.
THROTTLE_OUTAGE_HEADERS = {"Retry-After": str(THROTTLE_OUTAGE_RETRY_AFTER_SECONDS)}


def _throttle_fails_closed(ref: object) -> bool:
    """Deployment-dependent policy for an unreachable throttle store.

    * SaaS — fail **closed** (the caller raises 503), like
      ``signup._enforce_rate_limit``. Redis is part of the platform
      there, and a multi-tenant mail reputation is not worth risking on
      a flaky dependency.
    * Community / self-hosted — fail **open** with a warning. Redis is
      genuinely optional in those builds: ``core.email.enqueue_email``
      falls back to sending inline when the broker is unreachable, so a
      hard refusal here would break invitations on installations where
      they work today, to guard an inbox the operator owns anyway.

    Returns whether the caller must refuse; the caller raises so its
    error code stays a literal the i18n catalog guard can check.
    """
    if settings.deployment_mode == "saas":
        log.exception(
            "recruitment: invite mail throttle unavailable, refusing send for %s",
            ref,
        )
        return True
    log.warning(
        "recruitment: invite mail throttle unavailable, sending %s without "
        "a limit (no Redis on this deployment)",
        ref,
        exc_info=True,
    )
    return False


async def _claim_resend_slot(invite_id: uuid.UUID) -> None:
    """Per-invite resend throttle backed by an atomic Redis ``SET NX EX``.

    Resending is free (``BILLING_EXEMPT``) and needs no evaluator
    consent, so without a throttle any authorized manager could mail-bomb
    an external address the product itself put in the To: field.

    The claim is atomic — two concurrent resends can't both win, because
    ``SET NX`` picks a single owner without a read-then-write race — and
    it is taken *before* the send, not after: an attacker must not be
    able to buy extra sends by making the delivery fail.
    """
    cooldown = settings.invite_resend_cooldown_seconds
    if cooldown <= 0:
        return
    try:
        async with redis_client() as client:
            key = f"recruitment:invite-resend:{invite_id}"
            claimed = await client.set(key, "1", nx=True, ex=cooldown)
            if not claimed:
                # Exact remaining seconds go in the header, not the
                # message: a localized "try again in N seconds" would
                # need plural rules in every catalog to stay grammatical.
                ttl = await client.ttl(key)
                raise AppError(
                    "invite_resend_cooldown",
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": str(ttl if ttl and ttl > 0 else cooldown)},
                )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        if _throttle_fails_closed(invite_id):
            raise AppError(
                "invite_resend_throttle_unavailable",
                status.HTTP_503_SERVICE_UNAVAILABLE,
                headers=dict(THROTTLE_OUTAGE_HEADERS),
            ) from exc


async def _claim_invite_mail_budget(emails: Sequence[str]) -> None:
    """Hourly cap on invitation emails per recipient address (HRP-576 (e)).

    The per-invite cooldown only slows *resends* of one invitation: new
    invites to the same mailbox were unlimited, so the flood the cooldown
    blocks was still reachable by creating invitations in a loop. This
    counts every invitation email — new and re-sent — against the
    recipient.

    A cap, not a cooldown: inviting one hiring manager to evaluate a
    whole shortlist in one sitting is normal use, and a per-address
    cooldown would break it. The ceiling sits far above that batch and
    far below an unusable inbox.
    """
    cap = settings.invite_mail_cap_per_recipient_per_hour
    if cap <= 0:
        return
    try:
        async with redis_client() as client:
            # Counted, not de-duplicated: one batch repeating the same
            # address is exactly the flood this guards against. Hashed:
            # counting a recipient does not require keeping the address
            # itself in the throttle keyspace.
            counted = [
                (_invite_mail_key(email), sends)
                for email, sends in sorted(
                    Counter(e.strip().lower() for e in emails).items()
                )
            ]
            # One pipeline for the whole batch, checked afterwards: a
            # refusal rolls every increment back, so a rejected batch
            # never leaves part of its addresses charged for mail that
            # was not sent (review fix).
            async with client.pipeline(transaction=True) as pipe:
                for key, sends in counted:
                    # The window is anchored at the first send: re-arming
                    # it on every refused attempt would let a retrying
                    # client keep an address over cap forever (review
                    # fix). ``SET ... EX NX`` + ``INCRBY`` rather than
                    # ``EXPIRE ... NX`` for that anchor — the EXPIRE flags
                    # need Redis 7.x, which the fleet's system Redis does
                    # not guarantee, and on 6.x the unsupported flag would
                    # fail the whole claim straight into the fail-closed
                    # 503 below (HRP-596). Same reasoning as
                    # ``core.redis.bump_counter``, which this batch cannot
                    # use: one refusal has to roll the whole batch back.
                    pipe.set(key, 0, ex=INVITE_MAIL_WINDOW_SECONDS, nx=True)
                    pipe.incrby(key, sends)
                results = await pipe.execute()
            over = next(
                (
                    key
                    for (key, _), count in zip(counted, results[1::2], strict=True)
                    if count > cap
                ),
                None,
            )
            if over is not None:
                async with client.pipeline(transaction=True) as pipe:
                    for key, sends in counted:
                        pipe.decrby(key, sends)
                    await pipe.execute()
                ttl = await client.ttl(over)
                raise AppError(
                    "invite_email_rate_limited",
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={
                        "Retry-After": str(
                            ttl if ttl and ttl > 0 else INVITE_MAIL_WINDOW_SECONDS
                        )
                    },
                )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        if _throttle_fails_closed("recipient batch"):
            raise AppError(
                "invite_mail_throttle_unavailable",
                status.HTTP_503_SERVICE_UNAVAILABLE,
                headers=dict(THROTTLE_OUTAGE_HEADERS),
            ) from exc


def _invite_mail_key(normalized_email: str) -> str:
    digest = hashlib.sha256(normalized_email.encode()).hexdigest()[:32]
    return f"recruitment:invite-mail:{digest}"


async def _refund_invite_mail_budget(emails: Sequence[str]) -> None:
    """Return unsent units to the recipient's hourly mail budget.

    Best-effort compensation for a claim whose email never left the
    building (the broker refused the enqueue): the cap protects the
    recipient's inbox, and an unsent email never reached it. Never
    raises — the send path already recorded ``delivery_failed`` and a
    failed refund only costs headroom that expires with the window.
    """
    if settings.invite_mail_cap_per_recipient_per_hour <= 0:
        return
    try:
        async with redis_client() as client:
            for email, sends in Counter(e.strip().lower() for e in emails).items():
                key = _invite_mail_key(email)
                if await client.decrby(key, sends) < 0:
                    # The window lapsed between claim and refund — a
                    # negative counter would grant extra headroom.
                    await client.delete(key)
    except Exception:  # noqa: BLE001
        log.warning("invite mail budget refund failed", exc_info=True)


async def resend_invite(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    invite_id: uuid.UUID,
) -> dict[str, Any]:
    """Re-send an external evaluator invitation (HRP-377).

    The same token is mailed again: issuing a new one would silently kill
    a link the evaluator may already have open in another tab, and the
    reason to resend is almost always a bounced or lost email rather than
    a compromised token.
    """
    inv = await _load_invite(db, tenant_id, invite_id)
    effective = effective_invite_status(inv)
    # A bounced delivery re-opens the resend for a link the evaluator
    # never got — but only while that link is still alive. It is not a way
    # around the status gate: mailing an expired or declined invite would
    # deliver a token ``resolve_invite_by_token`` answers 410 to.
    resendable = effective not in TERMINAL_INVITE_STATUSES and (
        effective in RESENDABLE_INVITE_STATUSES
        or inv.delivery_status == "delivery_failed"
    )
    if not resendable or inv.revoked_at is not None:
        raise AppError("invite_resend_terminal_status", status.HTTP_409_CONFLICT)
    if inv.token is None:
        raise AppError("invite_not_found", status.HTTP_404_NOT_FOUND)
    # HRP-971: the link goes out again - not to one who has since applied.
    cv = await _load_cv(db, tenant_id, inv.candidate_vacancy_id)
    await refuse_fenced_assignees(db, tenant_id, cv.vacancy_id, emails={inv.email})

    # HRP-545: throttled only once the invite is known to be resendable —
    # a dead invite keeps answering the informative 409 instead of
    # burning the cooldown slot on an email that was never going to go.
    await _claim_resend_slot(inv.id)
    # HRP-576: and the resend counts against the recipient's hourly cap,
    # so per-invite cooldowns can't be stacked into a flood by rotating
    # invitations aimed at the same mailbox.
    await _claim_invite_mail_budget([inv.email])

    candidate = await db.get(Candidate, cv.candidate_id)
    vacancy = await db.get(Vacancy, cv.vacancy_id)

    from app.core.i18n import resolve_locale, translate
    from app.modules.company.models import Tenant

    tenant = await db.get(Tenant, tenant_id)
    locale = resolve_locale(tenant_default=tenant.default_locale if tenant else None)
    candidate_name = candidate_display_name(
        candidate, fallback=translate("email.fallback.unnamed", locale)
    )
    remaining_days = max(1, (inv.expires_at - datetime.now(UTC)).days)

    try:
        from app.core.email import enqueue_email
        from app.core.email_templates import render_manager_assessment_invite_email

        subject, html_body = render_manager_assessment_invite_email(
            inv.token,
            candidate_name,
            vacancy.title if vacancy else None,
            evaluator_name=inv.evaluator_name,
            personal_message=inv.personal_message,
            expires_in_days=remaining_days,
            locale=locale,
        )
        enqueue_email(
            inv.email,
            subject,
            html_body,
            tenant_id=str(tenant_id),
            template_code="recruitment.assessment_invite",
        )
        inv.delivery_status = "sent"
        inv.delivery_error = None
    except Exception:
        log.exception("Failed to re-enqueue recruitment invite email %s", invite_id)
        inv.delivery_status = "delivery_failed"
        inv.delivery_error = "Email backend rejected the send"
        # The resend *slot* stays consumed (an attacker must not buy
        # extra sends by making delivery fail) — but the recipient's
        # hourly budget counts delivered mail, and this one never left.
        await _refund_invite_mail_budget([inv.email])
    inv.delivery_retry_count = (inv.delivery_retry_count or 0) + 1
    await db.commit()
    await db.refresh(inv)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_invite.resend",
        entity_type="assessment_invite",
        entity_id=inv.id,
        payload_diff={"retry_count": inv.delivery_retry_count},
    )
    return _invite_to_dict(inv)


async def extend_invite(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    invite_id: uuid.UUID,
    additional_days: int,
) -> dict[str, Any]:
    inv = await _load_invite(db, tenant_id, invite_id)
    # HRP-359: declined is terminal — the token is dead, so extending the
    # expiry would silently succeed while the link stays invalid forever.
    if inv.revoked_at is not None or inv.status in ("submitted", "declined"):
        raise AppError("invite_extend_terminal_status", status.HTTP_409_CONFLICT)
    # HRP-971: an extension revives the link - not for one who has since applied.
    cv = await _load_cv(db, tenant_id, inv.candidate_vacancy_id)
    await refuse_fenced_assignees(db, tenant_id, cv.vacancy_id, emails={inv.email})
    new_exp = inv.expires_at + timedelta(days=additional_days)
    # Cap at 30 days from creation.
    max_exp = inv.created_at + timedelta(days=30)
    if new_exp > max_exp:
        new_exp = max_exp
    inv.expires_at = new_exp
    if inv.status == "expired":
        inv.status = "pending"
    await db.commit()
    await db.refresh(inv)
    await audit_service.record_event(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        action="assessment_invite.extend",
        entity_type="assessment_invite",
        entity_id=inv.id,
        payload_diff={"new_expires_at": new_exp.isoformat()},
    )
    return _invite_to_dict(inv)


# ---------------------------------------------------------------------------
# Helpers — internal
# ---------------------------------------------------------------------------


async def _load_scale(
    db: AsyncSession, tenant_id: uuid.UUID, scale_id: uuid.UUID
) -> AssessmentScale:
    scale = await db.get(AssessmentScale, scale_id)
    if scale is None or scale.tenant_id != tenant_id:
        raise AppError("scale_not_found", status.HTTP_404_NOT_FOUND)
    return scale


async def _scale_to_dict(db: AsyncSession, scale: AssessmentScale) -> dict[str, Any]:
    lvl_result = await db.execute(
        select(AssessmentScaleLevel)
        .where(AssessmentScaleLevel.scale_id == scale.id)
        .order_by(AssessmentScaleLevel.sort_order, AssessmentScaleLevel.value)
    )
    levels = [
        {
            "id": lvl.id,
            "value": lvl.value,
            "label": lvl.label,
            "description": lvl.description,
            "weight": lvl.weight,
            "color": lvl.color,
            "sort_order": lvl.sort_order,
        }
        for lvl in lvl_result.scalars().all()
    ]
    return {
        "id": scale.id,
        "tenant_id": scale.tenant_id,
        "name": scale.name,
        "description": scale.description,
        "is_default": scale.is_default,
        "archived_at": scale.archived_at,
        "divergence_threshold": scale.divergence_threshold,
        "version": scale.version,
        "created_at": scale.created_at,
        "updated_at": scale.updated_at,
        "levels": levels,
    }


async def _clear_default(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    except_id: uuid.UUID | None = None,
) -> None:
    result = await db.execute(
        select(AssessmentScale).where(
            AssessmentScale.tenant_id == tenant_id,
            AssessmentScale.is_default.is_(True),
        )
    )
    for scale in result.scalars().all():
        if except_id is not None and scale.id == except_id:
            continue
        scale.is_default = False
    # Flush now: the unit of work orders same-table UPDATEs by primary key, so
    # the caller's new default could hit the one-default index first.
    await db.flush()


async def _scale_in_use(
    db: AsyncSession, tenant_id: uuid.UUID, scale_id: uuid.UUID
) -> bool:
    result = await db.execute(
        select(Vacancy.id).where(
            Vacancy.tenant_id == tenant_id,
            Vacancy.assessment_scale_id == scale_id,
            Vacancy.assessment_scale_snapshot.is_not(None),
        )
    )
    return result.scalar_one_or_none() is not None


async def _load_vacancy(
    db: AsyncSession, tenant_id: uuid.UUID, vacancy_id: uuid.UUID
) -> Vacancy:
    v = await db.get(Vacancy, vacancy_id)
    if v is None or v.tenant_id != tenant_id:
        raise AppError("vacancy_not_found", status.HTTP_404_NOT_FOUND)
    return v


async def _round_vacancy_id(db: AsyncSession, rd: AssessmentRound) -> uuid.UUID:
    vacancy_id = await db.scalar(
        select(CandidateVacancy.vacancy_id).where(
            CandidateVacancy.id == rd.candidate_vacancy_id
        )
    )
    assert vacancy_id is not None  # the link is NOT NULL and cascades
    return vacancy_id


async def _load_cv(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    cv_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> CandidateVacancy:
    """``for_update`` takes the row lock and re-reads the row under it, as
    ``_load_round`` does - FOR NO KEY UPDATE, the lock the candidate PATCH
    takes, which the foreign-key checks of child inserts do not wait on."""
    cv = await db.get(
        CandidateVacancy,
        cv_id,
        with_for_update={"key_share": True} if for_update else None,
        populate_existing=for_update,
    )
    if cv is None or cv.tenant_id != tenant_id:
        raise AppError("candidate_vacancy_not_found", status.HTTP_404_NOT_FOUND)
    return cv


async def _load_round(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    round_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> AssessmentRound:
    """Load a round, optionally taking its row lock first.

    ``for_update`` is what makes the lifecycle guards actually hold: the
    round's state machine (complete / reopen / archive / restore) and the
    "is this round still open?" checks are read-then-write, so without a
    ``SELECT ... FOR UPDATE`` two concurrent calls both pass their guard
    and the second silently overwrites the first. ``populate_existing``
    goes with it so the locked SELECT refreshes an identity-map row that
    a *different* session already advanced (memory:
    feedback_sqlalchemy_race_fix).
    """
    if for_update:
        rd = (
            await db.execute(
                select(AssessmentRound)
                .where(
                    AssessmentRound.id == round_id,
                    AssessmentRound.tenant_id == tenant_id,
                )
                .execution_options(populate_existing=True)
                .with_for_update()
            )
        ).scalar_one_or_none()
    else:
        rd = await db.get(AssessmentRound, round_id)
    if rd is None or rd.tenant_id != tenant_id:
        raise AppError("assessment_round_not_found", status.HTTP_404_NOT_FOUND)
    return rd


async def _load_assessment(
    db: AsyncSession, tenant_id: uuid.UUID, assessment_id: uuid.UUID
) -> RecruitmentAssessment:
    a = await db.get(RecruitmentAssessment, assessment_id)
    if a is None or a.tenant_id != tenant_id:
        raise AppError("assessment_not_found", status.HTTP_404_NOT_FOUND)
    return a


async def _load_invite(
    db: AsyncSession, tenant_id: uuid.UUID, invite_id: uuid.UUID
) -> AssessmentInvite:
    inv = await db.get(AssessmentInvite, invite_id)
    if inv is None or inv.tenant_id != tenant_id:
        raise AppError("invite_not_found", status.HTTP_404_NOT_FOUND)
    return inv


async def _cv_id_for_round(db: AsyncSession, round_id: uuid.UUID) -> uuid.UUID | None:
    rd = await db.get(AssessmentRound, round_id)
    if rd is None:
        return None
    return rd.candidate_vacancy_id


def _user_full_name(user: Any) -> str:
    """Display name for an evaluator, falling back to the email local part."""
    name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    return name or (user.email or "").split("@")[0]


def _initials(full_name: str) -> str:
    """Two-letter avatar initials — "Anna Petrova" → "AP"."""
    parts = [p for p in full_name.split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


async def _round_to_dict(db: AsyncSession, rd: AssessmentRound) -> dict[str, Any]:
    from app.modules.auth.models import User

    evaluators_result = await db.execute(
        select(AssessmentRoundEvaluator).where(
            AssessmentRoundEvaluator.round_id == rd.id
        )
    )
    evaluators = evaluators_result.scalars().all()
    # HRP-373: the round header renders one avatar per internal evaluator,
    # so the row needs a name and initials — not just an opaque user id.
    by_user: dict[uuid.UUID, Any] = {}
    if evaluators:
        users_result = await db.execute(
            select(User).where(
                User.id.in_([ev.user_id for ev in evaluators]),
                User.tenant_id == rd.tenant_id,
            )
        )
        by_user = {u.id: u for u in users_result.scalars().all()}
    submitted_result = await db.execute(
        select(RecruitmentAssessment.evaluator_user_id).where(
            RecruitmentAssessment.round_id == rd.id,
            RecruitmentAssessment.evaluator_user_id.is_not(None),
            RecruitmentAssessment.status == "submitted",
        )
    )
    submitted = set(submitted_result.scalars().all())
    invite_evals_result = await db.execute(
        select(AssessmentInvite).where(AssessmentInvite.round_id == rd.id)
    )
    invites = invite_evals_result.scalars().all()
    return {
        "id": rd.id,
        "tenant_id": rd.tenant_id,
        "candidate_vacancy_id": rd.candidate_vacancy_id,
        "type": rd.type,
        "round_number": rd.round_number,
        "status": rd.status,
        "created_by": rd.created_by,
        "completed_at": rd.completed_at,
        "archived_at": rd.archived_at,
        "archived_reason": rd.archived_reason,
        "created_at": rd.created_at,
        "updated_at": rd.updated_at,
        "evaluators": [
            {
                "user_id": ev.user_id,
                "invited_at": ev.invited_at,
                "full_name": (
                    _user_full_name(by_user[ev.user_id])
                    if ev.user_id in by_user
                    else None
                ),
                "initials": (
                    _initials(_user_full_name(by_user[ev.user_id]))
                    if ev.user_id in by_user
                    else "?"
                ),
                "submitted": ev.user_id in submitted,
            }
            for ev in evaluators
        ],
        "invites": [_invite_to_dict(inv) for inv in invites],
    }


async def _assessment_to_dict(
    db: AsyncSession, a: RecruitmentAssessment
) -> dict[str, Any]:
    # Refresh so any prior commit-driven expire doesn't trigger a
    # synchronous lazy reload mid-render.
    await db.refresh(a)
    c_result = await db.execute(
        select(AssessmentCompetenceScore).where(
            AssessmentCompetenceScore.assessment_id == a.id
        )
    )
    competences = [_competence_score_to_dict(c) for c in c_result.scalars().all()]
    i_result = await db.execute(
        select(AssessmentIndicatorScore).where(
            AssessmentIndicatorScore.assessment_id == a.id
        )
    )
    indicators = [_indicator_score_to_dict(i) for i in i_result.scalars().all()]
    return {
        "id": a.id,
        "round_id": a.round_id,
        "evaluator_type": a.evaluator_type,
        "evaluator_user_id": a.evaluator_user_id,
        "evaluator_invite_id": a.evaluator_invite_id,
        "evaluator_display_name": a.evaluator_display_name,
        "status": a.status,
        "submitted_at": a.submitted_at,
        "final_notes": a.final_notes,
        "version": a.version,
        "created_at": a.created_at,
        "updated_at": a.updated_at,
        "competence_scores": competences,
        "indicator_scores": indicators,
    }


def _competence_score_to_dict(
    row: AssessmentCompetenceScore,
) -> dict[str, Any]:
    return {
        "id": row.id,
        "assessment_id": row.assessment_id,
        "competence_id": row.competence_id,
        "score_value": row.score_value,
        "score_source": row.score_source,
        "comment": row.comment,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _indicator_score_to_dict(
    row: AssessmentIndicatorScore,
) -> dict[str, Any]:
    return {
        "id": row.id,
        "assessment_id": row.assessment_id,
        "indicator_id": row.indicator_id,
        "competence_id": row.competence_id,
        "score_value": row.score_value,
        "comment": row.comment,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


#: Statuses a live invite can hold before the terminal ones
#: (``submitted`` / ``declined`` / ``revoked`` / ``expired``).
INVITE_ACTIVE_STATUSES = ("pending", "opened", "in_progress")


def effective_invite_status(inv: AssessmentInvite) -> str:
    """Invite status with expiry derived at read time (HRP-358).

    The stored status flips to ``expired`` lazily on a token resolve, but
    the recruiter-facing list must show ``expired`` even when the evaluator
    never clicked the link after the deadline.
    """
    if inv.status in INVITE_ACTIVE_STATUSES and inv.expires_at < datetime.now(
        UTC
    ):
        return "expired"
    return inv.status


def _invite_to_dict(inv: AssessmentInvite) -> dict[str, Any]:
    return {
        "id": inv.id,
        "candidate_vacancy_id": inv.candidate_vacancy_id,
        "round_id": inv.round_id,
        "email": inv.email,
        "evaluator_name": inv.evaluator_name,
        "status": effective_invite_status(inv),
        "allow_reediting": inv.allow_reediting,
        "expires_at": inv.expires_at,
        "opened_at": inv.opened_at,
        "submitted_at": inv.submitted_at,
        "declined_at": inv.declined_at,
        "revoked_at": inv.revoked_at,
        "delivery_status": inv.delivery_status,
        "delivery_error": inv.delivery_error,
        "delivery_retry_count": inv.delivery_retry_count,
        "created_at": inv.created_at,
    }


async def _round_average(
    db: AsyncSession,
    round_id: uuid.UUID,
    *,
    only_assessment_ids: set[uuid.UUID] | None = None,
) -> float | None:
    """Mean competence level across every counted sheet in the round.

    Single source of truth for "Average score": the round header, the
    per-round aggregate and ``candidate_vacancies.manager_score`` (which
    the vacancy Candidates block renders) all read this one number, so a
    recruiter never sees two different averages for the same round.

    ``only_assessment_ids`` narrows it to the sheets a particular viewer is
    allowed to see (HRP-373 anti-anchoring); an empty set means "nothing
    visible" and yields ``None``, not the unfiltered average.
    """
    stmt = (
        select(AssessmentCompetenceScore.score_value)
        .join(
            RecruitmentAssessment,
            RecruitmentAssessment.id == AssessmentCompetenceScore.assessment_id,
        )
        .where(
            RecruitmentAssessment.round_id == round_id,
            AssessmentCompetenceScore.score_value.is_not(None),
            _COUNTABLE_SHEET,
        )
    )
    if only_assessment_ids is not None:
        stmt = stmt.where(RecruitmentAssessment.id.in_(only_assessment_ids))
    result = await db.execute(stmt)
    scores = [s for s in result.scalars().all() if s is not None]
    if not scores:
        return None
    return round(sum(scores) / len(scores), 2)


def _level_to_weight(snapshot: dict[str, Any] | None, level: float) -> float | None:
    """Percent of scale for ``level`` on the vacancy's frozen scale snapshot.

    HRP-774: one conversion for the whole product — :func:`scale_percent`
    over the snapshot's level weights; the matrix and the canvas export read
    the same function, so the header can no longer show 66 % where the
    matrix shows 75 % for the same score.
    """
    if snapshot is None:
        return None
    return scale_percent(level, weighted_levels(snapshot.get("levels") or []))


__all__ = [
    "ensure_default_scale",
    "list_scales",
    "get_scale",
    "create_scale",
    "update_scale",
    "archive_scale",
    "delete_scale",
    "set_vacancy_scale",
    "list_rounds",
    "create_round",
    "update_round_status",
    "apply_round_action",
    "ROUND_ACTIONS",
    "add_evaluator",
    "list_eligible_evaluators",
    "ELIGIBLE_EVALUATOR_ROLES",
    "get_or_create_assessment",
    "list_assessments_for_round",
    "get_assessment",
    "assert_round_open",
    "set_competence_score",
    "set_indicator_score",
    "submit_assessment",
    "recompute_manager_score",
    "round_aggregate",
    "round_completion",
    "create_invites",
    "list_manager_invites",
    "revoke_invite",
    "resend_invite",
    "RESENDABLE_INVITE_STATUSES",
    "TERMINAL_INVITE_STATUSES",
    "extend_invite",
    "hash_token",
    "issue_token",
    "list_vacancy_profile_competences",
    "effective_invite_status",
    "INVITE_ACTIVE_STATUSES",
]
