"""Interview transcription and AI analysis tasks (full and resume-only runs).

Split from the former recruitment/tasks.py monolith (project-review #20).
Task names are pinned to the pre-split ``app.modules.recruitment.tasks.*``
namespace -- they are a public contract (beat schedule, queued messages,
the task_failure status map).
"""

import logging
import uuid
from datetime import datetime

from app.core.celery_app import celery
from app.modules.recruitment.tasks.demo_analysis import (
    _apply_demo_killswitch_analysis,
)

logger = logging.getLogger(__name__)


def auto_chain_step(interview_id: str, tenant_id: str, step: str) -> bool:
    """HRP-202 REDO: run one hop of the upload→transcribe→analyze auto chain.

    ``step`` is ``"transcribe"`` (called by the AV task after a clean or
    skipped verdict) or ``"analyze"`` (called by the transcribe task after
    a successful transcription). Each hop goes through the corresponding
    ``interview_service`` module attribute so the SaaS billing wrapper
    applies — workers install it via ``ee.celery_extras.extend_celery`` —
    and the analyze hop uses the cache-aware entry point, mirroring the
    manual "Analyze" button exactly.

    Runs on a short-lived async engine (the ``app.modules.ai.tasks``
    pattern). Best-effort: any refusal (402 insufficient credits, 409) or
    failure is logged and ``False`` is returned so the caller can drop the
    ``auto_process`` flag and leave the manual buttons in charge.
    """

    import asyncio
    import uuid

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.config import settings
    from app.database import make_async_engine
    from app.modules.recruitment import interview_service

    fn = (
        interview_service.enqueue_transcribe
        if step == "transcribe"
        else interview_service.enqueue_analyze_or_cached
    )

    async def _inner() -> None:
        engine = make_async_engine(
            settings.database_url,
            pool_size=1,
            max_overflow=1,
            pool_recycle=300,
            pool_pre_ping=True,
        )
        session_factory = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        try:
            async with session_factory() as adb:
                await fn(adb, uuid.UUID(tenant_id), uuid.UUID(interview_id))
        finally:
            await engine.dispose()

    try:
        asyncio.run(_inner())
        logger.info("Interview %s: auto-chained %s", interview_id, step)
        return True
    except Exception:  # noqa: BLE001
        logger.exception(
            "auto-process %s chain failed for interview %s", step, interview_id
        )
        return False


def _chain_analysis_if_requested(
    db, interview_id: str, tenant_id: str, *, requested: bool
) -> None:
    """HRP-202 REDO: hand a finished transcript to AI analysis.

    The upload was submitted with "transcribe & analyze" on, so the
    analyze hop runs here (cache-aware, billed like the manual button).
    The flag is one-shot: a later manual re-transcribe must never
    silently re-trigger a billed analysis from stale upload intent.

    HRP-275: every exit of ``transcribe_interview_task`` goes through
    this. The demo kill-switch path used to return before the chain, so
    on a demo tenant an uploaded recording transcribed and then stopped
    — the interview page showed a transcript and an AI analysis that
    stayed empty forever, and the flag was never consumed either.

    Two ordering details, both about the tenant's credits:

    * ``requested`` is captured by the caller *before* its commit.
      Reading ``interview.auto_process`` here would refresh an expired
      instance, and a session already in rollback-required state (a
      notification that blew up) would raise from that SELECT — the
      outer handler would then mark a finished transcription failed and
      retry it.
    * The flag is cleared and committed *before* the hop runs. A process
      death between the two now costs a missing auto-analysis (the
      manual button still works) instead of a second billed one.
    """
    if not requested:
        return

    from sqlalchemy import update as sa_update

    from app.modules.recruitment.models import Interview as InterviewRow

    db.execute(
        sa_update(InterviewRow)
        .where(InterviewRow.id == uuid.UUID(interview_id))
        .values(auto_process=False)
    )
    db.commit()
    auto_chain_step(interview_id, tenant_id, "analyze")


