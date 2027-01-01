"""HRP-252 (D4): ``DEMO_AI_KILLSWITCH`` short-circuits AI tasks for demo
tenants.

When ``settings.demo_ai_killswitch`` is True AND the interview belongs
to an ``is_demo`` tenant, the recruitment Celery tasks must NOT call
the real LLM / transcription providers. Instead they replay the seed
fixtures from ``app.modules.demo.seed_data``. Production tenants
always take the real path regardless of the flag.

The Celery tasks open their own sync DB session via ``create_engine``
on ``settings.database_url``, so we point that at the test database
just like ``test_recruitment_notifications.py`` does.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.config import settings as app_settings
from app.modules.company.models import Tenant
from app.modules.demo.seed_data import (
    DEMO_FIRST_SCREEN_CANDIDATE_EMAIL,
    ELENA_INTERVIEW_ANALYSIS,
)
from app.modules.recruitment.models import (
    AIAssessment,
    Candidate,
    CandidateVacancy,
    Interview,
    InterviewSegment,
    Vacancy,
)
from app.modules.recruitment.tasks import (
    analyze_interview_task,
    transcribe_interview_task,
)
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit._consent import sign_consent


async def _make_demo_setup(
    db: AsyncSession,
    *,
    is_demo: bool,
    candidate_email: str = DEMO_FIRST_SCREEN_CANDIDATE_EMAIL,
) -> Interview:
    """Build the minimum (Tenant, Vacancy, Candidate, Interview) row set."""
    from app.models import Person

    suffix = uuid.uuid4().hex[:6]
    tenant = Tenant(
        name=f"Demo {suffix}", slug=f"demo-{suffix}", is_demo=is_demo
    )
    db.add(tenant)
    await db.commit()
    await db.refresh(tenant)

    vacancy = Vacancy(
        tenant_id=tenant.id,
        title="Demo Vacancy",
        language="en",
    )
    db.add(vacancy)
    await db.commit()
    await db.refresh(vacancy)

    person = Person(
        email=candidate_email,
        first_name="Elena",
        last_name="Volkov",
    )
    db.add(person)
    await db.commit()
    await db.refresh(person)

    candidate = Candidate(
        tenant_id=tenant.id,
        person_id=person.id,
        full_name=f"{person.first_name} {person.last_name}",
        email=person.email,
    )
    db.add(candidate)
    await db.commit()
    await db.refresh(candidate)
    await sign_consent(db, tenant.id, candidate.id)  # HRP-979

    cv = CandidateVacancy(
        tenant_id=tenant.id,
        vacancy_id=vacancy.id,
        candidate_id=candidate.id,
    )
    db.add(cv)
    await db.commit()
    await db.refresh(cv)

    interview = Interview(
        tenant_id=tenant.id,
        candidate_vacancy_id=cv.id,
        transcript="Sample transcript for the demo interview.",
        transcription_status="completed",
        analysis_status="pending",
    )
    db.add(interview)
    await db.commit()
    await db.refresh(interview)
    return interview, tenant


async def _forget_person(db: AsyncSession, interview: Interview) -> None:
    """HRP-1422: a candidate added from a resume has no Person row."""
    await db.execute(
        update(Candidate)
        .where(
            Candidate.id.in_(
                select(CandidateVacancy.candidate_id).where(
                    CandidateVacancy.id == interview.candidate_vacancy_id
                )
            )
        )
        .values(person_id=None)
    )
    await db.commit()


@pytest.fixture
def killswitch_on(monkeypatch):
    """Flip the kill-switch flag and pin the sync engine to the test DB."""
    monkeypatch.setattr(app_settings, "demo_ai_killswitch", True)
    from tests.conftest import TEST_DB_URL

    monkeypatch.setattr(app_settings, "database_url", TEST_DB_URL)


@pytest.fixture
def killswitch_off(monkeypatch):
    monkeypatch.setattr(app_settings, "demo_ai_killswitch", False)
    from tests.conftest import TEST_DB_URL

    monkeypatch.setattr(app_settings, "database_url", TEST_DB_URL)


@pytest.mark.asyncio
async def test_analyze_killswitch_uses_seed_for_demo_tenant(
    db: AsyncSession, killswitch_on, monkeypatch
):
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    # HRP-980: the replay keeps only citations the transcript holds, so the
    # interview carries what the killswitch transcribe step writes — the
    # bundled Elena transcript and its segments.
    from app.modules.demo.seed_data import load_transcript, parse_transcript_segments

    interview.transcript = load_transcript()
    segments = [
        InterviewSegment(tenant_id=tenant.id, interview_id=interview.id, **row)
        for row in parse_transcript_segments(interview.transcript)
    ]
    db.add_all(segments)
    await db.commit()

    # ``generate_json`` must NOT be called when the kill-switch fires.
    def _explode(*args, **kwargs):
        raise AssertionError("generate_json should not be called under kill-switch")

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json", _explode
    )

    result = analyze_interview_task.run(str(interview.id), str(tenant.id))

    assert result["status"] == "completed"
    assert result.get("demo_killswitch") is True

    await db.commit()
    # The Celery task wrote through a separate sync engine; reload the
    # row in the async session so the identity-map cache does not hide
    # the kill-switch's writes.
    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.analysis_status == "completed"
    assert refreshed.analysis_data["verdict_summary"] == (
        ELENA_INTERVIEW_ANALYSIS["verdict_summary"]
    )

    # AIAssessment rows landed with non-empty citations — the acceptance
    # criterion explicitly requires the JSONB to be populated from seed.
    rows = (
        await db.execute(
            select(AIAssessment)
            .where(AIAssessment.interview_id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    assert rows, "AIAssessment rows must be seeded under killswitch"
    # Every competence the round actually scored quotes the transcript —
    # that is the acceptance criterion. HRP-657 added a ``not_covered``
    # cell to the fixture, and a competence the interview never reached
    # must carry no evidence at all: an empty citation list there is the
    # invariant, not a gap in the seed.
    scored = [r for r in rows if r.status == "assessed"]
    assert scored, "the seeded analysis scored nothing"
    assert all(r.citations for r in scored)
    assert all(not r.citations for r in rows if r.status != "assessed")
    # Each citation sits on the segment that holds its quote.
    by_id = {str(s.id): s for s in segments}
    for row in scored:
        for citation in row.citations:
            segment = by_id[citation["segment_id"]]
            assert citation["start_sec"] == segment.start_sec
            assert citation["quote"].casefold() in segment.text.casefold()


@pytest.mark.asyncio
async def test_killswitch_replay_onto_another_transcript_keeps_no_citations(
    db: AsyncSession, killswitch_on
):
    """HRP-980 / HRP-981: Elena's fixture replayed onto an interview whose
    transcript does not say any of it must not pretend it does."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)

    result = analyze_interview_task.run(str(interview.id), str(tenant.id))
    assert result["status"] == "completed"

    rows = (
        (
            await db.execute(
                select(AIAssessment)
                .where(AIAssessment.interview_id == interview.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert rows and all(not r.citations for r in rows)


@pytest.mark.asyncio
async def test_analyze_killswitch_does_not_fire_for_paid_tenant(
    db: AsyncSession, killswitch_on, monkeypatch
):
    interview, tenant = await _make_demo_setup(db, is_demo=False)

    sentinel = {"called": False}

    def _explode(*args, **kwargs):
        sentinel["called"] = True
        raise RuntimeError("real LLM call attempted — fine for this test")

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json", _explode
    )

    # The real path will fail (no profile, no LLM available) but the key
    # observation is that the kill-switch branch did NOT short-circuit —
    # the task tried to reach the LLM client because the tenant is not
    # ``is_demo``. The retry decorator may bubble the exception, so we
    # accept either a Celery retry or any unhandled raise here.
    with pytest.raises(Exception):  # noqa: BLE001, B017  # any error proves the real path was hit
        analyze_interview_task.run(str(interview.id), str(tenant.id))
    assert sentinel["called"] is True


@pytest.mark.asyncio
async def test_transcribe_killswitch_uses_bundled_transcript(
    db: AsyncSession, killswitch_on, monkeypatch
):
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    # Reset transcription to a pre-run state so the task replays it.
    interview.transcription_status = "pending"
    interview.transcript = None
    await db.commit()

    # Whisper/Deepgram providers must not even be looked up.
    def _explode(*args, **kwargs):
        raise AssertionError(
            "transcription provider must not be resolved under kill-switch"
        )

    monkeypatch.setattr(
        "app.modules.recruitment.transcription_service.get_transcription_chain_sync",
        _explode,
    )

    result = transcribe_interview_task.run(str(interview.id), str(tenant.id))
    assert result["status"] == "completed"
    assert result.get("demo_killswitch") is True

    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.transcription_status == "completed"
    assert refreshed.transcript
    assert refreshed.transcription_provider == "demo-killswitch"


@pytest.mark.asyncio
async def test_transcribe_killswitch_wipes_stale_segments(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """Killswitch transcribe must replace any existing InterviewSegment
    rows so ``analyze_interview_task`` doesn't see a transcript / segment
    mismatch from a prior real run.

    HRP-275: the replacement is the bundled transcript's own diarized
    lines — leaving none at all is what made the demo show a wall of
    text where the product shows speakers and timecodes.
    """
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    interview.transcription_status = "pending"
    interview.transcript = None
    await db.commit()

    for idx in range(3):
        db.add(
            InterviewSegment(
                tenant_id=tenant.id,
                interview_id=interview.id,
                speaker="A",
                start_sec=float(idx),
                end_sec=float(idx + 1),
                text=f"stale {idx}",
            )
        )
    await db.commit()

    def _explode(*args, **kwargs):
        raise AssertionError(
            "transcription provider must not be resolved under kill-switch"
        )

    monkeypatch.setattr(
        "app.modules.recruitment.transcription_service.get_transcription_chain_sync",
        _explode,
    )

    result = transcribe_interview_task.run(str(interview.id), str(tenant.id))
    assert result["status"] == "completed"

    segments = (
        (
            await db.execute(
                select(InterviewSegment)
                .where(InterviewSegment.interview_id == interview.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert not [s for s in segments if s.text.startswith("stale")], (
        "stale segments from a prior real run must not survive"
    )
    assert segments, "the bundled transcript is diarized — segments must land"
    # Two speakers, whatever the seed locale calls them: the de/ru
    # transcripts label them in their own language ("Kandidatin", a
    # Cyrillic "Interviewer"), so the labels are not something a test
    # may pin.
    assert len({s.speaker for s in segments}) == 2
    assert all(s.end_sec >= s.start_sec for s in segments)
    # Ordered by timecode, so the player's sync-scroll has a window.
    starts = [s.start_sec for s in sorted(segments, key=lambda s: s.start_sec)]
    assert starts == sorted(starts)


@pytest.mark.asyncio
async def test_killswitch_analysis_status_uses_real_vocabulary(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """``AIAssessment.status`` must speak the real Literal vocabulary
    (``assessed`` / ``insufficient`` / ``not_covered``), not the demo
    seed verdicts (``strong`` / ``partial`` / ``unknown``)."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("LLM must not be called")
        ),
    )

    analyze_interview_task.run(str(interview.id), str(tenant.id))

    rows = (
        await db.execute(
            select(AIAssessment)
            .where(AIAssessment.interview_id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    assert rows
    allowed = {"assessed", "insufficient", "not_covered"}
    for r in rows:
        assert r.status in allowed, (
            f"status {r.status!r} not in {allowed}; killswitch is still "
            "emitting seed-only vocabulary"
        )


@pytest.mark.asyncio
async def test_killswitch_analysis_findings_are_dict_shaped(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """`process_findings`/`blind_spots`/`red_flags` must be dicts so
    the HM-role filter and the frontend can call ``.get()`` on them."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("LLM must not be called")
        ),
    )

    analyze_interview_task.run(str(interview.id), str(tenant.id))

    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    data = refreshed.analysis_data or {}
    for key in ("process_findings", "blind_spots", "red_flags"):
        items = data.get(key) or []
        for item in items:
            assert isinstance(item, dict), (
                f"{key} item must be dict, got {type(item).__name__}"
            )


@pytest.mark.asyncio
async def test_killswitch_competence_namespace_matches_real_path(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """The competence_id minted by the killswitch must match the UUID
    a VacancyProfile slug would produce, so the Compact matrix
    (HRP-265) and the canvas API can join AIAssessment rows to the
    vacancy profile columns. HRP-275 wired ``competence_id`` slugs into
    the seed fixtures specifically to close this gap — the old killswitch
    minted a UUID from the human-readable label and the matrix lookup
    silently fell through to ``ai_status='missing'``."""
    from app.modules.recruitment.common import normalize_competence_id

    interview, tenant = await _make_demo_setup(db, is_demo=True)

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("LLM must not be called")
        ),
    )
    analyze_interview_task.run(str(interview.id), str(tenant.id))

    rows = (
        await db.execute(
            select(AIAssessment)
            .where(AIAssessment.interview_id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    assert rows

    # Elena seed uses ``python-advanced`` as the first competence slug
    # — same value VacancyProfile records — so the UUIDs must match.
    expected = normalize_competence_id("python-advanced")
    assert expected is not None
    assert any(r.competence_id == expected for r in rows)

    # And the human-readable label must NOT collide — proves the
    # killswitch is keying off the slug, not the label.
    label_uuid = normalize_competence_id("Python (advanced)")
    assert label_uuid is not None
    assert label_uuid != expected
    assert not any(r.competence_id == label_uuid for r in rows)


@pytest.mark.asyncio
async def test_killswitch_bumps_interview_version(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """HRP-275 Bug #4: every analyze path must bump ``interview.version``
    so an ETag re-poll sees fresh data. The cache-hit branch
    (``apply_cached_analysis``) was already bumping; the killswitch and
    real-LLM paths now have to match — otherwise the UI sticks on a 304
    after a kill-switch replay clobbered ``analysis_data`` underneath.

    The starting version is pinned explicitly (rather than read off the
    fresh row) so the test fails if the production idiom ever drifts
    between ``or 0`` and ``or 1`` — both produce 1 from a None baseline
    and the assertion would silently mask the divergence otherwise."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    interview.version = 5
    await db.commit()

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("LLM must not be called")
        ),
    )

    analyze_interview_task.run(str(interview.id), str(tenant.id))

    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.version == 6


@pytest.mark.asyncio
async def test_killswitch_analyze_sends_notification(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """Killswitch must still fire N-06 analysis_ready so the demo user
    sees feedback in the activity timeline."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    await _forget_person(db, interview)

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("LLM must not be called")
        ),
    )

    calls: list[dict] = []

    def _capture_notify(*_args, **kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(
        "app.modules.recruitment.notifications.notify_sync", _capture_notify
    )

    analyze_interview_task.run(str(interview.id), str(tenant.id))

    (call,) = [
        c for c in calls if c.get("event") == "recruitment.interview.analysis_ready"
    ]
    # HRP-1422: the bell reads "AI analysis ready: <name>", not just "ready".
    assert call["context"]["candidate_name"] == "Elena Volkov"


@pytest.mark.asyncio
async def test_analyze_leaves_killswitch_path_when_env_flag_off(
    db: AsyncSession, killswitch_off, monkeypatch
):
    """HRP-264 review: with ``DEMO_AI_KILLSWITCH=false`` (the new
    product default), demo tenants do NOT short-circuit into the seed
    analysis. Credits + concurrent-session cap regulate spend instead.

    We don't drive the task to completion — once we've proven the
    killswitch shortcut was skipped (no ``demo_killswitch=True`` in
    the result), the rest of the LLM pipeline is covered by the
    paid-tenant tests.
    """
    interview, tenant = await _make_demo_setup(db, is_demo=True)

    reached_llm: list[bool] = []

    def _capture(*args, **kwargs):
        # Sync mock — gets called BEFORE asyncio.run wraps it, so the
        # record lands deterministically. The raise ensures the task's
        # outer try/except marks the run as failed without driving the
        # whole LLM pipeline.
        reached_llm.append(True)
        raise RuntimeError(
            "stop here — proves we left the killswitch path"
        )

    monkeypatch.setattr("app.modules.ai.llm_client.generate_json", _capture)

    with pytest.raises(Exception):  # noqa: BLE001, B017
        analyze_interview_task.run(str(interview.id), str(tenant.id))
    assert reached_llm, "expected the real LLM call when killswitch is off"


@pytest.mark.asyncio
async def test_transcribe_leaves_killswitch_path_when_env_flag_off(
    db: AsyncSession, killswitch_off, monkeypatch
):
    """HRP-264 review mirror for transcribe — confirm the killswitch
    seed shortcut is bypassed when the env flag is off. We don't drive
    the real provider (demo interviews in the fixture have no file_id,
    so the task fails earlier with "Object storage unavailable"); the
    observation that matters is ``demo_killswitch`` is NOT in the
    response."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    interview.transcription_status = "pending"
    interview.transcript = None
    await db.commit()

    result = transcribe_interview_task.run(str(interview.id), str(tenant.id))
    assert result.get("demo_killswitch") is not True, (
        "killswitch shortcut should be skipped when DEMO_AI_KILLSWITCH=false"
    )


@pytest.mark.asyncio
async def test_killswitch_transcribe_sends_notification(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """Killswitch transcribe must still fire N-05 transcript_ready."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    await _forget_person(db, interview)
    interview.transcription_status = "pending"
    interview.transcript = None
    await db.commit()

    calls: list[dict] = []

    def _capture_notify(*_args, **kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(
        "app.modules.recruitment.notifications.notify_sync", _capture_notify
    )

    transcribe_interview_task.run(str(interview.id), str(tenant.id))

    (call,) = [
        c for c in calls if c.get("event") == "recruitment.interview.transcript_ready"
    ]
    # HRP-1422: the bell reads "Transcript ready: <name>", not "... None".
    assert call["context"]["candidate_name"] == "Elena Volkov"


@pytest.mark.asyncio
async def test_killswitch_transcribe_chains_the_analysis(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """HRP-275 retest: on the demo the analysis never started.

    A recording uploaded with "transcribe & analyze" chains the analyze
    hop from the transcribe task. The kill-switch branch used to return
    before that block, so on a demo tenant transcription finished and
    nothing followed — the interview page showed a transcript and an AI
    analysis that stayed empty. The one-shot ``auto_process`` flag was
    never consumed either, so a later manual re-transcribe would have
    fired a billed analysis from stale upload intent.
    """
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    interview.transcription_status = "pending"
    interview.transcript = None
    interview.auto_process = True
    await db.commit()

    hops: list[str] = []

    def _capture_chain(interview_id: str, tenant_id: str, step: str) -> bool:
        hops.append(step)
        return True

    monkeypatch.setattr(
        "app.modules.recruitment.tasks.analysis.auto_chain_step", _capture_chain
    )

    result = transcribe_interview_task.run(str(interview.id), str(tenant.id))
    assert result.get("demo_killswitch") is True
    assert hops == ["analyze"]

    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.auto_process is False, "the flag is one-shot"


def _notice_that_breaks_the_transaction(db, **_kwargs):
    """The first recipient's row is committed, the second one's query fails."""
    from sqlalchemy import text

    db.commit()
    db.execute(text("SELECT 1/0"))


def _notice_that_loses_the_database(db, **_kwargs):
    """The connection drops and the next one is refused."""
    from sqlalchemy import event, text

    def _refused(*_args):
        raise ConnectionError("database is gone")

    db.commit()
    event.listen(db.get_bind(), "do_connect", _refused)
    db.connection().invalidate()
    db.rollback()
    db.execute(text("SELECT 1"))


_BROKEN_NOTICES = pytest.mark.parametrize(
    "notice",
    [_notice_that_breaks_the_transaction, _notice_that_loses_the_database],
)


@pytest.mark.asyncio
async def test_a_failed_notice_does_not_undo_the_transcript(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """HRP-1422: a query that failed inside the notice aborted the task's
    transaction; its next query then marked the finished transcript failed
    and retried it - recognised, and billed, a second time."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    interview.transcription_status = "pending"
    interview.transcript = None
    interview.auto_process = True
    await db.commit()
    monkeypatch.setattr(
        "app.modules.recruitment.notifications.notify_sync",
        _notice_that_breaks_the_transaction,
    )
    hops: list[str] = []
    monkeypatch.setattr(
        "app.modules.recruitment.tasks.analysis.auto_chain_step",
        lambda _iv, _tenant, step: hops.append(step),
    )

    result = transcribe_interview_task.run(str(interview.id), str(tenant.id))

    assert result["status"] == "completed"
    assert hops == ["analyze"]
    await db.refresh(interview)
    assert interview.transcription_status == "completed"


@_BROKEN_NOTICES
@pytest.mark.asyncio
async def test_a_failed_notice_does_not_undo_the_demo_analysis(
    db: AsyncSession, killswitch_on, monkeypatch, notice
):
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    monkeypatch.setattr(
        "app.modules.recruitment.notifications.notify_sync",
        notice,
    )

    analyze_interview_task.run(str(interview.id), str(tenant.id))

    await db.refresh(interview)
    assert interview.analysis_status == "completed"


@_BROKEN_NOTICES
@pytest.mark.asyncio
async def test_a_failed_notice_leaves_the_analysis_session_usable(
    db: AsyncSession, killswitch_on, monkeypatch, notice
):
    """The real analyses report through ``_notify_analysis_result``: it must
    neither raise nor hand back a session that refuses the next query."""
    from app.modules.recruitment.tasks.analysis import _notify_analysis_result
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    interview, tenant = await _make_demo_setup(db, is_demo=True)
    monkeypatch.setattr(
        "app.modules.recruitment.notifications.notify_sync",
        notice,
    )
    engine = create_engine(app_settings.database_url.replace("+asyncpg", "+psycopg2"))
    try:
        with Session(engine) as own:
            cv = own.get(CandidateVacancy, interview.candidate_vacancy_id)
            own.commit()
            _notify_analysis_result(
                own,
                tenant_id=tenant.id,
                cv=cv,
                mode="full",
                ok=True,
                candidate_name="Elena Volkov",
            )
            if notice is _notice_that_breaks_the_transaction:
                assert own.get(Interview, interview.id) is not None
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_killswitch_transcribe_without_auto_process_chains_nothing(
    db: AsyncSession, killswitch_on, monkeypatch
):
    """A manual Transcribe click must not start a billed analysis."""
    interview, tenant = await _make_demo_setup(db, is_demo=True)
    interview.transcription_status = "pending"
    interview.transcript = None
    interview.auto_process = False
    await db.commit()

    hops: list[str] = []
    monkeypatch.setattr(
        "app.modules.recruitment.tasks.analysis.auto_chain_step",
        lambda *a, **k: hops.append(a[-1]) or True,
    )

    transcribe_interview_task.run(str(interview.id), str(tenant.id))
    assert hops == []


# ---------------------------------------------------------------------------
# HRP-275 — the real (billed) transcription path, kill-switch OFF.
#
# This is the branch that spends a live tenant's credits, and the auto-chain
# refactor moved its flag handling. Stub the provider chain so the real path
# runs end to end without a transcription vendor.
# ---------------------------------------------------------------------------


def _stub_real_transcription(monkeypatch, *, speakers=("speaker_0", "speaker_1")):
    """Make the non-killswitch path complete without a provider."""
    from app.modules.recruitment import media_prep, transcription_service

    monkeypatch.setattr(
        transcription_service, "get_transcription_chain_sync", lambda *a, **k: ["stub"]
    )
    monkeypatch.setattr(
        "app.core.s3.get_presigned_url", lambda *a, **k: "http://example.invalid/rec"
    )
    monkeypatch.setattr(media_prep, "fetch_to_file", lambda url, dest: dest)
    monkeypatch.setattr(media_prep, "extract_audio", lambda src, dest: None)

    result = transcription_service.TranscriptionResult(
        full_text="Hello there. General Kenobi.",
        segments=[
            transcription_service.TranscriptSegment(
                speaker=speakers[0], start=0.0, end=2.0, text="Hello there."
            ),
            transcription_service.TranscriptSegment(
                speaker=speakers[1], start=2.0, end=4.0, text="General Kenobi."
            ),
        ],
        duration_seconds=4.0,
        provider="stub-provider",
    )

    async def _chain(*_args, **_kwargs):
        return result, None

    monkeypatch.setattr(transcription_service, "transcribe_with_chain", _chain)
    return result


async def _attach_media(db: AsyncSession, interview: Interview, tenant_id) -> None:
    """Give the interview a recording, so the real path has something to fetch."""
    from app.core.security import hash_password
    from app.modules.auth.models import User
    from app.modules.storage.models import File

    uploader = User(
        tenant_id=tenant_id,
        email=f"uploader-{uuid.uuid4().hex[:6]}@example.com",
        password_hash=hash_password("x"),
        first_name="Up",
        last_name="Loader",
    )
    db.add(uploader)
    await db.commit()
    await db.refresh(uploader)

    media = File(
        tenant_id=tenant_id,
        name=f"{interview.id}.mp3",
        original_name="rec.mp3",
        path=f"interviews/{interview.id}.mp3",
        size=1024,
        mime_type="audio/mpeg",
        uploaded_by=uploader.id,
    )
    db.add(media)
    await db.commit()
    await db.refresh(media)
    interview.audio_file_id = media.id
    await db.commit()


@pytest.mark.asyncio
async def test_transcribe_empty_chain_marks_interview_failed(
    db: AsyncSession, killswitch_off, monkeypatch
):
    """HRP-1005 (F3b): an empty transcription chain — no BYOK key and no
    processor the tenant's list allows on the platform key — must fail the
    interview with a clear reason instead of crashing or silently no-op'ing."""
    interview, tenant = await _make_demo_setup(db, is_demo=False)
    interview.transcription_status = "pending"
    await db.commit()
    await _attach_media(db, interview, tenant.id)

    monkeypatch.setattr(
        "app.modules.recruitment.transcription_service.get_transcription_chain_sync",
        lambda db, tenant_id: [],
    )

    result = transcribe_interview_task.run(str(interview.id), str(tenant.id))
    assert result["status"] == "failed"

    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.transcription_status == "failed"
    assert refreshed.transcription_error


@pytest.mark.asyncio
async def test_the_chain_runs_inside_the_interviews_call_context(
    db: AsyncSession, killswitch_off, monkeypatch
):
    """HRP-970: every provider attempt is a call-log row, attributed by the
    context the task binds before the chain runs — the interview and the
    transcription action, not ``unattributed``."""
    from app.core import ai_usage_hooks
    from app.modules.recruitment import transcription_service

    interview, tenant = await _make_demo_setup(db, is_demo=False)
    interview.transcription_status = "pending"
    await db.commit()
    await _attach_media(db, interview, tenant.id)
    result = _stub_real_transcription(monkeypatch)

    seen: list = []

    async def _chain(*_args, **_kwargs):
        seen.append(ai_usage_hooks.current())
        return result, None

    monkeypatch.setattr(transcription_service, "transcribe_with_chain", _chain)

    # The real branch calls ``asyncio.run``: it needs a thread of its own.
    await asyncio.to_thread(
        transcribe_interview_task.run, str(interview.id), str(tenant.id)
    )

    (ctx,) = seen
    assert (ctx.tenant_id, ctx.entity_type, ctx.entity_id) == (
        tenant.id,
        "interview",
        interview.id,
    )
    assert ctx.action == "recruitment.transcribe_interview_min"
    assert ctx.work_unit_id is not None


@pytest.mark.asyncio
async def test_real_path_chains_the_analysis_and_consumes_the_flag(
    db: AsyncSession, killswitch_off, monkeypatch
):
    """The billed path must chain exactly once and drop the one-shot flag."""
    interview, tenant = await _make_demo_setup(db, is_demo=False)
    interview.transcription_status = "pending"
    interview.transcript = None
    interview.auto_process = True
    await db.commit()
    await _attach_media(db, interview, tenant.id)

    _stub_real_transcription(monkeypatch)

    hops: list[str] = []
    flag_when_hop_ran: list[bool] = []

    def _capture_chain(interview_id: str, tenant_id: str, step: str) -> bool:
        hops.append(step)
        # HRP-275 ordering: the one-shot flag must already be committed
        # false by the time the billed hop runs, so a crash here cannot
        # buy the tenant a second analysis.
        from sqlalchemy import create_engine
        from sqlalchemy import select as sa_select
        from sqlalchemy.orm import Session as SyncSession

        engine = create_engine(
            app_settings.database_url.replace("+asyncpg", "+psycopg2")
        )
        try:
            with SyncSession(engine) as probe:
                flag_when_hop_ran.append(
                    probe.execute(
                        sa_select(Interview.auto_process).where(
                            Interview.id == uuid.UUID(interview_id)
                        )
                    ).scalar_one()
                )
        finally:
            engine.dispose()
        return True

    monkeypatch.setattr(
        "app.modules.recruitment.tasks.analysis.auto_chain_step", _capture_chain
    )

    # The real branch calls ``asyncio.run`` internally, so it needs a
    # thread of its own — this test function already owns an event loop.
    result = await asyncio.to_thread(
        transcribe_interview_task.run, str(interview.id), str(tenant.id)
    )
    assert result["status"] == "completed"
    assert result.get("demo_killswitch") is not True, "real path expected"
    assert hops == ["analyze"]
    assert flag_when_hop_ran == [False], "flag must be consumed before the hop"

    refreshed = (
        await db.execute(
            select(Interview)
            .where(Interview.id == interview.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.auto_process is False
    assert refreshed.transcription_status == "completed"
    assert refreshed.transcription_provider == "stub-provider"


@pytest.mark.asyncio
async def test_real_path_without_auto_process_chains_nothing(
    db: AsyncSession, killswitch_off, monkeypatch
):
    """A manual Transcribe on a live tenant must not spend analysis credits."""
    interview, tenant = await _make_demo_setup(db, is_demo=False)
    interview.transcription_status = "pending"
    interview.transcript = None
    interview.auto_process = False
    await db.commit()
    await _attach_media(db, interview, tenant.id)

    _stub_real_transcription(monkeypatch)

    hops: list[str] = []
    monkeypatch.setattr(
        "app.modules.recruitment.tasks.analysis.auto_chain_step",
        lambda *a, **k: hops.append(a[-1]) or True,
    )

    result = await asyncio.to_thread(
        transcribe_interview_task.run, str(interview.id), str(tenant.id)
    )
    assert result["status"] == "completed"
    assert hops == []
