"""Interview service — schedule, chunked upload, transcript, AV scan.

Extracted from ``service.py`` during the M-5 split (R4d) and extended in
HRP-202 (interview upload overhaul). Re-exports back into ``service``
are provided by a module ``__getattr__`` in ``service.py`` so legacy
callers using ``service.create_interview(...)`` continue to resolve to
the (potentially billing-wrapped) function in this module.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, get_args

from fastapi import status
from sqlalchemy import and_, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import billing_hooks
from app.core.errors import AppError
from app.modules.auth.models import User
from app.modules.employee.models import Employee

# Role constants live in recruitment.common because resolve_user_role()
# (also kept there) shares them with compare_candidates. Import here to
# keep the RBAC filter local to interview reads.
from app.modules.recruitment import consent_service
from app.modules.recruitment.common import (
    _FULL_ROLES,
    _HM_ROLES,
    _publish_event,
    candidate_display_name,
    ensure_vacancy_unlocked,
)
from app.modules.recruitment.models import (
    AIAnalysisRun,
    AIAssessment,
    Candidate,
    CandidateVacancy,
    Interview,
    InterviewInterviewer,
    InterviewSegment,
    ScaleConfig,
    UploadSession,
    VacancyProfile,
)
from app.modules.recruitment.resume_analysis_service import (
    _acquire_cv_lock,
    _pending_run,
)
from app.modules.recruitment.schemas import (
    AbortUploadRequest,
    CompleteUploadRequest,
    InitUploadRequest,
    InterviewArchiveRequest,
    InterviewCreate,
    InterviewSegmentUpdate,
    InterviewUpdate,
    PartUrlRequest,
    TextTranscriptRequest,
    TranscriptUpdate,
    UploadChunkAck,
)
from app.modules.recruitment.scope import fenced_users, refuse_fenced_assignees
from app.modules.recruitment.score_normalization import compute_normalized_ai_score
from app.modules.storage.models import File

logger = logging.getLogger(__name__)

# HRP-202: TUS-style upload sessions linger for 24h before the orphan
# cleanup task aborts the underlying S3 multipart and marks the row expired.
UPLOAD_SESSION_TTL = timedelta(hours=24)

# HRP-418: an archived interview can be restored from the "Show archived"
# filter for this long. Afterwards the recording is purged from object
# storage; the row itself survives for audit.
ARCHIVE_RETENTION_DAYS = 90

# Strict MIME allow-list per acceptance criteria. The frontend pre-checks
# this same set; the backend re-checks because client-side validation
# cannot be trusted.
_AUDIO_MIME = {
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mp4",
    "audio/x-m4a",
    "audio/m4a",
}
_VIDEO_MIME = {
    "video/mp4",
    "video/webm",
    "video/quicktime",
    # HRP-202 REDO: AVI recordings from legacy meeting-room hardware.
    "video/x-msvideo",
    "video/avi",
}
_TRANSCRIPT_MIME = {
    "application/pdf",
    "text/plain",
}

_MEDIA_MAX_BYTES = 500 * 1024 * 1024
_TRANSCRIPT_MAX_BYTES = 10 * 1024 * 1024

# Pre-signed playback URLs default to a short TTL so a leaked URL has
# narrow blast radius. The frontend auto-refreshes before expiry.
_SIGNED_URL_TTL = 300


def _kind_for_mime(mime: str) -> str | None:
    m = (mime or "").lower()
    if m in _AUDIO_MIME or m.startswith("audio/"):
        return "audio"
    if m in _VIDEO_MIME or m.startswith("video/"):
        return "video"
    if m in _TRANSCRIPT_MIME:
        return "text_transcript"
    return None


def _validate_upload_payload(
    mime: str, size_bytes: int, kind: str, *, is_demo: bool = False
) -> None:
    detected_kind = _kind_for_mime(mime)
    if detected_kind is None:
        raise AppError(
            "unsupported_mime_type",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            mime=mime,
        )
    if kind == "audio" and detected_kind != "audio":
        raise AppError(
            "kind_audio_requires_audio_mime",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if kind == "video" and detected_kind != "video":
        raise AppError(
            "kind_video_requires_video_mime",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    if kind == "text_transcript" and detected_kind != "text_transcript":
        raise AppError(
            "kind_transcript_requires_transcript_mime",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    # HRP-253 (D5): demo sandbox is text-only. The killswitch from D4 also
    # replaces the AI output, but blocking media at the upload door means
    # we never even spend S3 bytes on a sandbox transcript request.
    # HRP-276 / L5: message text is neutral so the error doesn't double
    # as a "this is a demo tenant" oracle for unauthenticated probes.
    if is_demo and detected_kind != "text_transcript":
        raise AppError(
            "media_upload_not_allowed_for_account",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )
    if is_demo:
        from app.config import settings

        demo_limit = settings.demo_max_upload_mb * 1024 * 1024
        if size_bytes > demo_limit:
            raise AppError(
                "file_exceeds_upload_limit",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                max_mb=settings.demo_max_upload_mb,
            )
        return
    limit = (
        _TRANSCRIPT_MAX_BYTES
        if detected_kind == "text_transcript"
        else _MEDIA_MAX_BYTES
    )
    if size_bytes > limit:
        raise AppError(
            "file_exceeds_size_limit",
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            max_mb=limit // (1024 * 1024),
        )


async def _enforce_demo_upload_quota(tenant_id: uuid.UUID) -> None:
    """HRP-253 (D5): per-session upload counter for demo tenants.

    Backed by ``demo:uploads:{tenant_id}`` in Redis with TTL anchored to
    the FIRST upload of the window so the counter expires together with
    the sandbox instead of sliding indefinitely. ``DEMO_QUOTA_UPLOADS ==
    0`` disables the cap. Redis errors degrade open — a flaky cache must
    not lock a paid tenant out of a feature it shares with demo via the
    same code path.
    """
    from redis.exceptions import RedisError

    from app.config import settings
    from app.core.redis import bump_counter

    if settings.demo_quota_uploads <= 0:
        return
    try:
        # The helper anchors the window to the first upload, so an
        # actively-retrying client can't push expiry out indefinitely.
        count = await bump_counter(
            f"demo:uploads:{tenant_id}", settings.demo_session_ttl_seconds
        )
        if count > settings.demo_quota_uploads:
            raise AppError(
                "upload_quota_exhausted",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
    except AppError:
        raise
    except (RedisError, ConnectionError, TimeoutError) as exc:
        # Narrow on purpose: a TypeError/ValueError out of the pipeline
        # unpack inside ``bump_counter`` would mean a redis-py contract
        # change, and silently failing open across all demo tenants on
        # that is worse than surfacing the regression. A malformed
        # ``REDIS_URL`` (``ValueError`` out of ``from_url``) is
        # misconfiguration and stays loud here for the same reason.
        logger.warning(
            "demo upload quota: redis unavailable, allowing tenant=%s (%s)",
            tenant_id,
            exc,
        )


async def _get_interview_with_relations(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    *,
    include_archived: bool = True,
) -> Interview:
    stmt = (
        select(Interview)
        .options(
            selectinload(Interview.segments),
            selectinload(Interview.interviewers),
        )
        .where(
            Interview.id == interview_id,
            Interview.tenant_id == tenant_id,
        )
    )
    if not include_archived:
        stmt = stmt.where(Interview.archived_at.is_(None))
    interview = (await db.execute(stmt)).scalar_one_or_none()
    if not interview:
        raise AppError("interview_not_found", status.HTTP_404_NOT_FOUND)
    return interview


def _role_filter_analysis(
    analysis_data: dict | None,
    role: str | None,
) -> dict | None:
    """Apply RBAC to the AI analysis payload (RECRUITING_MODULE.md §9.5)."""

    if analysis_data is None:
        return None

    role_norm = (role or "").lower()
    if role_norm in _FULL_ROLES:
        return analysis_data

    if role_norm in _HM_ROLES:
        out = dict(analysis_data)

        findings = out.get("process_findings") or []
        out["process_findings"] = [
            {
                "finding_type": f.get("finding_type"),
                "positive_reframe": f.get("positive_reframe"),
            }
            for f in findings
            if isinstance(f, dict) and f.get("positive_reframe")
        ]
        out.pop("red_flags", None)

        assessments = out.get("competence_assessments") or []
        trimmed: list[dict] = []
        for a in assessments:
            if not isinstance(a, dict):
                continue
            trimmed.append(
                {
                    "competence_id": a.get("competence_id"),
                    "score": a.get("score"),
                    "status": a.get("status"),
                    "citations": a.get("citations") or [],
                }
            )
        out["competence_assessments"] = trimmed
        return out

    return None


async def _active_scale_max(db: AsyncSession, tenant_id) -> float | None:
    """Max value of the tenant's active assessment scale (None if unset)."""
    return (
        await db.execute(
            select(ScaleConfig.max_value)
            .where(
                ScaleConfig.tenant_id == tenant_id,
                ScaleConfig.is_active.is_(True),
            )
            .order_by(ScaleConfig.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _with_normalized_scores(
    analysis: dict | None, scale_max: float | None
) -> dict | None:
    """HRP-673: attach ``normalized_score`` next to each raw competence score.

    ``analysis_data`` stores the canonical raw ``0..1`` score; consumers
    render on the tenant scale. Enriching at read time (instead of at
    analysis time) covers historical analyses and later scale changes
    without a migration — and keeps ``analysis_data`` itself untouched.
    """
    if not analysis:
        return analysis
    assessments = analysis.get("competence_assessments")
    if not assessments:
        return analysis
    out = dict(analysis)
    out["competence_assessments"] = [
        (
            {
                **a,
                "normalized_score": compute_normalized_ai_score(
                    a.get("score"), scale_max
                ),
            }
            if isinstance(a, dict)
            else a
        )
        for a in assessments
    ]
    return out


async def _interview_read(
    db: AsyncSession,
    interview: Interview,
    *,
    role: str | None = None,
    ai_assessments: list[AIAssessment] | None = None,
) -> dict:
    """``_interview_to_read`` plus the tenant scale for analysis enrichment
    and the interviewers' names."""
    scale_max = None
    if interview.analysis_data:
        scale_max = await _active_scale_max(db, interview.tenant_id)
    return _interview_to_read(
        interview,
        role=role,
        ai_assessments=ai_assessments,
        scale_max=scale_max,
        briefs=await _interviewer_briefs(db, interview.tenant_id, [interview]),
    )


def _interviewer_ids(interview: Interview) -> list[uuid.UUID]:
    """The link table in order, the legacy primary first when only it has it."""
    ids = [link.user_id for link in (interview.interviewers or [])]
    if interview.interviewer_id and interview.interviewer_id not in ids:
        ids.insert(0, interview.interviewer_id)
    return ids


async def _interviewer_briefs(
    db: AsyncSession, tenant_id: uuid.UUID, interviews: list[Interview]
) -> dict[uuid.UUID, dict]:
    """HRP-1019: name and position of every interviewer of ``interviews``
    in one query - what the company directory shows everyone, so a caller
    the section opens to ``view`` reads them without the picker's list.
    A user outside the tenant is left out."""
    ids = {uid for i in interviews for uid in _interviewer_ids(i)}
    if not ids:
        return {}
    rows = await db.execute(
        select(
            User.id,
            User.first_name,
            User.last_name,
            User.email,
            Employee.position_title,
        )
        .outerjoin(
            Employee,
            and_(Employee.user_id == User.id, Employee.tenant_id == User.tenant_id),
        )
        .where(User.id.in_(ids), User.tenant_id == tenant_id)
    )
    return {
        r.id: {
            "id": r.id,
            "full_name": f"{r.first_name} {r.last_name}".strip() or r.email,
            "position_title": r.position_title,
        }
        for r in rows
    }


def _interview_to_read(
    interview: Interview,
    *,
    role: str | None = None,
    ai_assessments: list[AIAssessment] | None = None,
    scale_max: float | None = None,
    briefs: dict[uuid.UUID, dict] | None = None,
) -> dict:
    segments = sorted((interview.segments or []), key=lambda s: (s.start_sec, s.id))
    ai_payload: list[dict] = []
    if ai_assessments and (role or "").lower() != "invited_evaluator":
        for ai in ai_assessments:
            ai_payload.append(
                {
                    "id": ai.id,
                    "interview_id": ai.interview_id,
                    "competence_id": ai.competence_id,
                    "score": ai.score,
                    "status": ai.status,
                    "citations": ai.citations or [],
                    "reasoning": (
                        ai.reasoning if (role or "").lower() in _FULL_ROLES else None
                    ),
                    "source_archived": bool(ai.source_archived),
                }
            )

    interviewer_ids = _interviewer_ids(interview)
    briefs = briefs or {}

    return {
        "id": interview.id,
        "candidate_vacancy_id": interview.candidate_vacancy_id,
        "round_id": interview.round_id,
        "title": interview.title,
        "type": interview.type,
        "timezone": interview.timezone,
        "duration_minutes": interview.duration_minutes,
        "interviewer_id": interview.interviewer_id,
        "interviewer_ids": interviewer_ids,
        "interviewers": [briefs[uid] for uid in interviewer_ids if uid in briefs],
        "interview_date": interview.interview_date,
        "duration_seconds": interview.duration_seconds,
        "audio_file_id": interview.audio_file_id,
        "video_file_id": interview.video_file_id,
        "transcript_file_id": interview.transcript_file_id,
        "file_s3_key": interview.file_s3_key,
        "file_size_bytes": interview.file_size_bytes,
        "file_mime": interview.file_mime,
        "transcript": interview.transcript,
        "notes": interview.notes,
        "status": interview.status,
        "av_status": interview.av_status,
        "av_scanned_at": interview.av_scanned_at,
        "version": interview.version,
        "archived_at": interview.archived_at,
        "purged_at": interview.purged_at,
        "created_at": interview.created_at,
        "created_by": interview.created_by,
        "transcription_provider": interview.transcription_provider,
        "transcription_status": interview.transcription_status,
        "analysis_status": interview.analysis_status,
        "transcription_error": interview.transcription_error,
        "analysis_error": interview.analysis_error,
        "auto_process": interview.auto_process,
        "consent_signed_at": interview.consent_signed_at,
        "consent_template_id": interview.consent_template_id,
        "segments": [
            {
                "id": s.id,
                "interview_id": s.interview_id,
                "speaker": s.speaker,
                "start_sec": s.start_sec,
                "end_sec": s.end_sec,
                "text": s.text,
                "confidence": s.confidence,
            }
            for s in segments
        ],
        "ai_assessments": ai_payload,
        "analysis": _with_normalized_scores(
            _role_filter_analysis(interview.analysis_data, role), scale_max
        ),
    }


# HRP-1085: role words a transcript labels its speakers with live in the
# message catalogs, one list per language (``recruitment.transcript_labels``;
# the ru list ships with the ee catalog only). They map to the roles at
# once - the interviewer is ``speaker_0`` and the candidate ``speaker_1``,
# the convention the speaker-role pass (``speaker_roles``) also writes. A
# transcript is in its own language whatever the tenant's locale, so every
# AI content language counts.
_ROLE_SPEAKERS = (("interviewer", "speaker_0"), ("candidate", "speaker_1"))


@lru_cache(maxsize=1)
def _role_labels() -> dict[str, str]:
    """Lower-cased role word -> speaker id, over every content language."""
    from app.core.i18n import catalog_list
    from app.modules.ai_settings.schemas import ContentLanguage

    return {
        word.lower(): speaker
        for role, speaker in _ROLE_SPEAKERS
        for locale in get_args(ContentLanguage)
        for word in catalog_list(f"recruitment.transcript_labels.{role}", locale)
    }


# ``<label>: <text>``. A label is short (at most four words, 40 chars),
# starts with a letter and does not end a sentence; German gender forms
# ("Interviewer:in") keep their inner colon. An optional leading timecode
# ("[00:01:15]") is skipped so its colons are not read as a label.
_LABELLED_LINE = re.compile(
    r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s+)?"
    r"(?P<label>[^\W\d_][\w .'\u2019*-]{0,39}?(?:[:*_]in)?)\s*:\s*(?P<text>.*)$"
)
_SENTENCE_END = (".", "!", "?", "\u2026", "\u00bb", '"', "\u201d", ")")


def _speaker_label(line: str) -> tuple[str, str] | None:
    """``(label, text)`` when ``line`` opens with a speaker label."""
    match = _LABELLED_LINE.match(line)
    if match is None:
        return None
    label = " ".join(match.group("label").split())
    text = match.group("text").strip()
    if (
        len(label.split()) > 4
        or label.endswith(".")
        # "https://..." is a link, not a speaker called "https".
        or text.startswith("//")
        # "We start at 10:30" is a clock, not a speaker "We start at 10";
        # "Speaker 1: Hi" still is one.
        or (label[-1].isdigit() and text[:1].isdigit())
    ):
        return None
    return label, text


def _parse_speaker_segments(text: str) -> list[dict]:
    """Split a ready-made transcript into speaker segments.

    The one parser behind every text transcript - pasted, uploaded as
    pdf/txt (HRP-202, HRP-385) or edited as a whole (HRP-1085). A line
    opening with ``<label>: `` starts a segment; lines without a label join
    the segment before them.

    Known role words (``_role_labels``) always split. Any other label - a name, "HR manager" - splits only when
    the file as a whole is labelled: at least two different labels, and a
    label opens most of its paragraphs (a paragraph starts after a blank
    line, after a line that ends a sentence, or at a label - so a pdf's
    wrapped lines are not counted as paragraphs of their own). That keeps
    a narrative with the odd "Note:" in one piece. Such labels become
    speakers numbered by first appearance, ``speaker_0`` up (after the two
    role ids when the file also uses role words) - the shape a diarizing
    provider returns.
    """

    lines = [raw.strip() for raw in text.splitlines()]
    parsed = [(_speaker_label(line) if line else None) for line in lines]

    labels: list[str] = []
    paragraph_starts = labelled_lines = 0
    previous = ""
    for line, hit in zip(lines, parsed, strict=True):
        if not line:
            previous = ""
            continue
        if hit is not None:
            labelled_lines += 1
            paragraph_starts += 1
            if hit[0].lower() not in labels:
                labels.append(hit[0].lower())
        elif not previous or previous.endswith(_SENTENCE_END):
            paragraph_starts += 1
        previous = line
    whole_file_labelled = len(labels) >= 2 and labelled_lines * 2 > paragraph_starts

    roles = _role_labels()
    speakers = {label: roles[label] for label in labels if label in roles}
    if whole_file_labelled:
        next_id = 2 if speakers else 0
        for label in labels:
            if label not in speakers:
                speakers[label] = f"speaker_{next_id}"
                next_id += 1

    segments: list[dict] = []
    current_speaker = "speaker_0"
    current_text: list[str] = []

    def flush() -> None:
        if current_text:
            segments.append(
                {"speaker": current_speaker, "text": " ".join(current_text).strip()}
            )
            current_text.clear()

    for line, hit in zip(lines, parsed, strict=True):
        if not line:
            continue
        speaker = speakers.get(hit[0].lower()) if hit is not None else None
        if hit is not None and speaker is not None:
            flush()
            current_speaker = speaker
            if hit[1]:
                current_text.append(hit[1])
        else:
            current_text.append(line)
    flush()
    return segments


def _ordered_interviewers(
    primary: uuid.UUID | None,
    others: list[uuid.UUID] | None,
) -> list[uuid.UUID]:
    """Dedupe the legacy single + HRP-202 multi interviewer payloads.

    Order is stable (primary first) because the first entry becomes
    ``interviews.interviewer_id``, which downstream notifications treat
    as "the" interviewer.
    """

    ordered: list[uuid.UUID] = []
    for uid in [primary, *(others or [])]:
        if uid is None or uid in ordered:
            continue
        ordered.append(uid)
    return ordered


async def _validate_round(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    cv_id: uuid.UUID,
    round_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """HRP-386: a linked round must belong to the same candidate-vacancy.

    Reading the Manager-assessment round table is deliberate — the
    Schedule modal offers exactly the rounds of the current
    candidate-vacancy, so a payload pointing anywhere else is either a
    stale client or a cross-tenant probe.
    """

    if round_id is None:
        return None
    from app.modules.recruitment.manager_assessment_models import AssessmentRound

    row = (
        await db.execute(
            select(AssessmentRound).where(
                AssessmentRound.id == round_id,
                AssessmentRound.tenant_id == tenant_id,
                AssessmentRound.candidate_vacancy_id == cv_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("assessment_round_not_found", status.HTTP_404_NOT_FOUND)
    return row.id


def _format_interview_datetime(
    moment: datetime | None, tz_name: str | None
) -> str | None:
    """HRP-419: ``yyyy-mm-dd hh:mm`` in the interview's own timezone.

    The column is timezone-aware (stored UTC); ``interviews.timezone``
    carries the IANA zone the recruiter scheduled in. Falls back to UTC
    when the zone is missing or unknown so the email never leaks an ISO
    timestamp to the reader.
    """

    if moment is None:
        return None
    aware = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            aware = aware.astimezone(ZoneInfo(tz_name))
        except Exception:  # noqa: BLE001 — unknown zone: keep UTC
            aware = aware.astimezone(UTC)
    else:
        aware = aware.astimezone(UTC)
    # HRP-699: name the zone. Interviewers read these emails from other
    # countries, and a reschedule notice that says "14:00" without saying
    # whose 14:00 is worse than no notice.
    return aware.strftime("%Y-%m-%d %H:%M %Z")


async def _interview_event_payload(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
    interviewer_ids: list[uuid.UUID],
) -> dict:
    """Common context for every interview lifecycle email (HRP-419/699).

    One builder for scheduled / rescheduled / removed / cancelled so the
    four letters name the candidate, the vacancy and the time the same
    way.
    """

    cv_row = (
        await db.execute(
            select(CandidateVacancy)
            .options(
                selectinload(CandidateVacancy.candidate).selectinload(Candidate.person),
                selectinload(CandidateVacancy.vacancy),
            )
            .where(CandidateVacancy.id == interview.candidate_vacancy_id)
        )
    ).scalar_one_or_none()
    candidate_name = None
    vacancy_title = None
    owner_id: uuid.UUID | None = None
    if cv_row:
        if cv_row.candidate:
            # HRP-419: not from ``candidate.person`` - an externally sourced
            # candidate has none, and the email said "None".
            candidate_name = (
                candidate_display_name(cv_row.candidate, fallback="") or None
            )
        if cv_row.vacancy:
            vacancy_title = cv_row.vacancy.title
            owner_id = cv_row.vacancy.owner_id
    return {
        "tenant_id": str(tenant_id),
        "interview_id": str(interview.id),
        "interviewer_id": (
            str(interview.interviewer_id) if interview.interviewer_id else None
        ),
        # HRP-419: the notification goes to the assigned interviewers,
        # not to the vacancy owner / creator. ``owner_id`` stays in the
        # payload for template context only.
        "interviewer_ids": [str(uid) for uid in interviewer_ids],
        "owner_id": str(owner_id) if owner_id else None,
        "candidate_name": candidate_name,
        "vacancy_title": vacancy_title,
        "interview_title": interview.title,
        "interview_date": _format_interview_datetime(
            interview.interview_date, interview.timezone
        ),
        "interview_date_iso": (
            interview.interview_date.isoformat() if interview.interview_date else None
        ),
    }


def _interview_is_upcoming(interview: Interview) -> bool:
    """HRP-699: scheduling emails are only for interviews still ahead."""

    if interview.status != "scheduled" or interview.interview_date is None:
        return False
    moment = interview.interview_date
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment > datetime.now(UTC)


async def create_interview(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    cv_id: uuid.UUID,
    data: InterviewCreate,
) -> dict:
    """Create an interview attached to a candidate-vacancy link.

    HRP-202: accepts the full Schedule modal payload — title, multiple
    interviewers, timezone, planned duration, type. Falls back to the
    legacy minimal R3a payload so existing callers keep working.
    """

    cv = (
        await db.execute(
            select(CandidateVacancy).where(
                CandidateVacancy.id == cv_id,
                CandidateVacancy.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not cv:
        raise AppError("candidate_vacancy_link_not_found", status.HTTP_404_NOT_FOUND)

    round_id = await _validate_round(db, tenant_id, cv_id, data.round_id)

    # HRP-386: Interviewer(s) is an optional field. The creator is NOT
    # silently promoted to interviewer any more — a card created by the
    # bulk-upload flow has to render an em dash there (HRP-387), and the
    # "Interview scheduled" email (HRP-419) goes to the people actually
    # assigned, not to whoever dropped the file.
    interviewer_ids = _ordered_interviewers(data.interviewer_id, data.interviewers)
    primary_interviewer = interviewer_ids[0] if interviewer_ids else None
    if interviewer_ids:
        await refuse_fenced_assignees(
            db, tenant_id, cv.vacancy_id, user_ids=set(interviewer_ids)
        )

    # HRP-202 REDO: inherit the candidate's most recent *signed* consent.
    # ``sign_consent`` only back-fills interviews that existed at signing
    # time; without this, every interview created afterwards (e.g. the
    # bulk-upload flow, one row per file) would demand a fresh signature.
    from app.modules.recruitment.models import ConsentRequest

    signed_consent = (
        await db.execute(
            select(ConsentRequest)
            .where(
                ConsentRequest.candidate_id == cv.candidate_id,
                ConsentRequest.tenant_id == tenant_id,
                ConsentRequest.status == "signed",
            )
            .order_by(ConsentRequest.signed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    interview = Interview(
        tenant_id=tenant_id,
        candidate_vacancy_id=cv_id,
        round_id=round_id,
        title=data.title,
        type=data.type or "undecided",
        timezone=data.timezone,
        duration_minutes=data.duration_minutes,
        interviewer_id=primary_interviewer,
        interview_date=data.interview_date,
        notes=data.notes,
        created_by=user_id,
        status="scheduled",
        transcription_status="pending",
        analysis_status="pending",
        consent_signed_at=signed_consent.signed_at if signed_consent else None,
        consent_template_id=signed_consent.template_id if signed_consent else None,
    )
    db.add(interview)
    await db.flush()

    for uid in interviewer_ids:
        db.add(
            InterviewInterviewer(
                tenant_id=tenant_id,
                interview_id=interview.id,
                user_id=uid,
            )
        )
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])

    await _publish_event(
        "recruitment.interview.scheduled",
        await _interview_event_payload(db, tenant_id, interview, interviewer_ids),
    )
    return await _interview_read(db, interview, role="recruiter")


async def update_interview(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: InterviewUpdate,
    *,
    if_match_version: int | None = None,
) -> dict:
    interview = await _get_interview_with_relations(db, tenant_id, interview_id)

    if if_match_version is not None and interview.version != if_match_version:
        raise AppError(
            "interview_version_conflict",
            status.HTTP_412_PRECONDITION_FAILED,
        )

    # HRP-699: the attendee diff is computed here, on the server, from the
    # state before the write — the client sends a replacement list, not a
    # delta, so "who was added / removed" exists nowhere else.
    ids_before = [link.user_id for link in interview.interviewers]
    date_before = interview.interview_date
    # HRP-971: only who is added - one already there does not block an edit,
    # the legacy single interviewer (no link row) included.
    added = set(_ordered_interviewers(data.interviewer_id, data.interviewers)) - set(
        _ordered_interviewers(interview.interviewer_id, ids_before)
    )
    if added:
        vacancy_id = (
            await db.execute(
                select(CandidateVacancy.vacancy_id).where(
                    CandidateVacancy.id == interview.candidate_vacancy_id
                )
            )
        ).scalar_one()
        await refuse_fenced_assignees(db, tenant_id, vacancy_id, user_ids=added)

    # Every nullable column below is read off ``model_fields_set`` rather
    # than "is not None": an explicit ``null`` is the client clearing the
    # field, and under "is not None" the Edit form's Clear button returned
    # 200 while the old value stayed in the row. ``type`` / ``status`` stay
    # on the is-not-None form — they are NOT NULL with a default, so there
    # is nothing to clear them to.
    if "title" in data.model_fields_set:
        interview.title = data.title
    if data.interviewer_id is not None:
        interview.interviewer_id = data.interviewer_id
    # HRP-386: ``round_id`` is nullable on purpose — an explicit ``null``
    # detaches the interview from its Manager-assessment round.
    if "round_id" in data.model_fields_set:
        interview.round_id = await _validate_round(
            db, tenant_id, interview.candidate_vacancy_id, data.round_id
        )
    if "interview_date" in data.model_fields_set:
        interview.interview_date = data.interview_date
    if data.timezone is not None:
        interview.timezone = data.timezone
    if "duration_minutes" in data.model_fields_set:
        interview.duration_minutes = data.duration_minutes
    if data.type is not None:
        interview.type = data.type
    if data.status is not None:
        interview.status = data.status
    if "notes" in data.model_fields_set:
        interview.notes = data.notes

    if data.interviewers is not None:
        await db.execute(
            delete(InterviewInterviewer).where(
                InterviewInterviewer.interview_id == interview.id
            )
        )
        replacement = _ordered_interviewers(data.interviewer_id, data.interviewers)
        for uid in replacement:
            db.add(
                InterviewInterviewer(
                    tenant_id=tenant_id,
                    interview_id=interview.id,
                    user_id=uid,
                )
            )
        # Keep the legacy single-interviewer column in sync with the list —
        # clearing the list has to clear it too, otherwise the interview
        # page would keep showing a removed interviewer (HRP-387).
        interview.interviewer_id = replacement[0] if replacement else None

    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])
    await _notify_interview_changed(
        db, tenant_id, interview, ids_before=ids_before, date_before=date_before
    )
    return await _interview_read(db, interview, role="recruiter")


async def _notify_interview_changed(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
    *,
    ids_before: list[uuid.UUID],
    date_before: datetime | None,
) -> None:
    """HRP-699: email the attendees an edit actually affected.

    Only for interviews still in ``scheduled`` — an uploaded or archived
    card is history, and nobody needs to be told its metadata was tidied
    up. Each recipient gets exactly one letter: someone added to a
    rescheduled interview is told it is scheduled (that letter already
    carries the new time), not scheduled *and* moved.
    """

    if interview.status != "scheduled":
        return

    ids_after = [link.user_id for link in interview.interviewers]
    before, after = set(ids_before), set(ids_after)
    added = [uid for uid in ids_after if uid not in before]
    removed = [uid for uid in ids_before if uid not in after]
    kept = [uid for uid in ids_after if uid in before]

    def _aware(moment: datetime | None) -> datetime | None:
        if moment is None:
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=UTC)

    date_changed = _aware(date_before) != _aware(interview.interview_date)
    upcoming = _interview_is_upcoming(interview)

    async def _publish(event: str, recipients: list[uuid.UUID]) -> None:
        if not recipients:
            return
        await _publish_event(
            event,
            await _interview_event_payload(db, tenant_id, interview, recipients),
        )

    # Being added is an invitation whether or not a slot is set yet —
    # ``create_interview`` sends it for an undated interview too, and the
    # resolver drops the letter for a date already in the past.
    await _publish("recruitment.interview.scheduled", added)
    if upcoming and date_changed:
        await _publish("recruitment.interview.rescheduled", kept)
    # Losing your slot is worth knowing even for an interview that is no
    # longer in the future — no date guard here.
    await _publish("recruitment.interview.interviewer_removed", removed)


async def list_interviews(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    cv_id: uuid.UUID,
    role: str | None = None,
    *,
    include_archived: bool = False,
) -> list[dict]:
    stmt = (
        select(Interview)
        .options(
            selectinload(Interview.segments),
            selectinload(Interview.interviewers),
        )
        .where(
            Interview.tenant_id == tenant_id,
            Interview.candidate_vacancy_id == cv_id,
        )
        # HRP-386: newest first — a freshly scheduled card has to land at
        # the TOP of the Interviews block, not below a year of history.
        .order_by(Interview.created_at.desc(), Interview.id.desc())
    )
    if not include_archived:
        stmt = stmt.where(Interview.archived_at.is_(None))
    rows = (await db.execute(stmt)).scalars().all()
    scale_max = None
    if any(i.analysis_data for i in rows):
        scale_max = await _active_scale_max(db, tenant_id)
    briefs = await _interviewer_briefs(db, tenant_id, list(rows))
    return [
        _interview_to_read(i, role=role, scale_max=scale_max, briefs=briefs)
        for i in rows
    ]


async def get_interview(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    role: str | None = None,
) -> dict:
    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    ai_rows = (
        (
            await db.execute(
                select(AIAssessment).where(
                    AIAssessment.interview_id == interview_id,
                    AIAssessment.tenant_id == tenant_id,
                )
            )
        )
        .scalars()
        .all()
    )
    return await _interview_read(db, interview, role=role, ai_assessments=list(ai_rows))


async def update_transcript(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: TranscriptUpdate,
) -> dict:
    from app.core.pii_filter import redact_pii

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    interview.transcript = redact_pii(data.transcript)
    # HRP-1085: the page shows the segments, so an edit of a text
    # transcript that left them alone saved and changed nothing on screen.
    # A recording keeps its segments: they carry the provider's timecodes,
    # which free text cannot be re-aligned with; it is edited per segment.
    if not (interview.audio_file_id or interview.video_file_id):
        await _rebuild_text_segments(db, tenant_id, interview, interview.transcript)
        await _reanchor_citations_after_edit(db, tenant_id, interview)
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])
    return await _interview_read(db, interview, role="recruiter")


async def _apply_text_transcript(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
    text: str,
) -> None:
    """Store a ready-made transcript on ``interview`` and rebuild segments.

    Shared by the inline-paste path and by the upload path once a pdf/txt
    file has been extracted (HRP-385) — both end up with an interview the
    analysis stage can consume, so the semantics must not drift.
    ``text`` is expected to be PII-redacted by the caller.
    """

    interview.transcript = text
    interview.type = "text_transcript"
    interview.status = "uploaded"
    interview.transcription_status = "completed"
    # Nothing to scan for a transcript, and nothing to transcribe.
    interview.av_status = "skipped"
    await _rebuild_text_segments(db, tenant_id, interview, text)


async def _rebuild_text_segments(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
    text: str,
) -> None:
    """Replace the interview's segments with ``text`` parsed by speaker.

    Timecodes are estimated from word counts: a text transcript has no
    recording to take them from.
    """

    await db.execute(
        delete(InterviewSegment).where(
            InterviewSegment.interview_id == interview.id,
            InterviewSegment.tenant_id == tenant_id,
        )
    )

    cursor = 0.0
    for parsed in _parse_speaker_segments(text):
        segment_text = parsed["text"]
        if not segment_text:
            continue
        approx_seconds = max(1.0, len(segment_text.split()) / 2.5)
        db.add(
            InterviewSegment(
                tenant_id=tenant_id,
                interview_id=interview.id,
                speaker=parsed["speaker"],
                start_sec=cursor,
                end_sec=cursor + approx_seconds,
                text=segment_text,
            )
        )
        cursor += approx_seconds


async def _reanchor_citations_after_edit(
    db: AsyncSession, tenant_id: uuid.UUID, interview: Interview
) -> None:
    """Re-point this interview's saved citations at its rebuilt segments.

    HRP-1085: the analysis, its AI rows and its runs name segment ids the
    rebuild just replaced; see ``reanchor_citations_after_edit``.
    """
    from copy import deepcopy

    from app.modules.recruitment.prompts_interview import (
        reanchor_citations_after_edit,
    )

    await db.flush()
    segments = [
        {"id": s.id, "start_sec": s.start_sec, "end_sec": s.end_sec, "text": s.text}
        for s in (
            await db.execute(
                select(InterviewSegment)
                .where(
                    InterviewSegment.interview_id == interview.id,
                    InterviewSegment.tenant_id == tenant_id,
                )
                .order_by(InterviewSegment.start_sec.asc())
            )
        ).scalars()
    ]

    def reanchored(analysis: dict) -> dict:
        copy = deepcopy(analysis)
        reanchor_citations_after_edit(copy, segments, interview.transcript)
        return copy

    if interview.analysis_data:
        interview.analysis_data = reanchored(interview.analysis_data)
    for row in (
        await db.execute(
            select(AIAssessment).where(
                AIAssessment.interview_id == interview.id,
                AIAssessment.tenant_id == tenant_id,
            )
        )
    ).scalars():
        holder = reanchored({"competence_assessments": [{"citations": row.citations}]})
        row.citations = holder["competence_assessments"][0]["citations"]
    for run in (
        await db.execute(
            select(AIAnalysisRun).where(
                AIAnalysisRun.interview_id == interview.id,
                AIAnalysisRun.tenant_id == tenant_id,
            )
        )
    ).scalars():
        if run.analysis_data:
            run.analysis_data = reanchored(run.analysis_data)


async def paste_text_transcript(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: TextTranscriptRequest,
) -> dict:
    """HRP-202: inline-paste a text transcript.

    Skips S3 entirely, stores the redacted text on the interview row,
    parses ``Interviewer:`` / ``Candidate:`` prefixes into
    ``InterviewSegment`` rows so the AI analysis stage gets structured
    input, and flips the interview into ``uploaded`` so the rest of the
    UI treats it the same way as a freshly-uploaded media file.
    """

    from app.core.pii_filter import redact_pii

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if interview.archived_at is not None:
        raise AppError("interview_archived", status.HTTP_409_CONFLICT)
    await consent_service.require_interview_consent(db, tenant_id, interview)

    await _apply_text_transcript(db, tenant_id, interview, redact_pii(data.text))

    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])
    return await _interview_read(db, interview, role="recruiter")


async def update_segment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    segment_id: uuid.UUID,
    data: InterviewSegmentUpdate,
) -> dict:
    from app.core.pii_filter import redact_pii

    segment = (
        await db.execute(
            select(InterviewSegment).where(
                InterviewSegment.id == segment_id,
                InterviewSegment.tenant_id == tenant_id,
                InterviewSegment.interview_id == interview_id,
            )
        )
    ).scalar_one_or_none()
    if not segment:
        raise AppError("interview_segment_not_found", status.HTTP_404_NOT_FOUND)

    if data.speaker is not None:
        segment.speaker = data.speaker
    if data.text is not None:
        segment.text = redact_pii(data.text)
    if data.start_sec is not None:
        segment.start_sec = data.start_sec
    if data.end_sec is not None:
        segment.end_sec = data.end_sec
    await db.commit()
    return {
        "id": segment.id,
        "interview_id": segment.interview_id,
        "speaker": segment.speaker,
        "start_sec": segment.start_sec,
        "end_sec": segment.end_sec,
        "text": segment.text,
        "confidence": segment.confidence,
    }


# ---------------------------------------------------------------------------
# Chunked upload (HRP-202: S3 multipart + TUS-style upload sessions)
# ---------------------------------------------------------------------------


def _interview_storage_key(tenant_id: uuid.UUID, interview_id: uuid.UUID) -> str:
    """Deterministic, tenant-prefixed S3 key for an interview's media.

    Each interview has at most one media file at a time. The
    ``<tenant>/…`` prefix is what enforces tenant isolation at the
    object-storage layer; never drop it.
    """

    return f"{tenant_id}/interviews/{interview_id}/upload"


def _upload_cost_action(kind: str) -> str:
    """The action whose price a finished upload of ``kind`` is charged at.

    A pdf/txt transcript costs the same as pasting the text by hand
    (HRP-312 REDO), so holding the media price for one would refuse a
    tenant that can comfortably afford what it is actually doing. Pinned to
    the charge by ``test_billing_hrp547_upload_reserve``.
    """
    return (
        "recruitment.update_transcript"
        if kind == "text_transcript"
        else "recruitment.upload_interview"
    )


async def _has_active_upload_session(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
) -> bool:
    """Is any upload still running against this interview?

    The credit hold covers the interview, so retiring one session must not
    disarm a transfer that is still in flight (HRP-547 review). Call after
    flushing the status change of the session being retired.
    """
    return (
        await db.execute(
            select(UploadSession.id)
            .where(
                UploadSession.tenant_id == tenant_id,
                UploadSession.interview_id == interview_id,
                UploadSession.status == "active",
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None


async def init_interview_upload(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: InitUploadRequest,
    *,
    user_id: uuid.UUID | None = None,
) -> dict:
    """Create an S3 multipart upload and durable ``UploadSession`` row.

    The session row makes the upload resumable across page reloads and
    gives the orphan-cleanup task something concrete to abort against.
    """

    from app.core.s3 import DEFAULT_PART_SIZE, init_multipart_upload
    from app.modules.demo.utils import is_demo_tenant

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if interview.archived_at is not None:
        raise AppError("interview_archived", status.HTTP_409_CONFLICT)
    await consent_service.require_interview_consent(db, tenant_id, interview)
    is_demo = await is_demo_tenant(db, tenant_id)
    _validate_upload_payload(
        data.mime_type, data.size_bytes, data.kind, is_demo=is_demo
    )

    # HRP-312: the upload is charged on completion, so a failed transfer
    # costs nothing. HRP-547: an up-front balance check was not enough —
    # it forgot immediately, so anything the tenant did during a transfer
    # that can take minutes could spend the credits the upload was counting
    # on, and the 402 arrived only after 500 MB had moved. The reserve is
    # that check plus a hold for the life of the session: it raises the
    # same 402/429 here, before any S3 multipart is opened, and keeps the
    # amount off-limits to every other action until the upload finishes,
    # is aborted, or expires. No-op in community builds.
    #
    # Nothing is committed yet: the hold lands in the same transaction as
    # the upload session below, so a start that fails leaves none behind.
    #
    # The amount is the one this upload will actually be charged: a pasted
    # pdf/txt transcript is priced as a transcript, not as a recording, and
    # holding the media price for it would refuse a demo tenant that can
    # comfortably afford what it is doing (review fix).
    #
    # Two steps: a lock-free precheck up front keeps the 402/429 before any
    # S3 multipart is opened, while the reserve itself — which takes the
    # per-tenant advisory lock — runs after the S3/Redis calls, right next
    # to the session insert and commit. Holding that lock across a
    # synchronous boto3 init would serialise every other upload init of the
    # tenant behind S3 latency (review fix). ``reserved_entity`` excludes
    # this interview's own hold so a retried init is not turned away by it;
    # the reserve re-checks the increment strictly under the lock.
    upload_cost = await billing_hooks.resolve_cost(
        db, tenant_id, _upload_cost_action(data.kind)
    )
    await billing_hooks.precheck_action(
        db,
        tenant_id,
        "recruitment.upload_interview",
        amount_override=upload_cost,
        reserved_entity=("interview", interview_id),
    )

    key = _interview_storage_key(tenant_id, interview_id)
    upload_id = init_multipart_upload(key, data.mime_type)
    if not upload_id:
        raise AppError(
            "object_storage_not_configured",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    # Debit the demo quota AFTER S3 init succeeds — otherwise a transient
    # S3 503 would burn a slot for an upload that never happened.
    if is_demo:
        await _enforce_demo_upload_quota(tenant_id)

    # The orphan sweep may be retiring an older upload of this interview right
    # now, its hold included. It works under this row's lock, so take the lock
    # before the hold: the reserve and the status below then see its result.
    await db.refresh(interview, attribute_names=["status"], with_for_update=True)

    await billing_hooks.reserve_action(
        db,
        tenant_id,
        user_id,
        "recruitment.upload_interview",
        entity_type="interview",
        entity_id=interview_id,
        ttl=UPLOAD_SESSION_TTL,
        amount_override=upload_cost,
    )

    part_size = DEFAULT_PART_SIZE
    total_parts = max(1, (data.size_bytes + part_size - 1) // part_size)

    session = UploadSession(
        tenant_id=tenant_id,
        interview_id=interview_id,
        filename=data.filename,
        mime_type=data.mime_type,
        kind=data.kind,
        total_size=data.size_bytes,
        uploaded_bytes=0,
        part_size=part_size,
        s3_upload_id=upload_id,
        s3_key=key,
        s3_parts=[],
        status="active",
        expires_at=datetime.now(UTC) + UPLOAD_SESSION_TTL,
        created_by=user_id,
    )
    db.add(session)

    if interview.status in ("scheduled", "upload_failed"):
        interview.status = "uploading"

    await db.commit()
    await db.refresh(session)

    return {
        "upload_id": upload_id,
        "session_id": session.id,
        "path": key,
        "part_size": part_size,
        "total_parts": int(total_parts),
    }


async def _get_active_session(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    upload_id: str,
) -> UploadSession | None:
    return (
        await db.execute(
            select(UploadSession).where(
                UploadSession.tenant_id == tenant_id,
                UploadSession.interview_id == interview_id,
                UploadSession.s3_upload_id == upload_id,
                UploadSession.status == "active",
            )
        )
    ).scalar_one_or_none()


async def get_upload_session_head(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    upload_id: str,
) -> dict:
    """TUS-style HEAD: return the offset for an in-flight upload."""

    await _get_interview_with_relations(db, tenant_id, interview_id)
    session = await _get_active_session(db, tenant_id, interview_id, upload_id)
    if not session:
        raise AppError("upload_session_not_found", status.HTTP_404_NOT_FOUND)
    return {
        "upload_offset": session.uploaded_bytes,
        "upload_length": session.total_size,
        "status": session.status,
        "parts": session.s3_parts,
        "expires_at": session.expires_at,
    }


async def ack_uploaded_chunk(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    upload_id: str,
    ack: UploadChunkAck,
) -> dict:
    """TUS-style PATCH companion: record one uploaded chunk.

    The bytes are PUT directly to S3 via the pre-signed URL returned by
    ``get_upload_part_url``; this endpoint just persists what landed so
    the next HEAD returns the correct offset and the cleanup task can
    tell active sessions from orphans.
    """

    await _get_interview_with_relations(db, tenant_id, interview_id)
    await ensure_vacancy_unlocked(
        db, tenant_id, "interviews", interview_id=interview_id
    )
    session = await _get_active_session(db, tenant_id, interview_id, upload_id)
    if not session:
        raise AppError("upload_session_not_found", status.HTTP_404_NOT_FOUND)
    if session.expires_at <= datetime.now(UTC):
        session.status = "expired"
        await db.commit()
        raise AppError("upload_session_expired", status.HTTP_410_GONE)

    parts: list[dict] = list(session.s3_parts or [])
    parts = [p for p in parts if p.get("part_number") != ack.part_number]
    parts.append(
        {
            "part_number": ack.part_number,
            "etag": ack.etag,
            "size": ack.size,
        }
    )
    parts.sort(key=lambda p: p.get("part_number", 0))
    session.s3_parts = parts
    session.uploaded_bytes = sum(int(p.get("size", 0)) for p in parts)
    await db.commit()
    return {
        "upload_offset": session.uploaded_bytes,
        "upload_length": session.total_size,
        "part_number": ack.part_number,
    }


async def get_upload_part_url(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: PartUrlRequest,
) -> dict:
    """Sign a presigned URL for one part of an in-flight multipart upload."""

    from app.core.s3 import get_part_presigned_url

    await _get_interview_with_relations(db, tenant_id, interview_id)
    await ensure_vacancy_unlocked(
        db, tenant_id, "interviews", interview_id=interview_id
    )

    key = _interview_storage_key(tenant_id, interview_id)
    url = get_part_presigned_url(key, data.upload_id, data.part_number)
    if not url:
        raise AppError(
            "object_storage_not_configured",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    return {
        "part_number": data.part_number,
        "url": url,
        "expires_in": 3600,
    }


async def complete_interview_upload(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: CompleteUploadRequest,
    *,
    filename: str = "interview.bin",
    mime_type: str = "application/octet-stream",
    kind: str = "audio",
) -> dict:
    """Finalize an S3 multipart upload and attach the file to the interview."""

    from app.core.s3 import complete_multipart_upload, head_object
    from app.modules.demo.utils import is_demo_tenant
    await ensure_vacancy_unlocked(
        db, tenant_id, "interviews", interview_id=interview_id
    )

    if kind not in {"audio", "video", "text_transcript"}:
        raise AppError("invalid_upload_kind", status.HTTP_422_UNPROCESSABLE_ENTITY)

    # HRP-253 (D5): re-enforce the demo whitelist on complete — the init
    # gate alone is bypassable because S3 doesn't validate body-vs-mime
    # and the caller picks ``kind`` here independently from init.
    if await is_demo_tenant(db, tenant_id) and kind != "text_transcript":
        raise AppError(
            "media_upload_not_allowed_for_account",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )

    locked = await db.execute(
        select(Interview)
        .where(
            Interview.id == interview_id,
            Interview.tenant_id == tenant_id,
        )
        .with_for_update()
    )
    interview = locked.scalar_one_or_none()
    if not interview:
        raise AppError("interview_not_found", status.HTTP_404_NOT_FOUND)
    if interview.archived_at is not None:
        raise AppError("interview_archived", status.HTTP_409_CONFLICT)
    await consent_service.require_interview_consent(db, tenant_id, interview)

    key = _interview_storage_key(tenant_id, interview_id)
    parts_payload = [{"PartNumber": p.part_number, "ETag": p.etag} for p in data.parts]
    location = complete_multipart_upload(key, data.upload_id, parts_payload)
    if not location:
        raise AppError(
            "object_storage_not_configured",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    head = head_object(key) or {}
    size = int(head.get("ContentLength") or 0)

    # HRP-385: ``kind`` is supplied independently on init and on complete.
    # Widening the contract to transcripts made that mismatch matter: an
    # upload opened as audio (500 MB ceiling) could be finalised as a
    # transcript, which is capped at 10 MB. Pin the finalise to the kind
    # the session was opened with, and re-check the real object size —
    # S3 does not enforce the ceiling we promised at init.
    session = await _get_active_session(db, tenant_id, interview_id, data.upload_id)
    if session is not None and session.kind != kind:
        raise AppError(
            "upload_kind_mismatch",
            status.HTTP_409_CONFLICT,
        )
    kind_limit = (
        _TRANSCRIPT_MAX_BYTES if kind == "text_transcript" else _MEDIA_MAX_BYTES
    )
    if size > kind_limit:
        raise AppError(
            "file_exceeds_size_limit",
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            max_mb=kind_limit // (1024 * 1024),
        )

    # HRP-276 / M8: re-validate size on complete for demo tenants.
    # init_interview_upload already enforces a per-part / total cap,
    # but S3 doesn't refuse parts that exceed it — the abuser can
    # finish a multipart upload above ``demo_max_upload_mb`` and the
    # init guard alone wouldn't catch it. Re-check here, delete the
    # now-finalized object so the blob isn't durably stored, and
    # raise 413. (``abort_multipart_upload`` is a no-op once the
    # upload has been completed — review found this on first pass —
    # so we issue an explicit ``delete_object`` instead.)
    if await is_demo_tenant(db, tenant_id):
        from app.config import settings
        from app.core.s3 import delete_file

        cap_bytes = settings.demo_max_upload_mb * 1024 * 1024
        if cap_bytes > 0 and size > cap_bytes:
            try:
                delete_file(key)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "demo: oversize cleanup delete_file failed for %s", key
                )
            raise AppError(
                "upload_exceeds_account_size_limit",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

    file_record = File(
        tenant_id=tenant_id,
        name=key.rsplit("/", 1)[-1],
        original_name=filename,
        path=key,
        size=size,
        mime_type=mime_type,
        uploaded_by=user_id,
        entity_type="interview",
        entity_id=interview_id,
    )
    db.add(file_record)
    await db.flush()

    if kind == "video":
        interview.video_file_id = file_record.id
    elif kind == "text_transcript":
        interview.transcript_file_id = file_record.id
    else:
        interview.audio_file_id = file_record.id
    interview.file_s3_key = key
    interview.file_size_bytes = size
    interview.file_mime = mime_type
    interview.type = kind if kind in {"audio", "video"} else "text_transcript"
    interview.status = "uploaded"
    interview.av_status = "pending"
    interview.transcription_status = "pending"
    interview.analysis_status = "pending"
    interview.auto_process = bool(data.auto_process)

    # HRP-385: an uploaded pdf/txt transcript has to reach the same state
    # as a pasted one, otherwise the file attaches but every follow-up
    # action refuses it ("Transcribe" wants audio/video, "Analyze" wants a
    # finished transcription) and the upload is a dead end. Extraction is
    # best-effort: a scanned/image-only PDF still uploads and stays
    # visible in the viewer, it just has no text to analyse.
    if kind == "text_transcript":
        import asyncio

        from app.core.pii_filter import redact_pii
        from app.core.s3 import download_bytes
        from app.modules.ai.file_parsing import parse_file

        try:
            raw = await asyncio.to_thread(download_bytes, key)
            extracted = (
                await asyncio.to_thread(parse_file, filename, raw) if raw else ""
            )
        except Exception:  # noqa: BLE001 — never fail a finished upload
            logger.exception(
                "transcript text extraction failed for interview %s", interview_id
            )
            extracted = ""
        if extracted.strip():
            await _apply_text_transcript(
                db, tenant_id, interview, redact_pii(extracted)
            )
            interview.transcript_file_id = file_record.id
            interview.file_s3_key = key
            interview.file_size_bytes = size
            interview.file_mime = mime_type
            # Unlike the paste path there IS a file here, and the AV task
            # below really does scan it (a malicious PDF must still be
            # caught) — leave the verdict pending for it to fill in.
            interview.av_status = "pending"
        # HRP-1031: a ready transcript has nothing to transcribe, so with
        # the box ticked the AV task hands it straight to analysis; one
        # with no extractable text has nothing to analyse either.
        interview.auto_process = (
            interview.auto_process and interview.transcription_status == "completed"
        )

    # Mark the persistent upload-session as completed so the orphan-
    # cleanup task knows not to touch the now-finalized object.
    if session:
        session.status = "completed"

    # HRP-547: the hold is NOT released here. The charge for this upload
    # lands after this function returns, and releasing before it would
    # commit the earmark away while the credits are still needed — the
    # billing wrapper settles the hold in the same transaction as the
    # deduction instead (ee/billing.py, RESERVED_ENTITIES).

    # Probe duration so per-minute transcribe billing has an accurate
    # amount when the recruiter later clicks "Transcribe".
    if kind in {"audio", "video"}:
        import asyncio

        from app.modules.recruitment.media_duration import probe_s3_audio_duration

        probed = await asyncio.to_thread(probe_s3_audio_duration, key)
        if probed is not None and probed > 0:
            interview.duration_seconds = int(round(probed))

    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])

    # Best-effort AV-scan handoff. The Celery task is pluggable
    # (ClamAV stub by default) and the synchronous result of the .delay
    # call is not awaited.
    try:
        from app.modules.recruitment.tasks import scan_interview_media_task

        scan_interview_media_task.delay(str(interview_id), str(tenant_id))
    except Exception:
        logger.exception("Failed to enqueue AV scan for interview %s", interview_id)

    # HRP-202 REDO: auto-processing does NOT start here. Transcription is
    # chained from ``scan_interview_media_task`` once the AV verdict is
    # clean/skipped — starting it on upload-complete would race the malware
    # scan and could hand an infected recording to the ASR provider. The
    # persisted ``auto_process`` flag is the signal the AV task reads.

    return await _interview_read(db, interview, role="recruiter")


async def get_interview_media_url(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    role: str | None = None,
    *,
    allow_invited_evaluator_playback: bool = False,
    download: bool = False,
) -> dict:
    """Issue a short-lived presigned GET URL for the interview's media.

    Audio takes precedence over video. For ``invited_evaluator`` the URL
    is only emitted when the tenant has enabled invited-evaluator
    playback — and even then, the TTL stays at 5 minutes so a leaked URL
    has narrow blast radius. Download (long-lived) is never issued:
    ``download=True`` (HRP-980) signs the same 5-minute link to save the
    file under its own name, fresh on every click.
    """

    from app.core.s3 import get_presigned_url
    from app.modules.recruitment.candidate_service import _attachment_disposition
    from app.modules.storage.models import File as FileModel

    role_norm = (role or "").lower()
    if role_norm == "invited_evaluator" and not allow_invited_evaluator_playback:
        raise AppError(
            "invited_evaluator_playback_disabled",
            status.HTTP_403_FORBIDDEN,
        )

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    file_id = (
        interview.audio_file_id
        or interview.video_file_id
        or interview.transcript_file_id
    )
    if file_id is None:
        raise AppError("interview_has_no_media_file", status.HTTP_404_NOT_FOUND)

    file_record = (
        await db.execute(
            select(FileModel).where(
                FileModel.id == file_id,
                FileModel.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if not file_record:
        raise AppError("interview_media_file_not_found", status.HTTP_404_NOT_FOUND)

    url = get_presigned_url(
        file_record.path,
        expires_in=_SIGNED_URL_TTL,
        content_disposition=_attachment_disposition(
            file_record.original_name or file_record.name
        )
        if download
        else None,
    )
    if not url:
        raise AppError(
            "object_storage_not_configured",
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if interview.audio_file_id == file_id:
        kind = "audio"
    elif interview.video_file_id == file_id:
        kind = "video"
    else:
        kind = "text_transcript"
    return {
        "url": url,
        "expires_in": _SIGNED_URL_TTL,
        "kind": kind,
        "mime_type": file_record.mime_type,
        "filename": file_record.original_name,
    }


async def abort_interview_upload(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: AbortUploadRequest,
) -> dict:
    from app.core.s3 import abort_multipart_upload

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    key = _interview_storage_key(tenant_id, interview_id)
    abort_multipart_upload(key, data.upload_id)

    session = await _get_active_session(db, tenant_id, interview_id, data.upload_id)
    if session:
        session.status = "aborted"
    if interview.status == "uploading":
        interview.status = "upload_failed"
    # HRP-547: the upload is off — give the credits back to the balance.
    # This is the path a cancelled or failed transfer takes (the client
    # aborts in its error handler), so it is the one that has to free the
    # hold promptly rather than waiting for the TTL. Only when nothing else
    # is uploading to this interview, though: the hold covers the interview,
    # and aborting a stale session must not disarm a live one (review fix).
    #
    # Only after retiring a session that really was active, too: an abort
    # naming a finished session (a client race with complete) must not
    # release the hold the pending charge is about to settle — between the
    # service committing ``completed`` and the billing wrapper consuming,
    # the hold is the only thing keeping those credits earmarked (review
    # fix). A hold with no session at all is the cleanup sweep's job.
    await db.flush()
    if session and not await _has_active_upload_session(db, tenant_id, interview_id):
        await billing_hooks.release_action(
            db, tenant_id, entity_type="interview", entity_id=interview_id
        )
    await db.commit()
    if session is None:
        # An upload the sweep has dropped fails in the browser with a bare
        # storage error and ends up here: say that it expired.
        expired = await db.scalar(
            select(UploadSession.id)
            .where(
                UploadSession.tenant_id == tenant_id,
                UploadSession.interview_id == interview_id,
                UploadSession.s3_upload_id == data.upload_id,
                UploadSession.status == "expired",
            )
            .limit(1)
        )
        if expired is not None:
            return {"status": "expired"}
    return {"status": "aborted"}


async def replace_interview_file(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
) -> dict:
    """Detach the current media file so a new one can be uploaded.

    Drops the old transcript, segments and AI analysis because they are
    now stale — the UI shows a confirmation step before calling this.
    """

    from app.core.s3 import delete_file

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if interview.archived_at is not None:
        raise AppError("interview_archived", status.HTTP_409_CONFLICT)
    old_key = interview.file_s3_key

    interview.audio_file_id = None
    interview.video_file_id = None
    interview.transcript_file_id = None
    interview.file_s3_key = None
    interview.file_size_bytes = None
    interview.file_mime = None
    interview.transcript = None
    interview.av_status = "pending"
    interview.av_scanned_at = None
    interview.status = "scheduled"
    interview.transcription_status = "pending"
    interview.analysis_status = "pending"
    interview.analysis_data = None
    interview.duration_seconds = None
    # HRP-202 REDO: auto-processing was a per-upload decision; the next
    # upload makes its own.
    interview.auto_process = False

    await db.execute(
        delete(InterviewSegment).where(
            InterviewSegment.interview_id == interview.id,
            InterviewSegment.tenant_id == tenant_id,
        )
    )
    await db.execute(
        delete(AIAssessment).where(
            AIAssessment.interview_id == interview.id,
            AIAssessment.tenant_id == tenant_id,
        )
    )
    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])

    if old_key:
        # Best-effort — if the bucket is misconfigured we still let the
        # recruiter proceed with a fresh upload, the object becomes an
        # orphan that lifecycle policies sweep.
        try:
            delete_file(old_key)
        except Exception:
            logger.exception("Failed to delete old interview media %s", old_key)

    return await _interview_read(db, interview, role="recruiter")


async def archive_interview(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    interview_id: uuid.UUID,
    data: InterviewArchiveRequest | None = None,
) -> dict:
    """Soft-delete an interview (HRP-202, HRP-418).

    Besides the ``archived_at`` stamp the archive detaches the interview
    from its Manager-assessment round and flags the AI scores it produced
    as ``source_archived``. The scores themselves stay — a round that has
    already consumed them keeps its historical record; the flag is what
    tells consumers the source recording is no longer in the active list.
    """

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if interview.archived_at is not None:
        return await _interview_read(db, interview, role="recruiter")
    # HRP-699: archiving a scheduled interview cancels it — capture the
    # attendees before the status flips, they are the ones to tell.
    cancelled_for = (
        [link.user_id for link in interview.interviewers]
        if interview.status == "scheduled"
        else []
    )
    interview.archived_at = datetime.now(UTC)
    interview.archived_by = user_id
    interview.status = "archived"
    interview.round_id = None
    await db.execute(
        update(AIAssessment)
        .where(
            AIAssessment.interview_id == interview.id,
            AIAssessment.tenant_id == tenant_id,
        )
        .values(source_archived=True)
    )
    if data and data.reason:
        note_prefix = "[Archived] "
        interview.notes = f"{note_prefix}{data.reason}\n{interview.notes or ''}".strip()
    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])
    if cancelled_for:
        await _publish_event(
            "recruitment.interview.cancelled",
            await _interview_event_payload(db, tenant_id, interview, cancelled_for),
        )
    return await _interview_read(db, interview, role="recruiter")


async def restore_interview(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    interview_id: uuid.UUID,
) -> dict:
    """Restore an archived interview, if still within the retention window."""

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if interview.archived_at is None:
        return await _interview_read(db, interview, role="recruiter")

    retention_cutoff = datetime.now(UTC) - timedelta(
        days=ARCHIVE_RETENTION_DAYS
    )
    archived_at = interview.archived_at
    if archived_at.tzinfo is None:
        archived_at = archived_at.replace(tzinfo=UTC)
    if archived_at < retention_cutoff:
        raise AppError("interview_retention_window_passed", status.HTTP_410_GONE)

    interview.archived_at = None
    interview.archived_by = None
    # Mirror of ``archive_interview``: the AI scores point at a live
    # recording again. The round link is NOT restored — it was cleared on
    # archive and re-linking is an explicit editorial decision.
    await db.execute(
        update(AIAssessment)
        .where(
            AIAssessment.interview_id == interview.id,
            AIAssessment.tenant_id == tenant_id,
        )
        .values(source_archived=False)
    )
    interview.status = (
        "uploaded"
        if (interview.audio_file_id or interview.video_file_id or interview.transcript)
        else "scheduled"
    )
    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])
    return await _interview_read(db, interview, role="recruiter")


async def purge_expired_archived_interviews(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """HRP-418: drop media of interviews archived past the restore window.

    The row and every piece of metadata survive — the audit trail must
    still show that the interview existed and who archived it. Only the
    object-storage blob and the file pointers go, which is also what makes
    the interview unrestorable (``restore_interview`` refuses past the
    same window). Idempotent via ``purged_at``.

    Returns the number of interviews purged so the caller can emit a
    metric.
    """

    from app.core.s3 import delete_file

    cutoff = (now or datetime.now(UTC)) - timedelta(
        days=ARCHIVE_RETENTION_DAYS
    )
    rows = (
        (
            await db.execute(
                select(Interview).where(
                    Interview.archived_at.is_not(None),
                    Interview.archived_at < cutoff,
                    Interview.purged_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )

    purged = 0
    orphaned_file_ids: set[uuid.UUID] = set()
    for interview in rows:
        if interview.file_s3_key:
            try:
                delete_file(interview.file_s3_key)
            except Exception:  # noqa: BLE001 — best effort, retried next run
                logger.exception(
                    "Failed to purge archived interview media %s",
                    interview.file_s3_key,
                )
                continue
        orphaned_file_ids.update(
            fid
            for fid in (
                interview.audio_file_id,
                interview.video_file_id,
                interview.transcript_file_id,
            )
            if fid is not None
        )
        interview.audio_file_id = None
        interview.video_file_id = None
        interview.transcript_file_id = None
        interview.file_s3_key = None
        interview.purged_at = datetime.now(UTC)
        purged += 1
    if purged:
        if orphaned_file_ids:
            # The blob is gone, so the ``files`` rows written when the
            # upload completed now point at nothing. Leaving them behind
            # makes every storage listing and size report count media that
            # no longer exists. Flush the nulled FKs first so the DELETE
            # is not fighting them inside one statement batch.
            await db.flush()
            await db.execute(delete(File).where(File.id.in_(orphaned_file_ids)))
        await db.commit()
    return purged


async def list_interviewer_options(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    cv_id: uuid.UUID | None = None,
    interview_id: uuid.UUID | None = None,
) -> list[dict]:
    """HRP-386: active tenant users offered in the Interviewer(s) picker.

    Deliberately wider than ``list_hiring_manager_options`` — anyone in
    the tenant can sit in an interview, including engineers without an
    admin-tier role. For a candidacy (``cv_id``) it leaves out whoever the
    fence keeps off its vacancy (HRP-971) - but only as someone to add:
    the interviewers already on ``interview_id`` (an interview of that
    candidacy) stay listed, so editing it shows them ticked (HRP-1015).
    """

    rows = (
        (
            await db.execute(
                select(User)
                .where(
                    User.tenant_id == tenant_id,
                    User.is_active.is_(True),
                )
                .order_by(User.first_name, User.last_name)
            )
        )
        .scalars()
        .all()
    )
    fenced: set[uuid.UUID] = set()
    if cv_id is not None:
        vacancy_id = await db.scalar(
            select(CandidateVacancy.vacancy_id).where(
                CandidateVacancy.id == cv_id, CandidateVacancy.tenant_id == tenant_id
            )
        )
        if vacancy_id is not None:
            fenced = {u.id for u in await fenced_users(db, tenant_id, vacancy_id)}
    if fenced and interview_id is not None:
        interview = await db.scalar(
            select(Interview)
            .options(selectinload(Interview.interviewers))
            .where(
                Interview.id == interview_id,
                Interview.tenant_id == tenant_id,
                Interview.candidate_vacancy_id == cv_id,
            )
        )
        if interview is not None:
            fenced -= set(_interviewer_ids(interview))
    return [
        {
            "id": row.id,
            "full_name": f"{row.first_name} {row.last_name}".strip() or row.email,
            "email": row.email,
        }
        for row in rows
        if row.id not in fenced
    ]


# ---------------------------------------------------------------------------
# Antivirus stub (pluggable per-tenant)
# ---------------------------------------------------------------------------


async def record_av_scan_result(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    *,
    verdict: str,
) -> dict:
    """Persist the antivirus verdict on the interview row.

    ``verdict`` is one of ``clean`` / ``infected`` / ``skipped`` /
    ``error``. ``infected`` deletes the S3 object and flips the
    interview into ``upload_failed`` so the recruiter sees the failure
    in the list view.
    """

    from app.core.s3 import delete_file

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    interview.av_status = verdict
    interview.av_scanned_at = datetime.now(UTC)
    if verdict == "infected":
        if interview.file_s3_key:
            try:
                delete_file(interview.file_s3_key)
            except Exception:
                logger.exception(
                    "Failed to delete infected file %s", interview.file_s3_key
                )
        interview.audio_file_id = None
        interview.video_file_id = None
        interview.transcript_file_id = None
        interview.file_s3_key = None
        interview.status = "upload_failed"
    interview.version = (interview.version or 1) + 1
    await db.commit()
    await db.refresh(interview, attribute_names=["segments", "interviewers"])
    return await _interview_read(db, interview, role="recruiter")


# ---------------------------------------------------------------------------
# Orphan-session cleanup (HRP-202)
# ---------------------------------------------------------------------------


# One hourly run aborts at most this many uploads; the rest wait for the next.
_ORPHAN_SWEEP_LIMIT = 200
# Nor does it start another storage call past this many seconds: a storage
# that hangs costs minutes a call and would hold a worker slot into the next
# hourly run.
_ORPHAN_SWEEP_SECONDS = 600


async def cleanup_orphan_upload_sessions(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Retire upload sessions whose TTL has elapsed, oldest first.

    Called hourly by ``cleanup_orphan_upload_sessions_task``. Aborts the S3
    multipart, marks the session ``expired`` and, where nothing else is
    uploading to the interview, frees its credit hold and moves it from
    ``uploading`` to ``upload_failed``. Returns the number of sessions
    retired.
    """

    from app.core.s3 import abort_multipart_upload

    cutoff = now or datetime.now(UTC)
    batch = (
        await db.execute(
            select(
                UploadSession.id,
                UploadSession.interview_id,
                UploadSession.s3_key,
                UploadSession.s3_upload_id,
            )
            .where(
                UploadSession.status == "active",
                UploadSession.expires_at <= cutoff,
            )
            .order_by(UploadSession.expires_at)
            .limit(_ORPHAN_SWEEP_LIMIT)
        )
    ).all()
    # No transaction across the storage calls: a slow storage would outlast
    # ``idle_in_transaction_session_timeout``, lose the connection and leave
    # the same batch first in line for every later run.
    await db.commit()

    started = time.monotonic()
    for done, row in enumerate(batch):
        if done and time.monotonic() - started >= _ORPHAN_SWEEP_SECONDS:
            logger.warning("Orphan upload sweep out of time after %d aborts", done)
            batch = batch[:done]
            break
        # A refused abort still retires the session, for the same reason.
        try:
            abort_multipart_upload(row.s3_key, row.s3_upload_id)
        except Exception:
            logger.exception("Failed to abort orphan upload session %s", row.id)

    # The client may have finished or restarted the upload meanwhile, so
    # everything below goes by what the database says now. The interview is
    # locked before its sessions, the order ``complete_interview_upload``
    # takes; one that is busy right now is left for the next run.
    locked = (
        (
            await db.execute(
                select(Interview.id)
                .where(Interview.id.in_({row.interview_id for row in batch}))
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    retired = (
        await db.execute(
            update(UploadSession)
            .where(
                UploadSession.id.in_([row.id for row in batch]),
                UploadSession.interview_id.in_(locked),
                UploadSession.status == "active",
            )
            .values(status="expired")
            .returning(UploadSession.tenant_id, UploadSession.interview_id)
        )
    ).all()

    # HRP-547: only where nothing is uploading to that interview any more. A
    # resumable session can outlive an earlier abandoned one, and sweeping
    # the old one must not take the live one's hold with it.
    for tenant_id, interview_id in {(r.tenant_id, r.interview_id) for r in retired}:
        if await _has_active_upload_session(db, tenant_id, interview_id):
            continue
        await billing_hooks.release_action(
            db,
            tenant_id,
            entity_type="interview",
            entity_id=interview_id,
        )
        await db.execute(
            update(Interview)
            .where(
                Interview.id == interview_id,
                Interview.tenant_id == tenant_id,
                Interview.status == "uploading",
            )
            .values(status="upload_failed")
        )

    # Retire holds whose own TTL has passed. Reads already ignore them, so
    # no balance moves — this keeps dead rows from accumulating under the
    # partial unique index.
    await billing_hooks.release_expired_actions(db)
    await db.commit()
    return len(retired)


# ---------------------------------------------------------------------------
# Transcribe / Analyze enqueue
# ---------------------------------------------------------------------------


async def _uploader_id(db: AsyncSession, interview: Interview) -> uuid.UUID | None:
    """HRP-982: the author of the worker's upload -> transcribe -> analyze
    chain, which runs without a request user - whoever uploaded the media
    (the interview's creator when the file row names nobody)."""
    file_id = interview.audio_file_id or interview.video_file_id
    uploaded_by = (
        await db.scalar(select(File.uploaded_by).where(File.id == file_id))
        if file_id
        else None
    )
    return uploaded_by or interview.created_by


async def enqueue_transcribe(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,  # read by the billing wrapper: the charge's "Who"
) -> dict:
    from app.modules.demo.utils import is_demo_tenant
    from app.modules.recruitment.tasks import transcribe_interview_task

    # Existence check first so a bogus interview_id returns 404
    # regardless of tenant class — keeps the demo gate from leaking a
    # 409-vs-404 oracle to an attacker enumerating interview ids.
    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if user_id is None:
        from app.modules.recruitment.audit_registry import annotate

        annotate(user_id=await _uploader_id(db, interview))

    # HRP-253 (D5): defense-in-depth. The upload gate already prevents
    # demo tenants from attaching media, but if a caller stitches an
    # ``Interview`` row to a stale media file out-of-band, we still
    # refuse to dispatch a Whisper job from a sandbox.
    if await is_demo_tenant(db, tenant_id):
        raise AppError("transcription_not_allowed", status.HTTP_409_CONFLICT)

    if not (interview.audio_file_id or interview.video_file_id):
        raise AppError("interview_no_uploaded_media", status.HTTP_409_CONFLICT)
    await consent_service.require_interview_consent(db, tenant_id, interview)
    if interview.transcription_status == "processing":
        raise AppError("transcription_already_in_progress", status.HTTP_409_CONFLICT)
    # HRP-1005: the billing wrapper charges the minutes once this returns,
    # so a workspace whose processor list leaves no provider is refused
    # here, not by a worker that can only fail the job it was paid for.
    from app.modules.recruitment import transcription_service

    if not await db.run_sync(
        lambda s: transcription_service.get_transcription_chain_sync(s, tenant_id)
    ):
        raise AppError("transcription_provider_unavailable", status.HTTP_409_CONFLICT)

    interview.transcription_status = "processing"
    interview.transcription_error = None
    await db.commit()

    task = transcribe_interview_task.delay(str(interview_id), str(tenant_id))
    return {"task_id": task.id, "status": "queued"}


async def _stamp_pending_full_run(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview: Interview,
    user_id: uuid.UUID | None = None,
) -> AIAnalysisRun | None:
    """HRP-492 — make a full analysis visible from the moment it starts.

    ``ai_analysis_runs`` only heard about a plain interview analysis once
    it finished: the mirror step in ``analyze_interview_task`` inserted
    the row already ``completed``. Everything the candidate card derives
    from an in-flight row — the progress banner, the stage stepper, the
    Cancel button — therefore had nothing to render between the click and
    the verdict, so AI Insights kept showing the previous analysis and
    its stale banners. A recruiter who had just spent 40 credits saw no
    sign the run had started.

    The top-up path always stamped the row up front; this does the same
    for the plain path, and the mirror completes the row in place
    (its ``pending`` branch) instead of inserting a second one.

    Returns the row so the caller can stash the Celery id on it.
    """
    cv = await db.get(CandidateVacancy, interview.candidate_vacancy_id)
    if cv is None:
        return None

    profile = (
        await db.execute(
            select(VacancyProfile).where(
                VacancyProfile.vacancy_id == cv.vacancy_id,
                VacancyProfile.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()

    run = AIAnalysisRun(
        tenant_id=tenant_id,
        candidate_vacancy_id=cv.id,
        mode="full",
        status="pending",
        interview_id=interview.id,
        vacancy_profile_id=profile.id if profile else None,
        vacancy_profile_version=profile.version if profile else None,
        analysis_data={},
        created_by_id=user_id,
    )
    db.add(run)
    return run


async def enqueue_analyze(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,  # read by the billing wrapper: the charge's "Who"
) -> dict:
    from app.modules.recruitment.tasks import analyze_interview_task

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if interview.transcription_status != "completed":
        raise AppError("analysis_requires_transcription", status.HTTP_409_CONFLICT)
    if interview.analysis_status == "processing":
        raise AppError("analysis_already_in_progress", status.HTTP_409_CONFLICT)
    await consent_service.require_interview_consent(db, tenant_id, interview)
    # One in-flight run per pair, whichever surface started it: a pending
    # resume-only run, or this interview's own run as seen by a second
    # concurrent POST. Same check + advisory lock + re-check as
    # ``enqueue_resume_only_analysis``; the lock is released on commit.
    cv_id = interview.candidate_vacancy_id
    if await _pending_run(db, tenant_id, cv_id):
        raise AppError("analysis_already_in_progress", status.HTTP_409_CONFLICT)
    await _acquire_cv_lock(db, cv_id)
    if await _pending_run(db, tenant_id, cv_id):
        raise AppError("analysis_already_in_progress", status.HTTP_409_CONFLICT)

    interview.analysis_status = "processing"
    interview.analysis_error = None
    # HRP-492: the row goes in before dispatch — a worker that finishes
    # first would otherwise mirror its own completed run and leave this
    # one pending forever, blocking every later analysis on the pair.
    run = await _stamp_pending_full_run(db, tenant_id, interview, user_id)
    await db.commit()

    task = analyze_interview_task.delay(str(interview_id), str(tenant_id))
    if run is not None:
        # HRP-270 parity: the cancel endpoint revokes through this id.
        run.celery_task_id = task.id
        await db.commit()
    return {
        "task_id": task.id,
        "run_id": str(run.id) if run is not None else None,
        "status": "queued",
    }


async def enqueue_analyze_or_cached(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    interview_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None = None,
) -> dict:
    """HRP-252 (D4): cache-aware analyze entry point.

    Used by the public endpoint instead of ``enqueue_analyze`` directly.
    On a cache hit (same transcript + vacancy profile), copies the cached
    analysis onto the interview synchronously and returns
    ``{"status": "completed", "cached": True}`` — without enqueuing a
    Celery task and without going through ``ee/billing.py``'s precheck +
    consume. Cache miss falls through to ``enqueue_analyze`` which is
    still wrapped by the billing layer (40 credits flat).
    """
    from app.modules.recruitment.analysis_cache_service import (
        apply_cached_analysis,
        compute_cache_key_for_interview,
        lookup_cached_analysis,
    )

    interview = await _get_interview_with_relations(db, tenant_id, interview_id)
    if user_id is None:
        user_id = await _uploader_id(db, interview)  # HRP-982: the auto chain
    if interview.transcription_status != "completed":
        raise AppError("analysis_requires_transcription", status.HTTP_409_CONFLICT)
    if interview.analysis_status == "processing":
        raise AppError("analysis_already_in_progress", status.HTTP_409_CONFLICT)
    await consent_service.require_interview_consent(db, tenant_id, interview)

    cache_key = await compute_cache_key_for_interview(db, tenant_id, interview)
    if cache_key is not None:
        cached = await lookup_cached_analysis(db, tenant_id, cache_key)
        if cached is not None:
            # HRP-276 / M3: take a row-level lock on the interview before
            # writing the cached payload so two parallel /analyze hits
            # can't race past the pre-check and clobber each other's
            # writes. ``populate_existing`` forces the in-session row
            # to refresh from the locked SELECT (see memory:
            # feedback_sqlalchemy_race_fix — same pattern as the
            # async cross-request TOCTOU fix).
            locked = (
                await db.execute(
                    select(Interview)
                    .where(
                        Interview.id == interview_id,
                        Interview.tenant_id == tenant_id,
                    )
                    .options(
                        selectinload(Interview.segments),
                        selectinload(Interview.interviewers),
                    )
                    .execution_options(populate_existing=True)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if locked is None:
                raise AppError("interview_not_found", status.HTTP_404_NOT_FOUND)
            if locked.analysis_status == "processing":
                # Another worker grabbed the row between the pre-check
                # and the lock — back off and let it finish.
                raise AppError(
                    "analysis_already_in_progress",
                    status.HTTP_409_CONFLICT,
                )
            interview = locked
            interviewer_id = interview.interviewer_id
            candidate_name = (
                candidate_display_name(
                    interview.candidate_vacancy.candidate, fallback=""
                )
                or None
            )
            await apply_cached_analysis(db, tenant_id, interview, cached)
            await db.commit()
            # HRP-982: a cache hit is an analysis someone asked for too; the
            # audited ``enqueue_analyze`` below is never reached on this path.
            from app.modules.recruitment import audit_service

            await audit_service.record_event(
                db,
                tenant_id=tenant_id,
                user_id=user_id,
                action="interview.analyze",
                entity_type="interview",
                entity_id=interview_id,
                payload_diff={"cached": True},
            )
            # Mirror the real-path N-06 fan-out so demo / repeat-analyze
            # users still get the "analysis_ready" signal — without it
            # the UI silently leaves the activity feed empty after a
            # cache hit.
            from app.modules.recruitment.common import _publish_event

            await _publish_event(
                "recruitment.interview.analysis_ready",
                {
                    "tenant_id": str(tenant_id),
                    "interview_id": str(interview_id),
                    "interviewer_id": str(interviewer_id) if interviewer_id else None,
                    "candidate_name": candidate_name,
                    "cached": True,
                },
                # The auto-chain runs this in a worker, where the bus has
                # no subscribers; the API path delivers the same way.
                db=db,
            )
            return {"status": "completed", "cached": True}

    return await enqueue_analyze(db, tenant_id, interview_id, user_id=user_id)


# Backwards-compat for callers that imported helpers from this module.
__all__: list[str] = [
    "ARCHIVE_RETENTION_DAYS",
    "UPLOAD_SESSION_TTL",
    "ack_uploaded_chunk",
    "abort_interview_upload",
    "archive_interview",
    "cleanup_orphan_upload_sessions",
    "complete_interview_upload",
    "create_interview",
    "enqueue_analyze",
    "enqueue_analyze_or_cached",
    "enqueue_transcribe",
    "get_interview",
    "get_interview_media_url",
    "get_upload_part_url",
    "get_upload_session_head",
    "init_interview_upload",
    "list_interviewer_options",
    "list_interviews",
    "paste_text_transcript",
    "purge_expired_archived_interviews",
    "record_av_scan_result",
    "replace_interview_file",
    "restore_interview",
    "update_interview",
    "update_segment",
    "update_transcript",
]


def __getattr__(name: str) -> Any:
    # Soft-fail for accidental imports of removed legacy names.
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