@celery.task(
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    name="app.modules.recruitment.tasks.transcribe_interview_task",
)
def transcribe_interview_task(self, interview_id: str, tenant_id: str) -> dict:
    """Transcribe an uploaded interview recording (R3a, FR-11).

    Steps:
    1. Mark ``interviews.transcription_status='processing'``.
    2. Resolve a tenant-scoped TranscriptionProvider (Whisper / Deepgram).
    3. Pull the uploaded media onto the worker, reduce it to mono 16 kHz
       audio with ffmpeg (HRP-646) and call the provider; PII filter is
       applied to the resulting transcript and per-segment text before
       they are persisted.
    4. Replace any prior segments and store full transcript + duration +
       provider name on the Interview row.
    5. Mark ``transcription_status='completed'``. On any failure, write
       the error to ``transcription_error`` and retry (max 2).
    """

    import asyncio
    import uuid

    from sqlalchemy import create_engine, delete
    from sqlalchemy.orm import Session

    from app.config import settings
    from app.core import ai_usage_hooks
    from app.core.pii_filter import redact_pii
    from app.core.s3 import get_presigned_url
    from app.modules.recruitment.models import (
        Interview,
        InterviewSegment,
    )
    from app.modules.recruitment.transcription_service import (
        get_transcription_chain_sync,
        transcribe_with_chain,
    )
    from app.modules.storage.models import File

    sync_url = settings.database_url.replace("+asyncpg", "+psycopg2")
    engine = create_engine(sync_url)

    try:
        with Session(engine) as db:
            interview = db.get(Interview, uuid.UUID(interview_id))
            if not interview:
                logger.error("Interview %s not found", interview_id)
                return {"status": "error", "error": "Interview not found"}

            from app.modules.recruitment.consent_service import (
                _CONSENT_REQUIRED_MESSAGE,
            )

            def consent_refused() -> dict | None:
                if not _consent_withdrawn(
                    db, tenant_id, interview.candidate_vacancy_id
                ):
                    return None
                interview.transcription_status = "failed"
                interview.transcription_error = _CONSENT_REQUIRED_MESSAGE
                db.commit()
                return {"status": "failed", "error": "consent_required"}

            if (refused := consent_refused()) is not None:
                return refused

            ai_usage_hooks.bind(
                tenant_id=interview.tenant_id,
                action="recruitment.transcribe_interview_min",
                entity_type="interview",
                entity_id=interview.id,
                work_unit_id=ai_usage_hooks.work_unit_id_or(interview.id),
            )

            interview.transcription_status = "processing"
            interview.transcription_error = None
            db.commit()

            # HRP-252 (D4) + HRP-276 (C2) + HRP-264 review-fix: demo
            # kill-switch is now opt-in. Real provider calls are the
            # default for demo tenants — the 250-credit budget plus the
            # concurrent-session cap are the primary spend guards.
            # ``DEMO_AI_KILLSWITCH=true`` stays as a panic button: turn
            # it on if abuse spikes and demo tenants will fall back to
            # the bundled Elena transcript instead of hitting the
            # provider.
            from app.config import settings
            from app.modules.company.models import Tenant
            from app.modules.demo.seed_data import load_transcript

            tenant_row = db.get(Tenant, uuid.UUID(tenant_id))
            if (
                tenant_row is not None
                and tenant_row.is_demo
                and settings.demo_ai_killswitch
            ):
                # Wipe any segments from a prior real transcribe run
                # — the seed transcript is a single blob and the
                # stale rows would otherwise reach
                # ``analyze_interview_task`` via segments_payload.
                db.execute(
                    delete(InterviewSegment).where(
                        InterviewSegment.interview_id == interview.id,
                        InterviewSegment.tenant_id == uuid.UUID(tenant_id),
                    )
                )
                interview.transcript = load_transcript()
                interview.transcription_provider = "demo-killswitch"
                # HRP-275: the bundled transcript is diarized on the
                # page — turn it back into segments so the transcript
                # panel shows speakers and timecodes instead of one
                # blob, exactly as a diarizing provider would leave it.
                from app.modules.demo.seed_data import (
                    parse_transcript_segments,
                )

                segment_rows = parse_transcript_segments(interview.transcript)
                segment_count = len(segment_rows)
                for segment in segment_rows:
                    db.add(
                        InterviewSegment(
                            tenant_id=uuid.UUID(tenant_id),
                            interview_id=interview.id,
                            speaker=segment["speaker"],
                            start_sec=segment["start_sec"],
                            end_sec=segment["end_sec"],
                            text=segment["text"],
                        )
                    )
                if not interview.duration_seconds:
                    interview.duration_seconds = 600
                interview.transcription_status = "completed"
                interviewer_id = interview.interviewer_id
                auto_process_requested = bool(interview.auto_process)
                db.commit()
                # Mirror the real path: emit N-05 transcript_ready so
                # the interviewer still gets a notification.
                try:
                    from app.modules.recruitment.notifications import (
                        notify_sync,
                    )

                    notify_sync(
                        db,
                        event="recruitment.interview.transcript_ready",
                        tenant_id=uuid.UUID(tenant_id),
                        recipient_ids=[interviewer_id] if interviewer_id else [],
                        fallback_admins=True,
                        context={
                            "interview_id": interview_id,
                            "candidate_name": None,
                        },
                    )
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "killswitch transcript notification failed for %s",
                        interview_id,
                    )
                logger.info(
                    "Interview %s transcribed via demo-killswitch",
                    interview_id,
                )
                _chain_analysis_if_requested(
                    db,
                    interview_id,
                    tenant_id,
                    requested=auto_process_requested,
                )
                return {
                    "status": "completed",
                    "interview_id": interview_id,
                    "segments": segment_count,
                    "demo_killswitch": True,
                }

            file_id = interview.audio_file_id or interview.video_file_id
            if not file_id:
                interview.transcription_status = "failed"
                interview.transcription_error = "No media file attached"
                db.commit()
                return {"status": "failed", "error": "No media file attached"}

            file_record = db.get(File, file_id)
            if not file_record:
                interview.transcription_status = "failed"
                interview.transcription_error = "Media file record missing"
                db.commit()
                return {"status": "failed", "error": "File record missing"}

            providers = get_transcription_chain_sync(db, uuid.UUID(tenant_id))

            if not providers:
                # HRP-1005: no own key and no platform key the tenant may use.
                interview.transcription_status = "failed"
                interview.transcription_error = (
                    "No transcription provider is available for this workspace"
                )
                db.commit()
                return {
                    "status": "failed",
                    "error": "No transcription provider is available",
                }

            # Every provider downloads the media from inside the worker,
            # so the URL is always signed for the internal endpoint — the
            # bucket never has to be reachable from a provider's cloud.
            audio_url = get_presigned_url(
                file_record.path, expires_in=3600, internal=True
            )
            if not audio_url:
                interview.transcription_status = "failed"
                interview.transcription_error = "Object storage unavailable"
                db.commit()
                return {
                    "status": "failed",
                    "error": "Object storage unavailable",
                }

            # HRP-628: the interview is in whatever language it was
            # conducted in. Follow the tenant's content_language when it
            # has one and let the provider detect otherwise — the previous
            # hardcoded "en" transcribed Russian interviews as gibberish.
            from app.modules.recruitment.analysis_language import (
                transcription_language_sync,
            )

            language = transcription_language_sync(db, tenant_id)

            # HRP-646: a 500 MB screen recording is not what a
            # transcription API should be fed. ffmpeg drops the video track
            # and re-encodes the audio to mono 16 kHz, which is what makes
            # the size-capped providers in the chain usable on a real
            # hour-long interview. Where ffmpeg is missing or cannot demux
            # the container, the original file goes out untouched as before.
            import os
            import tempfile

            from app.modules.recruitment import media_prep

            with tempfile.TemporaryDirectory(prefix="hrp-interview-") as workdir:
                source = media_prep.fetch_to_file(
                    audio_url, os.path.join(workdir, "source.bin")
                )
                audio_path = (
                    media_prep.extract_audio(
                        source,
                        os.path.join(workdir, f"interview{media_prep.AUDIO_SUFFIX}"),
                    )
                    or source
                )
                result, last_error = asyncio.run(
                    transcribe_with_chain(
                        providers,
                        audio_path,
                        language=language,
                    )
                )
            if result is None:
                interview.transcription_status = "failed"
                interview.transcription_error = (
                    f"No transcription provider succeeded: {last_error}"
                )
                db.commit()
                return {"status": "failed", "error": last_error}

            # The STT call may run for minutes: a consent withdrawn (or a
            # candidate erased) meanwhile stops the job before the speaker
            # pass and before anything is written.
            if (refused := consent_refused()) is not None:
                return refused

            # HRP-646: a provider without diarization (Whisper) returns the
            # whole interview as one voice, and the analysis then scores
            # competences unable to tell the candidate's words from the
            # question that prompted them. Recover the roles with the role
            # pass; if it cannot, the single-speaker transcript stands.
            # HRP-1108: Whisper cuts every few seconds, mid-sentence, and a
            # role told apart on "on the shaft at" is a coin toss - the
            # pass reads whole sentences, and the turns are joined after.
            # A diarization that flickers goes the same way.
            from app.modules.recruitment.speaker_roles import speaker_turns

            result.segments = speaker_turns(
                db, uuid.UUID(tenant_id), result.segments, language=language
            )
            if (refused := consent_refused()) is not None:
                return refused

            db.execute(
                delete(InterviewSegment).where(
                    InterviewSegment.interview_id == interview.id,
                    InterviewSegment.tenant_id == uuid.UUID(tenant_id),
                )
            )

            interview.transcript = redact_pii(result.full_text)
            interview.transcription_provider = result.provider
            # HRP-992: the transcript is the recogniser's again - the type
            # says which file it heard, as an upload of the recording does.
            # Text pasted over the recording earlier made it a text
            # transcript, and the language gate would pass it by.
            interview.type = "audio" if interview.audio_file_id else "video"
            if result.duration_seconds:
                interview.duration_seconds = int(result.duration_seconds)

            for seg in result.segments:
                db.add(
                    InterviewSegment(
                        tenant_id=uuid.UUID(tenant_id),
                        interview_id=interview.id,
                        speaker=seg.speaker,
                        start_sec=seg.start,
                        end_sec=seg.end,
                        text=redact_pii(seg.text),
                        confidence=seg.confidence,
                    )
                )

            interview.transcription_status = "completed"
            interviewer_id = interview.interviewer_id
            auto_process_requested = bool(interview.auto_process)
            db.commit()
            # R4c N-05: notify the interviewer that the transcript is ready.
            try:
                from app.modules.recruitment.notifications import notify_sync

                notify_sync(
                    db,
                    event="recruitment.interview.transcript_ready",
                    tenant_id=uuid.UUID(tenant_id),
                    recipient_ids=[interviewer_id] if interviewer_id else [],
                    fallback_admins=True,
                    context={
                        "interview_id": interview_id,
                        "candidate_name": None,
                    },
                )
            except Exception:  # noqa: BLE001
                logger.exception("transcript notification failed for %s", interview_id)
            logger.info(
                "Interview %s transcribed via %s", interview_id, result.provider
            )
            _chain_analysis_if_requested(
                db,
                interview_id,
                tenant_id,
                requested=auto_process_requested,
            )
            return {
                "status": "completed",
                "interview_id": interview_id,
                "segments": len(result.segments),
            }

    except Exception as exc:
        logger.exception("transcribe_interview_task failed for %s", interview_id)
        try:
            with Session(engine) as db:
                row = db.get(Interview, uuid.UUID(interview_id))
                if row:
                    row.transcription_status = "failed"
                    row.transcription_error = str(exc)[:1000]
                    db.commit()
        except Exception:
            logger.exception("Failed to mark interview %s as failed", interview_id)
        raise self.retry(exc=exc)
    finally:
        engine.dispose()


# Providers stamped on a transcript no recogniser produced: the demo seed's
# text (even with a seeded recording attached) and the demo kill-switch's.
_NOT_RECOGNISED = frozenset({"seeded", "demo-killswitch"})


def _pre_check(db, tenant_id: str, document: str | None, gates: tuple[str, ...]):
    """HRP-992: the record of the gate ``document`` fails, or None.

    A document without text is not asked.
    """
    from app.modules.recruitment import pre_check
    from app.modules.recruitment.analysis_language import (
        transcription_language_sync,
    )

    if not document:
        return None
    return pre_check.check(
        db,
        uuid.UUID(tenant_id),
        document=document,
        gates=gates,
        # The tenant's explicit content language - the hint the speech
        # recognition got; none set, and the language is not asked.
        expected_language=(
            transcription_language_sync(db, tenant_id)
            if "language_matches" in gates
            else None
        ),
    )


def _stop_at_pre_check(db, tenant_id: str, run, rejection: dict, *, interview, cv):
    """HRP-992: a gate rejected a document. The run stops before its first
    LLM stage and its credits come back as on a cancel there.

    The run is re-read under a row lock and closed in the transaction that
    refunds it: a cancel that landed meanwhile wins (no second refund), and
    the failure is never committed without its refund. The reason is stored
    as a code - the UI words it in the reader's language.
    """
    import asyncio

    from app.modules.recruitment.pre_check import REJECTION_CODES

    code = REJECTION_CODES[rejection["rejected_by"]]
    db.commit()  # end the worker's read transaction; the stop takes its own
    if run is None:
        # A run enqueued before every enqueue stamped a row: nothing to refund.
        if interview is not None:
            interview.analysis_status = "failed"
            interview.analysis_error = code
            db.commit()
        stopped = True
    else:
        stopped = asyncio.run(
            _close_rejected_run(
                run.id,
                tenant_id,
                code,
                rejection,
                interview.id if interview is not None else None,
            )
        )
    if not stopped:
        logger.info("Run %s was cancelled before the pre-check stopped it", run.id)
        return {"status": "cancelled", "run_id": str(run.id)}
    # The run is closed and refunded: nothing after this may raise into the
    # task's failure handler, which would write the run over and retry it.
    try:
        _notify_analysis_result(
            db,
            tenant_id=uuid.UUID(tenant_id),
            cv=cv,
            mode=run.mode if run is not None else "full",
            ok=False,
            candidate_name=(
                _candidate_name_for_cv(db, cv.id) if cv is not None else None
            ),
            recipient_ids=[
                run.created_by_id if run is not None else None,
                interview.interviewer_id if interview is not None else None,
            ],
            extra={"error": code},
        )
    except Exception:  # noqa: BLE001 - a notice must not reopen a closed run
        logger.exception("Pre-check notification failed for run %s", run)
    return {"status": "rejected", "gate": rejection["rejected_by"]}


async def _close_rejected_run(
    run_id: uuid.UUID,
    tenant_id: str,
    code: str,
    rejection: dict,
    interview_id: uuid.UUID | None,
) -> bool:
    """One transaction on a short-lived async engine - the credit engine is
    async (the ``auto_chain_step`` pattern). False when the run is no longer
    in flight (cancelled meanwhile): nothing is written."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.config import settings
    from app.database import make_async_engine
    from app.modules.recruitment import resume_analysis_service
    from app.modules.recruitment.models import AIAnalysisRun, Interview

    engine = make_async_engine(
        settings.database_url,
        pool_size=1,
        max_overflow=1,
        pool_recycle=300,
        pool_pre_ping=True,
    )
    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    try:
        async with session_factory() as adb:
            run = (
                await adb.execute(
                    select(AIAnalysisRun)
                    .where(AIAnalysisRun.id == run_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if run is None or run.status not in ("pending", "processing"):
                return False
            # Settled first: it reads the bulk mark the run was created with.
            await resume_analysis_service.settle_unfinished_run(
                adb, uuid.UUID(tenant_id), run.created_by_id, run, refund=True
            )
            run.status = "failed"
            run.error_message = code
            run.analysis_data = {**(run.analysis_data or {}), "pre_check": rejection}
            if interview_id is not None:
                interview = await adb.get(Interview, interview_id)
                if interview is not None:
                    interview.analysis_status = "failed"
                    interview.analysis_error = code
            await adb.commit()
            return True
    finally:
        await engine.dispose()


def _consent_withdrawn(db, tenant_id, candidate_vacancy_id) -> bool:
    """HRP-979: the candidate's consent is no longer in force.

    Checked before every paid stage and before results are written: a
    consent revoked, or a candidate erased, while the job ran must stop it
    there. A missing pair is left to the task's own handling, like
    ``analysis_consent_gate`` does.
    """
    from sqlalchemy import select

    from app.modules.recruitment.consent_service import has_active_consent_sync
    from app.modules.recruitment.models import CandidateVacancy

    candidate_id = db.scalar(
        select(CandidateVacancy.candidate_id).where(
            CandidateVacancy.id == candidate_vacancy_id
        )
    )
    if candidate_id is None:
        return False
    return not has_active_consent_sync(db, uuid.UUID(str(tenant_id)), candidate_id)


def _fail_inflight_full_run(db, tenant_id, interview_id, message: str) -> None:
    """Close the in-flight full run when the analysis dies (HRP-492).

    Every full enqueue stamps a pending row now, so every terminal exit
    owes that row a status. Left in flight the row is worse than no row
    at all: the candidate card keeps drawing the progress banner with a
    Cancel button for good, the next successful analysis stays hidden
    behind it, and every later enqueue for the pair 409s with
    ``analysis_already_in_progress`` — until the 30-minute stuck-task
    sweeper happens to clear it. ``analyze_resume_only_task`` closes its
    own row on the same paths; this is the interview-side twin.

    Keyed on the interview rather than the pair: a top-up running against
    a different interview for the same candidate is somebody else's run.
    """
    from sqlalchemy import select

    from app.modules.recruitment.models import AIAnalysisRun

    run = db.execute(
        select(AIAnalysisRun)
        .where(
            AIAnalysisRun.tenant_id == tenant_id,
            AIAnalysisRun.interview_id == interview_id,
            AIAnalysisRun.mode == "full",
            AIAnalysisRun.status.in_(("pending", "processing")),
        )
        .order_by(AIAnalysisRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if run is None:
        return
    run.status = "failed"
    run.error_message = message[:1000]
    run.current_stage = None


def _candidate_name(candidate) -> str | None:
    """Name for an analysis notification, or ``None`` when there is none.

    HRP-494 REDO: the single resolution behind all four notices. Every
    site used to build the name from ``candidate.person`` — but
    ``person_id`` is optional since HRP-181 REDO and ``full_name`` is the
    NOT NULL source of truth, so for a resume-sourced candidate (the
    ordinary case here) the name came out ``None`` and the templates,
    which interpolate it unguarded, mailed "Interview analysis ready for
    None" in the subject and the body alike.
    """
    from app.modules.recruitment.common import candidate_display_name

    return candidate_display_name(candidate, fallback="") or None


def _candidate_name_for_cv(db, candidate_vacancy_id) -> str | None:
    """Full name of the candidate behind a candidate-vacancy link.

    Used on the failure paths, where the task bailed before the happy
    path resolved the person row (HRP-494).

    HRP-494 REDO: resolved through ``candidate_display_name``. Reading
    ``candidate.person`` alone returned ``None`` for every resume-sourced
    candidate — ``person_id`` is optional since HRP-181 REDO and
    ``Candidate.full_name`` is the NOT NULL source of truth — so the
    failure emails went out as "Resume analysis failed for " with a hole
    where the name belongs.
    """
    from app.modules.recruitment.models import Candidate, CandidateVacancy

    if candidate_vacancy_id is None:
        return None
    cv = db.get(CandidateVacancy, candidate_vacancy_id)
    if cv is None:
        return None
    return _candidate_name(db.get(Candidate, cv.candidate_id))


def _notify_analysis_result(
    db,
    *,
    tenant_id,
    cv,
    mode: str,
    ok: bool,
    candidate_name: str | None,
    recipient_ids: list | None = None,
    extra: dict | None = None,
) -> None:
    """HRP-494 — one dispatcher for the four AI Insights notifications.

    ``resume_analysis_ready`` / ``resume_analysis_failed`` /
    ``full_analysis_ready`` / ``full_analysis_failed``. Every payload
    carries the candidate's full name (the old fan-out hardcoded
    ``candidate_name=None`` and the email read "AI analysis ready:
    None"), the analysis mode, and a relative deep link the dispatcher
    turns into an absolute URL for email.

    Best effort: a notification failure must never fail the analysis
    that already succeeded.
    """
    try:
        from app.modules.recruitment.notifications import notify_sync
        from app.modules.recruitment.resume_analysis_service import (
            candidate_ai_insights_deep_link,
        )

        if cv is None:
            return
        # HRP-494 REDO: ``mode`` is the run's wire value ("resume_only" /
        # "full"), the events are named after the *notification* pair
        # (resume / full). Interpolating the mode straight into the
        # event built "recruitment.candidate.resume_only_analysis_ready",
        # which is in no mapping, so ``notify_sync`` logged a warning and
        # returned 0: every resume-only ready *and* failed notice was
        # dropped silently. Only "full" happened to line up, which is why
        # QA saw one email of the two.
        event_kind = "resume" if mode == "resume_only" else "full"
        event = (
            f"recruitment.candidate.{event_kind}_analysis_{'ready' if ok else 'failed'}"
        )
        context = {
            "candidate_vacancy_id": str(cv.id),
            "vacancy_id": str(cv.vacancy_id),
            "candidate_name": candidate_name,
            "analysis_mode": mode,
            "link": candidate_ai_insights_deep_link(cv.candidate_id, cv.vacancy_id),
        }
        if extra:
            context.update(extra)
        notify_sync(
            db,
            event=event,
            tenant_id=tenant_id,
            recipient_ids=[r for r in (recipient_ids or []) if r],
            fallback_admins=True,
            context=context,
        )
    except Exception:  # noqa: BLE001
        logger.exception(
            "analysis notification failed for cv %s", getattr(cv, "id", None)
        )


def _current_resume_hash_sync(db, tenant_id, candidate_id):
    """Sync twin of ``current_resume_hash_for_candidate`` (HRP-492).

    The Celery worker runs on a plain ``Session``; the async helper in
    ``resume_analysis_service`` cannot be awaited here. Same HRP-704
    loader (HRP-443): a parsed resume entered by hand counts too.
    """
    from app.modules.recruitment.resume_analysis_service import (
        _compute_resume_snapshot_hash,
    )
    from app.modules.recruitment.resume_presence import load_parsed_resume_sync

    return _compute_resume_snapshot_hash(
        load_parsed_resume_sync(db, tenant_id, candidate_id)
    )


def _finalize_full_analysis_run(
    db,
    *,
    tenant_id,
    interview,
    cv,
    candidate_name,
    analysis,
    analysed_transcript_hash: str | None = None,
    had_resume: bool | None = None,
    citation_check: dict | None = None,
    pre_check_record: dict | None = None,
) -> None:
    """HRP-204: mirror a successful full analysis into ``ai_analysis_runs``.

    Two cases:

    * **Top-up flow** — ``enqueue_topup_to_full`` already created a
      ``pending`` row with ``mode='full'`` + ``supersedes_id``
      referencing the prior resume-only run. We complete it in place
      and archive the prior row.
    * **Plain interview analyze** — no pre-existing pending row; we
      create a fresh ``mode='full'`` AIAnalysisRun row.

    Either way the candidate_vacancy mirror columns are refreshed.
    """

    from datetime import UTC

    from sqlalchemy import select

    from app.modules.recruitment.models import AIAnalysisRun, VacancyProfile

    if cv is None or interview is None:
        return

    pending = db.execute(
        select(AIAnalysisRun)
        .where(
            AIAnalysisRun.tenant_id == tenant_id,
            AIAnalysisRun.candidate_vacancy_id == cv.id,
            AIAnalysisRun.interview_id == interview.id,
            AIAnalysisRun.mode == "full",
            AIAnalysisRun.status.in_(("pending", "processing")),
        )
        .order_by(AIAnalysisRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    profile = db.execute(
        select(VacancyProfile).where(
            VacancyProfile.vacancy_id == cv.vacancy_id,
            VacancyProfile.tenant_id == tenant_id,
        )
    ).scalar_one_or_none()

    # HRP-492: full runs stamp the parsed-resume snapshot too, so the
    # "Resume was updated" banner works after a Resume + interview
    # analysis and not only after a resume-only one.
    resume_hash = _current_resume_hash_sync(db, tenant_id, cv.candidate_id)

    # HRP-274: ``cv.ai_score`` keeps the raw LLM mean on the canonical
    # 0..1 scale (per-competence scores are clamped at ingestion by the
    # schema validators in ``prompts_interview``). ``cv.ai_score_normalized``
    # rebases it onto the tenant's active scale (identity fallback when
    # no scale is configured) so it is directly comparable with
    # ``manager_score`` on the candidates table.
    from app.modules.recruitment.models import ScaleConfig
    from app.modules.recruitment.resume_analysis_service import (
        _derive_readiness,
        aggregate_ai_score_sync,
    )
    from app.modules.recruitment.score_normalization import (
        compute_normalized_ai_score,
    )

    scores = [
        ca.score for ca in analysis.competence_assessments if ca.score is not None
    ]
    # HRP-493 (task 1): an interview that covered none of the profile's
    # competences leaves ``scores`` empty. Inheriting the prior run's
    # aggregate keeps the candidates table from regressing to "—" the
    # moment a candidate is analysed more deeply.
    ai_score = aggregate_ai_score_sync(
        db,
        tenant_id,
        cv.id,
        scores,
        exclude_run_id=pending.id if pending is not None else None,
    )

    active_scale = db.execute(
        select(ScaleConfig)
        .where(
            ScaleConfig.tenant_id == tenant_id,
            ScaleConfig.is_active.is_(True),
        )
        .order_by(ScaleConfig.updated_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    ai_score_normalized = compute_normalized_ai_score(
        ai_score,
        active_scale.max_value if active_scale is not None else None,
    )

    payload = {
        "mode": "full",
        # HRP-492: what the banner compares the current transcript with —
        # the text the model was given, hashed before the call, not the row
        # as it reads now (the task commits mid-run).
        "transcript_hash": analysed_transcript_hash,
        # HRP-685: whether the prompt carried a resume - the run's basis,
        # which a resume uploaded later must not rewrite.
        "had_resume": had_resume,
        # HRP-981: how many of the model's citations the transcript did
        # not back and were dropped before saving.
        "citation_check": citation_check,
        "data_completeness": analysis.data_completeness,
        "competence_assessments": [
            a.model_dump() for a in analysis.competence_assessments
        ],
        "process_findings": [f.model_dump() for f in analysis.process_findings],
        "blind_spots": [b.model_dump() for b in analysis.blind_spots],
        "red_flags": [r.model_dump() for r in analysis.red_flags],
        # HRP-274: emit the unified verdict alongside ``verdict_summary``
        # so report consumers can switch off the structured field.
        "verdict": analysis.verdict,
        "verdict_summary": analysis.verdict_summary,
        "key_strength": analysis.key_strength,
        "key_risk": analysis.key_risk,
        "risk_mitigation": analysis.risk_mitigation,
    }
    if pre_check_record is not None:
        # HRP-992: the resume the pre-check left out of this analysis.
        payload["pre_check"] = pre_check_record

    now = datetime.now(UTC)

    if pending is not None:
        # Top-up path — complete the existing row. Prior active runs
        # are archived and flushed BEFORE the pending row turns
        # ``completed``: ``uq_ai_analysis_runs_active_per_cv`` is a
        # non-deferrable partial unique index (``archived_at IS NULL
        # AND status='completed'``) checked per statement, and the
        # UPDATE order inside a single flush is not guaranteed.
        run = pending
        # Archive the supersedes target.
        if run.supersedes_id is not None:
            prior = db.get(AIAnalysisRun, run.supersedes_id)
            if prior is not None and prior.archived_at is None:
                prior.archived_at = now
                prior.replaced_by_id = run.id
        # Top-up may have shadowed older completed runs orthogonal to
        # the supersedes target (e.g. an older full run from a prior
        # interview). Archive those too so the active-run reader
        # never sees two completed-active rows for the same pair.
        prior_active = (
            db.execute(
                select(AIAnalysisRun).where(
                    AIAnalysisRun.tenant_id == tenant_id,
                    AIAnalysisRun.candidate_vacancy_id == cv.id,
                    AIAnalysisRun.id != run.id,
                    AIAnalysisRun.archived_at.is_(None),
                    AIAnalysisRun.status == "completed",
                )
            )
            .scalars()
            .all()
        )
        for p in prior_active:
            p.archived_at = now
            p.replaced_by_id = run.id
        db.flush()

        pending.status = "completed"
        pending.data_completeness = analysis.data_completeness
        pending.verdict = analysis.verdict
        pending.verdict_summary = analysis.verdict_summary
        pending.key_strength = analysis.key_strength
        pending.key_risk = analysis.key_risk
        pending.risk_mitigation = analysis.risk_mitigation
        pending.ai_score = ai_score
        pending.analysis_data = payload
        pending.resume_snapshot_hash = resume_hash
    else:
        # Plain analyze path — archive any other active runs for the
        # pair, flush the archive UPDATE (see the index note above),
        # then create a fresh ``completed`` full run.
        prior_active = (
            db.execute(
                select(AIAnalysisRun).where(
                    AIAnalysisRun.tenant_id == tenant_id,
                    AIAnalysisRun.candidate_vacancy_id == cv.id,
                    AIAnalysisRun.archived_at.is_(None),
                    AIAnalysisRun.status == "completed",
                )
            )
            .scalars()
            .all()
        )
        for p in prior_active:
            p.archived_at = now
        db.flush()

        run = AIAnalysisRun(
            tenant_id=tenant_id,
            candidate_vacancy_id=cv.id,
            mode="full",
            status="completed",
            interview_id=interview.id,
            vacancy_profile_id=profile.id if profile else None,
            vacancy_profile_version=profile.version if profile else None,
            data_completeness=analysis.data_completeness,
            verdict=analysis.verdict,
            verdict_summary=analysis.verdict_summary,
            key_strength=analysis.key_strength,
            key_risk=analysis.key_risk,
            risk_mitigation=analysis.risk_mitigation,
            ai_score=ai_score,
            analysis_data=payload,
            resume_snapshot_hash=resume_hash,
        )
        db.add(run)
        db.flush()
        for p in prior_active:
            p.replaced_by_id = run.id

    # Mirror onto candidate_vacancies for cheap list reads. HRP-274:
    # full mode now mirrors ``analysis.verdict`` onto ``cv.ai_verdict``
    # and writes the raw + normalized AI score so the candidates table
    # surfaces both values consistently across resume-only and full runs.
    cv.ai_analysis_mode = "full"
    cv.ai_data_completeness = analysis.data_completeness
    cv.ai_analysis_completed_at = now
    # HRP-685: the full prompt takes the resume as an *optional* input,
    # so a candidate interviewed without one still gets a full run. The
    # mirror used to stamp ``resume_and_transcript`` regardless; every
    # API reader derives readiness now, and the mirror follows the same
    # derivation and the same HRP-704 presence predicate.
    from app.modules.recruitment.resume_presence import (
        candidate_ids_with_resume_sync,
    )

    cv.ai_readiness = _derive_readiness(
        bool(candidate_ids_with_resume_sync(db, tenant_id, [cv.candidate_id])),
        True,
    )
    cv.ai_score = ai_score
    cv.ai_score_normalized = ai_score_normalized
    cv.ai_verdict = analysis.verdict
    cv.ai_verdict_summary = analysis.verdict_summary
    cv.ai_key_strength = analysis.key_strength
    cv.ai_key_risk = analysis.key_risk
    cv.ai_risk_mitigation = analysis.risk_mitigation


@celery.task(
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    name="app.modules.recruitment.tasks.analyze_interview_task",
)
def analyze_interview_task(self, interview_id: str, tenant_id: str) -> dict:
    """Run the AI interview analysis (R3a, FR-14..FR-16).

    Single LLM call returning the full ``InterviewAnalysisResult`` schema.
    Citations are written into ``ai_assessments``; process findings,
    blind spots, red flags and the verdict land in ``interviews.analysis_data``.
    Role-based filtering is applied at read time in
    ``service.get_interview``.
    """

    from app.modules.recruitment.consent_service import analysis_consent_gate

    refused = analysis_consent_gate(tenant_id, interview_id=interview_id)
    if refused is not None:
        return refused

    import asyncio
    import uuid

    from sqlalchemy import create_engine, delete, select
    from sqlalchemy.orm import Session

    from app.config import settings
    from app.core import ai_usage_hooks
    from app.modules.ai.llm_client import generate_json
    from app.modules.recruitment.ai_service import RECRUITMENT_MAX_TOKENS
    from app.modules.recruitment.analysis_language import (
        resolve_analysis_language_sync,
    )
    from app.modules.recruitment.common import normalize_competence_id
    from app.modules.recruitment.models import (
        AIAnalysisRun,
        AIAssessment,
        Candidate,
        CandidateVacancy,
        Interview,
        InterviewSegment,
        Vacancy,
        VacancyProfile,
    )
    from app.modules.recruitment.prompts_interview import (
        INTERVIEW_ANALYSIS_SYSTEM_PROMPT,
        InterviewAnalysisResult,
        build_interview_analysis_prompt,
        check_analysis_citations,
    )
    from app.modules.recruitment.resume_presence import (
        latest_resume_text_sync,
        load_parsed_resume_sync,
    )

    sync_url = settings.database_url.replace("+asyncpg", "+psycopg2")
    engine = create_engine(sync_url)

    try:
        with Session(engine) as db:
            interview = db.get(Interview, uuid.UUID(interview_id))
            # HRP-492: both of these return before ``pending_run`` is
            # even looked up, and both are terminal — the stamped row
            # would sit in flight forever behind them.
            if not interview:
                logger.error("Interview %s not found", interview_id)
                _fail_inflight_full_run(
                    db,
                    uuid.UUID(tenant_id),
                    uuid.UUID(interview_id),
                    "Interview not found",
                )
                db.commit()
                return {"status": "error", "error": "Interview not found"}
            if not interview.transcript:
                interview.analysis_status = "failed"
                interview.analysis_error = "Transcript missing"
                _fail_inflight_full_run(
                    db, uuid.UUID(tenant_id), interview.id, "Transcript missing"
                )
                db.commit()
                return {"status": "failed", "error": "Transcript missing"}
            # HRP-992: stopped at pre-check, and no analysis enqueued since
            # (an enqueue clears the error) - a redelivered task stops here.
            from app.modules.recruitment.pre_check import REJECTION_CODES

            if (
                interview.analysis_status == "failed"
                and interview.analysis_error in REJECTION_CODES.values()
            ):
                logger.info(
                    "Interview %s was stopped at pre-check — skipping", interview_id
                )
                return {"status": "rejected", "interview_id": interview_id}

            interview.analysis_status = "processing"
            interview.analysis_error = None
            db.commit()

            ai_usage_hooks.bind(
                tenant_id=interview.tenant_id,
                action="recruitment.analyze_interview",
                entity_type="interview",
                entity_id=interview.id,
                work_unit_id=ai_usage_hooks.work_unit_id_or(interview.id),
            )

            # HRP-270: locate the in-flight AIAnalysisRun so the cancel
            # endpoint + InFlightCard can track which stage we're in. We
            # also include ``cancelled`` in the WHERE so the worker
            # honours a cancel that landed between enqueue and pickup.
            # HRP-492: every enqueue path now stamps the row up front
            # (top-up in ``enqueue_topup_to_full``, everything else in
            # ``enqueue_analyze``), but the lookup stays best-effort —
            # runs enqueued before that change are still in flight on
            # upgraded installs, and they have no row. Keyed on the
            # interview like the stamp and the finalizer — another
            # interview's run on the same pair is somebody else's.
            pending_run = db.execute(
                select(AIAnalysisRun)
                .where(
                    AIAnalysisRun.tenant_id == uuid.UUID(tenant_id),
                    AIAnalysisRun.candidate_vacancy_id
                    == interview.candidate_vacancy_id,
                    AIAnalysisRun.interview_id == interview.id,
                    AIAnalysisRun.mode == "full",
                    AIAnalysisRun.status.in_(("pending", "processing", "cancelled")),
                )
                .order_by(AIAnalysisRun.created_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            if pending_run is not None:
                ai_usage_hooks.bind(user_id=pending_run.created_by_id)
                if pending_run.supersedes_id is not None:
                    # A top-up run (``enqueue_topup_to_full``) is billed
                    # under its own price-list code.
                    ai_usage_hooks.bind(action="recruitment.analyze_topup_to_full")
                if pending_run.status == "cancelled":
                    logger.info(
                        "Full analysis run %s already cancelled — skipping",
                        pending_run.id,
                    )
                    # Roll back the interview.analysis_status='processing'
                    # write committed above so the recruiter can retry
                    # without hitting the in-flight guard.
                    interview.analysis_status = "not_started"
                    db.commit()
                    return {"status": "cancelled", "run_id": str(pending_run.id)}
                pending_run.status = "processing"
                pending_run.current_stage = "pre_check"
                db.commit()

            # HRP-252 (D4) + HRP-276 (C2) + HRP-264 review-fix: demo
            # kill-switch is opt-in. Credits + concurrent-session cap
            # are the primary regulators; the panic-button only fires
            # when an operator explicitly flips DEMO_AI_KILLSWITCH on.
            from app.config import settings
            from app.modules.company.models import Tenant

            tenant_row = db.get(Tenant, uuid.UUID(tenant_id))
            if (
                tenant_row is not None
                and tenant_row.is_demo
                and settings.demo_ai_killswitch
            ):
                # HRP-270 review: the killswitch path writes seed data
                # onto the Interview row but never touched the
                # AIAnalysisRun. Without finalising the run row here
                # the InFlightCard polls forever for a demo top-up.
                if pending_run is not None:
                    # HRP-423: archive prior active runs and flush
                    # before this row turns ``completed`` — the
                    # partial unique index
                    # ``uq_ai_analysis_runs_active_per_cv`` is checked
                    # per statement.
                    from datetime import UTC

                    prior_active = (
                        db.execute(
                            select(AIAnalysisRun).where(
                                AIAnalysisRun.tenant_id == uuid.UUID(tenant_id),
                                AIAnalysisRun.candidate_vacancy_id
                                == pending_run.candidate_vacancy_id,
                                AIAnalysisRun.id != pending_run.id,
                                AIAnalysisRun.archived_at.is_(None),
                                AIAnalysisRun.status == "completed",
                            )
                        )
                        .scalars()
                        .all()
                    )
                    now = datetime.now(UTC)
                    for p in prior_active:
                        p.archived_at = now
                        p.replaced_by_id = pending_run.id
                    db.flush()
                    pending_run.status = "completed"
                    pending_run.current_stage = None
                    db.commit()
                return _apply_demo_killswitch_analysis(
                    db, interview, uuid.UUID(tenant_id)
                )

            cv = db.get(CandidateVacancy, interview.candidate_vacancy_id)
            vacancy = db.get(Vacancy, cv.vacancy_id) if cv else None
            profile = (
                db.execute(
                    select(VacancyProfile).where(
                        VacancyProfile.vacancy_id == cv.vacancy_id
                    )
                ).scalar_one_or_none()
                if cv
                else None
            )
            candidate = db.get(Candidate, cv.candidate_id) if cv else None
            # HRP-704: shared loader — without the ``file_type`` filter this
            # fed the audio row's ``parsed_data`` in as the resume summary.
            latest_resume = (
                load_parsed_resume_sync(db, tenant_id, candidate.id)
                if candidate
                else None
            )
            candidate_name = _candidate_name(candidate)

            # HRP-992: the pre-check gates, before anything is spent. The
            # transcript is what the run analyses: a rejected one stops it.
            # The language gate catches speech recognised under the wrong
            # language hint, so only a transcript the recogniser produced
            # is asked it: text pasted, uploaded or typed in was never
            # recognised, and the model reads it in any language.
            recognised = (
                interview.transcription_provider is not None
                and interview.transcription_provider not in _NOT_RECOGNISED
                and interview.type != "text_transcript"
            )
            rejection = _pre_check(
                db,
                tenant_id,
                interview.transcript,
                ("transcript_usable", "language_matches")
                if recognised
                else ("transcript_usable",),
            )
            if rejection is not None:
                return _stop_at_pre_check(
                    db, tenant_id, pending_run, rejection, interview=interview, cv=cv
                )
            # The resume is only context here: one that is not a résumé is
            # left out of the prompt and the run goes on, paid as it is;
            # the record tells the reader why the analysis had no resume.
            resume_skipped = (
                _pre_check(
                    db,
                    tenant_id,
                    latest_resume_text_sync(db, tenant_id, candidate.id),
                    ("is_resume",),
                )
                if candidate
                else None
            )
            if resume_skipped is not None:
                latest_resume = None
            pre_check_record = (
                {"resume_skipped": resume_skipped} if resume_skipped else None
            )

            profile_competences = (
                (profile.profile_data or {}).get("competences", []) or []
                if profile
                else []
            )

            segments = (
                db.execute(
                    select(InterviewSegment)
                    .where(InterviewSegment.interview_id == interview.id)
                    .order_by(InterviewSegment.start_sec.asc())
                )
                .scalars()
                .all()
            )
            segments_payload = [
                {
                    "id": str(s.id),
                    "speaker": s.speaker,
                    "start_sec": s.start_sec,
                    "end_sec": s.end_sec,
                    "text": s.text,
                }
                for s in segments
            ]

            from app.modules.recruitment.resume_analysis_service import (
                transcript_hash,
            )

            analysed_transcript = interview.transcript or ""
            # HRP-492: recorded on the run so the "transcript updated"
            # banner compares against exactly what the model read.
            analysed_transcript_hash = transcript_hash(analysed_transcript)
            prompt = build_interview_analysis_prompt(
                vacancy_title=(vacancy.title if vacancy else ""),
                analysis_language=resolve_analysis_language_sync(
                    db, tenant_id, vacancy
                ),
                profile_competences=profile_competences,
                transcript=analysed_transcript,
                segments=segments_payload,
                candidate_name=candidate_name,
                resume_summary=(str(latest_resume)[:4000] if latest_resume else None),
            )

            from app.modules.ai.model_catalog_service import (
                resolve_dispatch_model_sync,
            )
            from app.modules.ai.providers import resolve_generation_target_sync

            # HRP-987: resolved before the stage bump - a model refused
            # with no replacement fails pre-LLM, where cancel still refunds.
            creds = resolve_generation_target_sync(db, interview.tenant_id, None)
            # HRP-500 (review #5): this worker holds a sync Session, so
            # llm_client cannot run the catalog kill-switch for it —
            # resolve the dispatched id here instead.
            model = resolve_dispatch_model_sync(db, creds.model)

            if pending_run is not None:
                # HRP-270: ``competences`` is the first LLM-spending
                # stage — cancel post-bump refunds 0%.
                pending_run.current_stage = "competences"
                db.commit()

            analysis_raw = asyncio.run(
                generate_json(
                    prompt=prompt,
                    system=INTERVIEW_ANALYSIS_SYSTEM_PROMPT,
                    schema=InterviewAnalysisResult,
                    temperature=0.2,
                    max_tokens=RECRUITMENT_MAX_TOKENS,
                    credentials=creds,
                    model=model,
                )
            )
            assert isinstance(analysis_raw, InterviewAnalysisResult)
            analysis: InterviewAnalysisResult = analysis_raw

            # HRP-270 review: re-read the run row under FOR UPDATE before
            # committing the completed payload. A cancel that landed
            # while the LLM call was in flight must not be silently
            # overwritten. ``pending_run`` may be None for the direct
            # full-mode path (no run row created) — in that case there
            # is nothing to cancel, fall through.
            if pending_run is not None:
                locked_run = db.execute(
                    select(AIAnalysisRun)
                    .where(AIAnalysisRun.id == pending_run.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if locked_run is None or locked_run.status == "cancelled":
                    logger.info(
                        "Full analysis run %s was cancelled mid-LLM — discarding worker output",
                        pending_run.id,
                    )
                    db.commit()
                    return {
                        "status": "cancelled",
                        "run_id": str(pending_run.id),
                    }

            # HRP-979: consent withdrawn or candidate erased while the LLM
            # ran — the result is discarded, not written back.
            if _consent_withdrawn(db, tenant_id, interview.candidate_vacancy_id):
                from app.modules.recruitment.consent_service import (
                    _CONSENT_REQUIRED_MESSAGE,
                )

                interview.analysis_status = "failed"
                interview.analysis_error = _CONSENT_REQUIRED_MESSAGE
                _fail_inflight_full_run(
                    db, uuid.UUID(tenant_id), interview.id, _CONSENT_REQUIRED_MESSAGE
                )
                db.commit()
                return {"status": "failed", "error": "consent_required"}

            # HRP-981: a citation is kept only when its quote is really in
            # the segment it names; timecodes are re-read from that
            # segment. Everything below persists the checked result.
            checked = analysis.model_dump()
            citation_check = check_analysis_citations(
                checked, segments_payload, analysed_transcript
            )
            analysis = InterviewAnalysisResult.model_validate(checked)
            if citation_check["dropped"]:
                logger.warning(
                    "Interview %s: dropped %d of %d AI citations not found in the transcript",
                    interview_id,
                    citation_check["dropped"],
                    citation_check["total"],
                )

            db.execute(
                delete(AIAssessment).where(
                    AIAssessment.interview_id == interview.id,
                    AIAssessment.tenant_id == uuid.UUID(tenant_id),
                )
            )

            for ca in analysis.competence_assessments:
                comp_uuid = normalize_competence_id(ca.competence_id)
                if comp_uuid is None:
                    continue
                db.add(
                    AIAssessment(
                        tenant_id=uuid.UUID(tenant_id),
                        interview_id=interview.id,
                        competence_id=comp_uuid,
                        score=ca.score,
                        status=ca.status,
                        citations=[c.model_dump() for c in ca.citations],
                        reasoning=ca.reasoning,
                    )
                )

            interview.analysis_data = {
                "data_completeness": analysis.data_completeness,
                "process_findings": [f.model_dump() for f in analysis.process_findings],
                "blind_spots": [b.model_dump() for b in analysis.blind_spots],
                "red_flags": [r.model_dump() for r in analysis.red_flags],
                # HRP-579 review fix: the verdict enum was never written
                # here, so the UI's verdict panel could not render at all.
                "verdict": analysis.verdict,
                "verdict_summary": analysis.verdict_summary,
                "key_strength": analysis.key_strength,
                "key_risk": analysis.key_risk,
                "risk_mitigation": analysis.risk_mitigation,
                "competence_assessments": [
                    a.model_dump() for a in analysis.competence_assessments
                ],
                "citation_check": citation_check,
            }
            if pre_check_record is not None:
                interview.analysis_data["pre_check"] = pre_check_record
            if pending_run is not None:
                # HRP-270: clear the active marker so the InFlightCard
                # disappears as soon as the row flips to completed.
                pending_run.current_stage = None

            interview.analysis_status = "completed"
            # HRP-275: bump the ETag-tracked version on the real path too
            # so cache-hit (``apply_cached_analysis``) and LLM-real-path
            # both invalidate ``If-None-Match`` polls identically. Prior
            # asymmetry left the real path serving 304s after the row
            # already changed underneath. Uses ``or 1`` to match every
            # other version writer in interview_service.py.
            interview.version = (interview.version or 1) + 1
            interviewer_id = interview.interviewer_id

            # HRP-204: mirror the full analysis as an ``AIAnalysisRun``
            # so the unified history endpoint sees resume-only AND full
            # runs in one timeline. The row is either an already-pending
            # top-up run (created by ``enqueue_topup_to_full`` — we
            # complete it in-place) or a fresh row stamped here for a
            # plain interview analyze.
            # SAVEPOINT: a mirror that fails inside Postgres must not take
            # the session down with it — the failure mark below and the
            # interview's staged verdict still have to commit.
            try:
                with db.begin_nested():
                    _finalize_full_analysis_run(
                        db,
                        tenant_id=uuid.UUID(tenant_id),
                        interview=interview,
                        cv=cv,
                        candidate_name=candidate_name,
                        analysis=analysis,
                        analysed_transcript_hash=analysed_transcript_hash,
                        had_resume=bool(latest_resume),
                        citation_check=citation_check,
                        pre_check_record=pre_check_record,
                    )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "AIAnalysisRun mirror failed for interview %s",
                    interview_id,
                )
                # HRP-492: the analysis itself landed on the interview,
                # but the row that records it did not. Leaving it in
                # flight would hide the result the recruiter just paid
                # for behind a progress banner that never resolves.
                _fail_inflight_full_run(
                    db,
                    uuid.UUID(tenant_id),
                    interview.id,
                    "analysis completed but the run record could not be written",
                )
                db.commit()

            # HRP-252 (D4): persist the analysis under
            # sha256(transcript + profile.id + profile.version) so a
            # subsequent rerun on an untouched input short-circuits via
            # ``enqueue_analyze_or_cached`` — no LLM call, no credits.
            try:
                from app.modules.recruitment.analysis_cache_service import (
                    compute_cache_key_for_interview_sync,
                    store_cached_analysis_sync,
                )

                cache_key = compute_cache_key_for_interview_sync(
                    db, uuid.UUID(tenant_id), interview
                )
                if cache_key is not None:
                    assessments_payload = [
                        {
                            "competence_id": str(
                                normalize_competence_id(ca.competence_id)
                            ),
                            "score": ca.score,
                            "status": ca.status,
                            "citations": [c.model_dump() for c in ca.citations],
                            "reasoning": ca.reasoning,
                        }
                        for ca in analysis.competence_assessments
                        if normalize_competence_id(ca.competence_id) is not None
                    ]
                    store_cached_analysis_sync(
                        db,
                        uuid.UUID(tenant_id),
                        cache_key,
                        interview.analysis_data,
                        assessments_payload,
                        candidate_vacancy_id=interview.candidate_vacancy_id,
                    )
            except Exception:  # noqa: BLE001
                logger.exception("analysis cache store failed for %s", interview_id)

            db.commit()
            # HRP-205 REDO: auto-cover interview questions whose competence
            # was actually assessed in this transcript. Best-effort — a
            # failure here must never mark the analysis itself as failed.
            try:
                from app.modules.recruitment.question_service import (
                    auto_cover_questions_sync,
                )

                assessed_ids = {
                    comp_id
                    for ca in analysis.competence_assessments
                    if ca.status == "assessed"
                    and (comp_id := normalize_competence_id(ca.competence_id))
                    is not None
                }
                covered = auto_cover_questions_sync(
                    db,
                    uuid.UUID(tenant_id),
                    interview.candidate_vacancy_id,
                    assessed_ids,
                )
                if covered:
                    logger.info(
                        "Interview %s: auto-covered %d question(s)",
                        interview_id,
                        covered,
                    )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "question auto-cover failed for interview %s", interview_id
                )
            # R4c N-06 / HRP-494: notify the interviewer + recruiter
            # (admin fan-out) under the full-analysis code, with the
            # candidate's name and a deep link into AI Insights.
            _notify_analysis_result(
                db,
                tenant_id=uuid.UUID(tenant_id),
                cv=cv,
                mode="full",
                ok=True,
                candidate_name=candidate_name,
                recipient_ids=[interviewer_id] if interviewer_id else [],
                extra={
                    "interview_id": interview_id,
                    "verdict": analysis.verdict,
                },
            )
            logger.info("Interview %s analyzed", interview_id)
            return {
                "status": "completed",
                "interview_id": interview_id,
                "competences": len(analysis.competence_assessments),
            }

    except Exception as exc:
        logger.exception("analyze_interview_task failed for %s", interview_id)
        # HRP-987: a model refused with no replacement refuses the same way
        # on every attempt - this one is the last.
        model_refused = getattr(exc, "code", None) == "ai_model_unavailable"
        try:
            with Session(engine) as db:
                row = db.get(Interview, uuid.UUID(interview_id))
                if row:
                    row.analysis_status = "failed"
                    row.analysis_error = str(exc)[:1000]
                    db.commit()
                    # HRP-494: tell the recruiter the 40-cr run died —
                    # only on the final attempt, so two retries do not
                    # send three identical failure emails.
                    if self.request.retries >= self.max_retries or model_refused:
                        # HRP-492: same guard closes the run row. An
                        # earlier attempt must leave it in flight — the
                        # retry picks the row back up by its pending /
                        # processing status, and the card should keep
                        # showing progress while that is still true.
                        _fail_inflight_full_run(
                            db,
                            uuid.UUID(tenant_id),
                            uuid.UUID(interview_id),
                            str(exc),
                        )
                        db.commit()
                        _notify_analysis_result(
                            db,
                            tenant_id=uuid.UUID(tenant_id),
                            cv=db.get(CandidateVacancy, row.candidate_vacancy_id),
                            mode="full",
                            ok=False,
                            candidate_name=_candidate_name_for_cv(
                                db, row.candidate_vacancy_id
                            ),
                            recipient_ids=[row.interviewer_id],
                            extra={"error": str(exc)[:200]},
                        )
        except Exception:
            logger.exception(
                "Failed to mark interview %s analysis as failed", interview_id
            )
        if model_refused:
            raise exc
        raise self.retry(exc=exc)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# analyze_resume_only_task (HRP-204)
# ---------------------------------------------------------------------------


@celery.task(
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    name="app.modules.recruitment.tasks.analyze_resume_only_task",
)
def analyze_resume_only_task(self, run_id: str, tenant_id: str) -> dict:
    """Run a resume-only (pre-interview) AI analysis (HRP-204).

    The run row was created in ``resume_analysis_service.enqueue_resume_only``
    in status ``pending``; this task transitions it to
    ``processing → completed/failed`` and writes the LLM payload into
    ``analysis_data``. Four-of-six pipeline stages execute (Pre-check,
    Competences, Blind spots, Verdict); Citations + Process analysis
    are skipped — no transcript available.

    The verdict is post-processed: ``recommended`` (which the prompt
    forbids) is rewritten to ``needs_check`` with an audit entry.
    """

    from app.modules.recruitment.consent_service import analysis_consent_gate

    refused = analysis_consent_gate(tenant_id, run_id=run_id)
    if refused is not None:
        return refused

    import asyncio
    import uuid
    from datetime import UTC

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.config import settings
    from app.core import ai_usage_hooks
    from app.modules.ai.llm_client import generate_json
    from app.modules.recruitment.ai_service import RECRUITMENT_MAX_TOKENS
    from app.modules.recruitment.analysis_language import (
        resolve_analysis_language_sync,
    )
    from app.modules.recruitment.models import (
        AIAnalysisRun,
        Candidate,
        CandidateFile,
        CandidateVacancy,
        Vacancy,
        VacancyProfile,
    )
    from app.modules.recruitment.prompts_interview import (
        RESUME_ONLY_ANALYSIS_SYSTEM_PROMPT,
        ResumeOnlyAnalysisResult,
        build_resume_only_analysis_prompt,
    )
    from app.modules.recruitment.resume_analysis_service import (
        apply_resume_only_verdict_guard,
    )
    from app.modules.recruitment.resume_presence import load_parsed_resume_sync

    sync_url = settings.database_url.replace("+asyncpg", "+psycopg2")
    engine = create_engine(sync_url)

    try:
        with Session(engine) as db:
            run = db.get(AIAnalysisRun, uuid.UUID(run_id))
            if run is None:
                logger.error("AIAnalysisRun %s not found", run_id)
                return {"status": "error", "error": "Run not found"}

            # HRP-270: respect a cancel between enqueue and task pickup.
            if run.status == "cancelled":
                logger.info("Resume-only run %s already cancelled — skipping", run_id)
                return {"status": "cancelled", "run_id": run_id}
            # HRP-992: a run the pre-check stopped is final - a redelivered
            # task must not analyse it, or refund it, a second time. (Other
            # failures stay retryable: the retry re-enters a failed run.)
            if (run.analysis_data or {}).get("pre_check"):
                logger.info(
                    "Resume-only run %s was stopped at pre-check — skipping", run_id
                )
                return {"status": "rejected", "run_id": run_id}

            run.status = "processing"
            run.current_stage = "pre_check"
            run.error_message = None
            db.commit()

            ai_usage_hooks.bind(
                tenant_id=uuid.UUID(tenant_id),
                user_id=run.created_by_id,
                action="recruitment.analyze_resume_only",
                entity_type="candidate_vacancy",
                entity_id=run.candidate_vacancy_id,
                work_unit_id=ai_usage_hooks.work_unit_id_or(run.id),
            )

            cv = db.get(CandidateVacancy, run.candidate_vacancy_id)
            if cv is None:
                run.status = "failed"
                run.error_message = "candidate_vacancy missing"
                db.commit()
                return {"status": "failed", "error": "cv missing"}

            vacancy = db.get(Vacancy, cv.vacancy_id) if cv else None
            profile = (
                db.get(VacancyProfile, run.vacancy_profile_id)
                if run.vacancy_profile_id
                else None
            )
            candidate = db.get(Candidate, cv.candidate_id) if cv else None
            resume = (
                db.get(CandidateFile, run.candidate_file_id)
                if run.candidate_file_id
                else None
            )
            # HRP-443: a resume entered by hand has no file — the HRP-704
            # loader reads the parsed resume kept on the candidate card.
            parsed_resume = resume.parsed_data if resume is not None else None
            if parsed_resume is None and candidate is not None:
                parsed_resume = load_parsed_resume_sync(db, tenant_id, candidate.id)
            if profile is None or not parsed_resume or candidate is None:
                run.status = "failed"
                run.error_message = "missing inputs (profile/resume/candidate)"
                db.commit()
                return {"status": "failed", "error": "missing inputs"}

            # HRP-992: a resume entered by hand has no text to judge - and
            # is a resume by construction. The language is not asked of a
            # resume: the model reads one in any language.
            if resume is not None:
                rejection = _pre_check(db, tenant_id, resume.raw_text, ("is_resume",))
                if rejection is not None:
                    return _stop_at_pre_check(
                        db, tenant_id, run, rejection, interview=None, cv=cv
                    )

            candidate_name = _candidate_name(candidate)

            profile_competences = (profile.profile_data or {}).get(
                "competences", []
            ) or []

            prompt = build_resume_only_analysis_prompt(
                vacancy_title=(vacancy.title if vacancy else ""),
                analysis_language=resolve_analysis_language_sync(
                    db, tenant_id, vacancy
                ),
                profile_competences=profile_competences,
                parsed_resume=parsed_resume,
                resume_raw_text=resume.raw_text if resume is not None else None,
                candidate_name=candidate_name,
            )

            from app.modules.ai.model_catalog_service import (
                resolve_dispatch_model_sync,
            )
            from app.modules.ai.providers import resolve_generation_target_sync

            # HRP-987: resolved before the stage bump - a model refused
            # with no replacement fails pre-LLM, where cancel still refunds.
            creds = resolve_generation_target_sync(db, run.tenant_id, None)
            # HRP-500 (review #5): sync Session — llm_client cannot apply
            # the catalog kill-switch here, so resolve the dispatched id
            # up front.
            model = resolve_dispatch_model_sync(db, creds.model)

            # HRP-270: each stage commit is a checkpoint for the cancel
            # endpoint's refund decision. ``competences`` is the first
            # LLM-spending stage — once we land here, no refund.
            run.current_stage = "competences"
            db.commit()

            analysis_raw = asyncio.run(
                generate_json(
                    prompt=prompt,
                    system=RESUME_ONLY_ANALYSIS_SYSTEM_PROMPT,
                    schema=ResumeOnlyAnalysisResult,
                    temperature=0.2,
                    max_tokens=RECRUITMENT_MAX_TOKENS,
                    credentials=creds,
                    model=model,
                )
            )
            assert isinstance(analysis_raw, ResumeOnlyAnalysisResult)
            analysis: ResumeOnlyAnalysisResult = analysis_raw

            # HRP-270 review: re-read the row under FOR UPDATE before
            # writing the completed payload — a cancel that landed
            # while the LLM call was in flight must not be silently
            # overwritten by the worker's stale in-memory copy.
            from sqlalchemy import select as _select_for_cancel_check

            locked = db.execute(
                _select_for_cancel_check(AIAnalysisRun)
                .where(AIAnalysisRun.id == run.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if locked is None or locked.status == "cancelled":
                logger.info(
                    "Resume-only run %s was cancelled mid-LLM — discarding worker output",
                    run_id,
                )
                db.commit()
                return {"status": "cancelled", "run_id": run_id}
            # HRP-979: consent withdrawn or candidate erased mid-LLM.
            if _consent_withdrawn(db, tenant_id, run.candidate_vacancy_id):
                from app.modules.recruitment.consent_service import (
                    _CONSENT_REQUIRED_MESSAGE,
                )

                locked.status = "failed"
                locked.error_message = _CONSENT_REQUIRED_MESSAGE
                locked.current_stage = None
                db.commit()
                return {"status": "failed", "error": "consent_required"}

            final_verdict, overridden = apply_resume_only_verdict_guard(
                analysis.verdict
            )

            # Aggregate AI score — mean of assessed competences' scores
            # on the canonical 0..1 scale (each score is clamped at
            # ingestion by the ``ResumeOnlyCompetenceAssessment``
            # validator; the mean is clamped again as belt-and-braces).
            # HRP-493 (task 1): when nothing scored, inherit the prior
            # completed run's aggregate rather than blanking the column.
            from app.modules.recruitment.resume_analysis_service import (
                aggregate_ai_score_sync,
            )

            scores = [
                ca.score
                for ca in analysis.competence_assessments
                if ca.score is not None
            ]
            ai_score = aggregate_ai_score_sync(
                db,
                uuid.UUID(tenant_id),
                run.candidate_vacancy_id,
                scores,
                exclude_run_id=run.id,
            )

            # Archive any prior active run for the same pair so the
            # candidate list never reads two active rows. This must
            # happen — and flush — BEFORE this run turns ``completed``:
            # ``uq_ai_analysis_runs_active_per_cv`` is a non-deferrable
            # partial unique index (``archived_at IS NULL AND
            # status='completed'``) checked per statement, and the
            # UPDATE order inside a single flush is not guaranteed.
            from sqlalchemy import select

            prior = (
                db.execute(
                    select(AIAnalysisRun).where(
                        AIAnalysisRun.tenant_id == uuid.UUID(tenant_id),
                        AIAnalysisRun.candidate_vacancy_id == run.candidate_vacancy_id,
                        AIAnalysisRun.id != run.id,
                        AIAnalysisRun.archived_at.is_(None),
                        AIAnalysisRun.status == "completed",
                    )
                )
                .scalars()
                .all()
            )
            now = datetime.now(UTC)
            for p in prior:
                p.archived_at = now
                p.replaced_by_id = run.id
            db.flush()

            run.data_completeness = analysis.data_completeness
            run.verdict = final_verdict
            run.verdict_summary = analysis.verdict_summary
            run.key_strength = analysis.key_strength
            run.key_risk = analysis.key_risk
            run.risk_mitigation = analysis.risk_mitigation
            run.recommendation_for_next_step = analysis.recommendation_for_next_step
            run.ai_score = ai_score
            run.status = "completed"
            run.current_stage = None
            run.analysis_data = {
                "mode": "resume_only",
                "data_completeness": analysis.data_completeness,
                "competence_assessments": [
                    ca.model_dump() for ca in analysis.competence_assessments
                ],
                "blind_spots": [b.model_dump() for b in analysis.blind_spots],
                "red_flags": [r.model_dump() for r in analysis.red_flags],
                "verdict": final_verdict,
                "verdict_summary": analysis.verdict_summary,
                "key_strength": analysis.key_strength,
                "key_risk": analysis.key_risk,
                "risk_mitigation": analysis.risk_mitigation,
                "recommendation_for_next_step": (analysis.recommendation_for_next_step),
                "validator_overrode_recommended": overridden,
            }

            # HRP-274: surface the raw 0..1 mean alongside its rebase
            # onto the tenant's active scale (identity fallback when no
            # scale is configured), mirroring the full-mode finalizer.
            # ScaleConfig is looked up here (not at task-import time) so
            # a tenant that flips its active scale between the
            # resume-only enqueue and the worker pickup always reads
            # the latest configuration.
            from app.modules.recruitment.models import ScaleConfig
            from app.modules.recruitment.score_normalization import (
                compute_normalized_ai_score,
            )

            active_scale = db.execute(
                select(ScaleConfig)
                .where(
                    ScaleConfig.tenant_id == uuid.UUID(tenant_id),
                    ScaleConfig.is_active.is_(True),
                )
                .order_by(ScaleConfig.updated_at.desc())
                .limit(1)
            ).scalar_one_or_none()
            ai_score_normalized = compute_normalized_ai_score(
                ai_score,
                active_scale.max_value if active_scale is not None else None,
            )

            # Mirror onto candidate_vacancies for cheap list reads.
            cv.ai_analysis_mode = "resume_only"
            cv.ai_data_completeness = analysis.data_completeness
            cv.ai_analysis_completed_at = now
            cv.ai_score = ai_score
            cv.ai_score_normalized = ai_score_normalized
            cv.ai_verdict = final_verdict
            cv.ai_verdict_summary = analysis.verdict_summary
            cv.ai_key_strength = analysis.key_strength
            cv.ai_key_risk = analysis.key_risk
            cv.ai_risk_mitigation = analysis.risk_mitigation
            cv.ai_readiness = "resume_only"

            db.commit()

            # HRP-494: notify the recruiter under the resume-only code —
            # real candidate name, and a deep link into the AI Insights
            # block for this exact vacancy.
            _notify_analysis_result(
                db,
                tenant_id=uuid.UUID(tenant_id),
                cv=cv,
                mode="resume_only",
                ok=True,
                candidate_name=candidate_name,
                recipient_ids=[run.created_by_id] if run.created_by_id else [],
                extra={"verdict": final_verdict},
            )

            logger.info(
                "Resume-only analysis %s completed (verdict=%s, override=%s)",
                run_id,
                final_verdict,
                overridden,
            )
            return {
                "status": "completed",
                "run_id": run_id,
                "verdict": final_verdict,
                "overridden_recommended": overridden,
            }

    except Exception as exc:
        logger.exception("analyze_resume_only_task failed for %s", run_id)
        # HRP-987: a model refused with no replacement refuses the same way
        # on every attempt - this one is the last.
        model_refused = getattr(exc, "code", None) == "ai_model_unavailable"
        closed = False
        try:
            with Session(engine) as db:
                from sqlalchemy import select as _select_failed_run

                row = db.execute(
                    _select_failed_run(AIAnalysisRun)
                    .where(AIAnalysisRun.id == uuid.UUID(run_id))
                    .with_for_update()
                ).scalar_one_or_none()
                # HRP-992 review: a run cancelled meanwhile, or one the
                # pre-check closed, is final - written over as failed it
                # would be retried, gated and refunded a second time.
                closed = row is not None and (
                    row.status == "cancelled"
                    or bool((row.analysis_data or {}).get("pre_check"))
                )
                if closed:
                    db.commit()
                elif row is not None:
                    row.status = "failed"
                    row.error_message = str(exc)[:1000]
                    db.commit()
                    # HRP-494: one failure notice, on the last attempt.
                    if self.request.retries >= self.max_retries or model_refused:
                        _notify_analysis_result(
                            db,
                            tenant_id=uuid.UUID(tenant_id),
                            cv=db.get(CandidateVacancy, row.candidate_vacancy_id),
                            mode="resume_only",
                            ok=False,
                            candidate_name=_candidate_name_for_cv(
                                db, row.candidate_vacancy_id
                            ),
                            recipient_ids=[row.created_by_id],
                            extra={"error": str(exc)[:200]},
                        )
        except Exception:
            logger.exception("Failed to mark resume-only run %s as failed", run_id)
        if closed:
            return {"status": "closed", "run_id": run_id}
        if model_refused:
            raise exc
        raise self.retry(exc=exc)
    finally:
        engine.dispose()
