"""HRP-992: pre-check gates in front of the paid analysis stages.

The gates run on ``FakeDecisionProvider``; the worker tests run the Celery
task in a thread against the test DB. The credit refund itself is
enterprise-only and lives in ``tests/unit/ee/test_hrp992_pre_check_refund.py``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from app.core.pii_filter import redact_pii
from app.modules.ai import decision_client as dc
from app.modules.recruitment import pre_check, resume_analysis_service, service
from app.modules.recruitment.models import (
    AIAnalysisRun,
    CandidateFile,
    Interview,
    VacancyProfile,
)
from app.modules.recruitment.schemas import (
    CandidateCreate,
    CandidateVacancyCreate,
    VacancyCreate,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit._consent import sign_consent

TENANT = uuid.uuid4()
# The worker's sync Session; the gates only open a savepoint on it.
DB = MagicMock()
ASKED = ("is_resume", "transcript_usable")


def _noul(probability: float) -> dict:
    return {"type": "noul", "noul": probability}


def _all_pass(**overrides: float) -> dict[str, dict]:
    answers = {gate: _noul(0.99) for gate in pre_check.GATES}
    answers.update({gate: _noul(p) for gate, p in overrides.items()})
    return answers


@pytest.fixture(autouse=True)
def jev(monkeypatch):
    """The tenant's decision provider; None (not configured) by default."""
    configured: dict = {"provider": None}
    monkeypatch.setattr(
        dc, "resolve_provider_sync", lambda db, tenant_id: configured["provider"]
    )
    dc._breakers.clear()
    yield configured
    dc._breakers.clear()


# --- The gates ----------------------------------------------------------------


@pytest.mark.parametrize("gate", ASKED)
def test_each_gate_rejects_below_its_threshold(jev, gate):
    jev["provider"] = dc.FakeDecisionProvider(
        answers=_all_pass(**{gate: pre_check.THRESHOLDS[gate] - 0.01})
    )

    rejection = pre_check.check(
        DB, TENANT, document="text", gates=pre_check.GATES, expected_language="en"
    )

    assert rejection is not None
    assert rejection["rejected_by"] == gate
    assert rejection["probability"] == pytest.approx(pre_check.THRESHOLDS[gate] - 0.01)


def test_the_language_gate_rejects_with_an_expected_language(jev):
    jev["provider"] = dc.FakeDecisionProvider(answers=_all_pass(language_matches=0.2))

    rejection = pre_check.check(
        DB, TENANT, document="text", gates=pre_check.GATES, expected_language="en"
    )

    assert rejection is not None and rejection["rejected_by"] == "language_matches"


def test_every_gate_at_its_threshold_lets_the_document_through(jev):
    jev["provider"] = dc.FakeDecisionProvider(
        answers={g: _noul(t) for g, t in pre_check.THRESHOLDS.items()}
    )

    assert (
        pre_check.check(
            DB, TENANT, document="text", gates=pre_check.GATES, expected_language="en"
        )
        is None
    )


@pytest.mark.parametrize(
    "provider", [None, dc.FakeDecisionProvider(error=RuntimeError("jev is down"))]
)
def test_no_answer_fails_open(jev, provider):
    """Provider off, or no answer from it: the analysis runs as before."""
    jev["provider"] = provider

    assert (
        pre_check.check(
            DB, TENANT, document="", gates=pre_check.GATES, expected_language="en"
        )
        is None
    )


def test_one_request_per_gate_in_the_measured_form(jev):
    """HRP-938 measured one gate per request: the document as state, the
    expected language only in the language question's state. And JevProvider
    posts the state as JSON - the fake does not serialize, so this test does."""
    fake = dc.FakeDecisionProvider(answers=_all_pass())
    jev["provider"] = fake

    pre_check.check(
        DB,
        TENANT,
        document="SSN 123-45-6789. A resume.",
        gates=("is_resume", "language_matches"),
        expected_language="ru",
    )

    (resume_state, resume_q), (lang_state, lang_q) = fake.calls
    head = redact_pii("SSN 123-45-6789. A resume.")
    assert (resume_state, set(resume_q)) == ({"document": head}, {"is_resume"})
    assert lang_state == {"document": head, "expected_language": "Russian"}
    assert set(lang_q) == {"language_matches"}
    assert "`expected_language`" in lang_q["language_matches"].instructions
    for state, _ in fake.calls:
        json.dumps(state)
    assert "123-45-6789" not in json.dumps(fake.calls[0][0])


def test_the_first_rejection_ends_the_questions(jev):
    fake = dc.FakeDecisionProvider(answers=_all_pass(is_resume=0.1))
    jev["provider"] = fake

    pre_check.check(
        DB,
        TENANT,
        document="text",
        gates=("is_resume", "language_matches"),
        expected_language="en",
    )

    assert [set(q) for _, q in fake.calls] == [{"is_resume"}]


def test_the_language_gate_needs_an_expectation(jev):
    fake = dc.FakeDecisionProvider(answers=_all_pass(language_matches=0.0))
    jev["provider"] = fake

    pre_check.check(
        DB,
        TENANT,
        document="text",
        gates=("transcript_usable", "language_matches"),
        expected_language=None,
    )

    assert [set(q) for _, q in fake.calls] == [{"transcript_usable"}]


def test_a_long_document_is_cut_under_the_token_limit_in_any_script(jev):
    """Jev takes 32k tokens per question; tokens never outnumber UTF-8
    bytes, so the head is cut at MAX_DOCUMENT_BYTES - whole characters."""
    fake = dc.FakeDecisionProvider(answers=_all_pass())
    jev["provider"] = fake
    # Two bytes a character, like Cyrillic (no Cyrillic in public files).
    document = "Βιογραφικό υποψηφίου. " * 5000

    pre_check.check(
        DB, TENANT, document=document, gates=("is_resume",), expected_language=None
    )

    ((state, _),) = fake.calls
    sent = state["document"].encode()
    assert len(sent) <= pre_check.MAX_DOCUMENT_BYTES
    assert document.startswith(state["document"])


def test_thresholds_are_pinned_with_the_model():
    """Fitted on jev-1.13.0: a pin change must come with new thresholds."""
    from app.modules.ai import model_registry

    assert model_registry.JEV_MODEL == "jev-1.13.0"
    assert pre_check.THRESHOLDS == {
        "is_resume": 0.55,
        "transcript_usable": 0.70,
        "language_matches": 0.50,
    }


def test_every_gate_has_a_stored_code():
    assert set(pre_check.REJECTION_CODES) == set(pre_check.GATES)
    assert all(
        c.startswith("analysis_precheck_") for c in pre_check.REJECTION_CODES.values()
    )


# --- In the worker -----------------------------------------------------------


@pytest.fixture
def worker_db(monkeypatch):
    """Point the task's own engines at the test database."""
    from app.config import settings as app_settings

    from tests.conftest import TEST_DB_URL

    monkeypatch.setattr(app_settings, "database_url", TEST_DB_URL)
    monkeypatch.setattr(app_settings, "demo_ai_killswitch", False)


@pytest.fixture
def llm(monkeypatch):
    """The paid stage: records whether it ran."""
    calls: list = []

    async def _generate(*args, **kwargs):
        calls.append(kwargs)
        raise RuntimeError("stop at the LLM")

    monkeypatch.setattr("app.modules.ai.llm_client.generate_json", _generate)
    return calls


@pytest.fixture(autouse=True)
def _no_dispatch(monkeypatch):
    class _Stub:
        id = "stub-hrp992"

    from app.modules.recruitment.tasks import (
        analyze_interview_task,
        analyze_resume_only_task,
    )

    monkeypatch.setattr(analyze_resume_only_task, "delay", lambda *a, **k: _Stub())
    monkeypatch.setattr(analyze_interview_task, "delay", lambda *a, **k: _Stub())


@pytest_asyncio.fixture
async def cv_pair(db: AsyncSession, tenant, user):
    vacancy = await service.create_vacancy(
        db, tenant.id, user.id, VacancyCreate(title=f"Backend {uuid.uuid4().hex[:4]}")
    )
    profile = VacancyProfile(
        tenant_id=tenant.id,
        vacancy_id=vacancy["id"],
        profile_data={"competences": [{"id": "python", "name": "Python"}]},
        version=1,
        language="en",
    )
    db.add(profile)
    candidate = await service.create_candidate(
        db,
        tenant.id,
        user.id,
        CandidateCreate(
            first_name="Anna",
            last_name="Smirnova",
            email=f"anna-{uuid.uuid4().hex[:6]}@x.test",
        ),
    )
    await sign_consent(db, tenant.id, candidate["id"])
    resume = CandidateFile(
        tenant_id=tenant.id,
        candidate_id=candidate["id"],
        file_type="resume",
        original_filename="cv.pdf",
        mime_type="application/pdf",
        file_size=1000,
        parsed_data={"experience": [{"company": "Acme", "position": "Senior"}]},
        raw_text="Dear hiring manager, I am writing to apply for the role.",
        parse_status="completed",
    )
    db.add(resume)
    await db.commit()
    cv = await service.attach_candidate(
        db,
        tenant.id,
        user.id,
        CandidateVacancyCreate(candidate_id=candidate["id"], vacancy_id=vacancy["id"]),
    )
    return {"cv_id": cv["id"], "profile": profile, "resume": resume}


async def _run(db: AsyncSession, run_id) -> AIAnalysisRun:
    return (
        await db.execute(
            select(AIAnalysisRun)
            .where(AIAnalysisRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


@pytest.fixture
def notified(monkeypatch):
    """Analysis notifications the worker sends."""
    from app.modules.recruitment.tasks import analysis

    sent: list[dict] = []
    monkeypatch.setattr(
        analysis, "_notify_analysis_result", lambda db, **kwargs: sent.append(kwargs)
    )
    return sent


def _serialized(run: AIAnalysisRun) -> str | None:
    return resume_analysis_service.serialize_run_for_read(run).rejection_code


async def _interview(
    db: AsyncSession,
    tenant,
    cv_pair,
    transcript: str,
    *,
    kind: str = "audio",
    provider: str | None = "yandex_speechkit",
) -> Interview:
    """A recording the recogniser transcribed, unless told otherwise."""
    interview = Interview(
        tenant_id=tenant.id,
        candidate_vacancy_id=cv_pair["cv_id"],
        transcript=transcript,
        type=kind,
        transcription_provider=provider,
        transcription_status="completed",
        analysis_status="processing",
    )
    db.add(interview)
    await db.commit()
    return interview


async def _full_run(
    db: AsyncSession, tenant, user, cv_pair, interview
) -> AIAnalysisRun:
    run = AIAnalysisRun(
        tenant_id=tenant.id,
        candidate_vacancy_id=cv_pair["cv_id"],
        mode="full",
        status="pending",
        interview_id=interview.id,
        vacancy_profile_id=cv_pair["profile"].id,
        analysis_data={},
        created_by_id=user.id,
    )
    db.add(run)
    await db.commit()
    return run


async def _fresh(db: AsyncSession, model, row_id):
    return (
        await db.execute(
            select(model)
            .where(model.id == row_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_resume_only_run_stops_before_the_llm_with_a_code(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev, notified
):
    from app.modules.recruitment.tasks import analyze_resume_only_task

    fake = dc.FakeDecisionProvider(answers=_all_pass(is_resume=0.1))
    jev["provider"] = fake
    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()

    outcome = await asyncio.to_thread(
        analyze_resume_only_task.run, res["run_id"], str(tenant.id)
    )

    assert outcome == {"status": "rejected", "gate": "is_resume"}
    assert llm == []
    # The resume text is what the gate read; nothing else is asked of it.
    ((state, questions),) = fake.calls
    assert state == {"document": cv_pair["resume"].raw_text}
    assert set(questions) == {"is_resume"}

    run = await _fresh(db, AIAnalysisRun, uuid.UUID(res["run_id"]))
    # A code, not words: the reader's language is the UI's business.
    assert (run.status, run.current_stage, run.error_message) == (
        "failed",
        "pre_check",
        "analysis_precheck_not_resume",
    )
    assert run.analysis_data["pre_check"]["rejected_by"] == "is_resume"
    assert _serialized(run) == "analysis_precheck_not_resume"
    # The recruiter hears of it like of any failed analysis.
    ((notice,),) = [[n] for n in notified]
    assert (notice["ok"], notice["mode"], notice["extra"]) == (
        False,
        "resume_only",
        {"error": "analysis_precheck_not_resume"},
    )
    assert user.id in notice["recipient_ids"]


@pytest.mark.asyncio
async def test_a_redelivered_resume_only_task_does_not_run_a_stopped_run_again(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev, notified
):
    from app.modules.recruitment.tasks import analyze_resume_only_task

    fake = dc.FakeDecisionProvider(answers=_all_pass(is_resume=0.1))
    jev["provider"] = fake
    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()
    await asyncio.to_thread(analyze_resume_only_task.run, res["run_id"], str(tenant.id))

    again = await asyncio.to_thread(
        analyze_resume_only_task.run, res["run_id"], str(tenant.id)
    )

    assert again["status"] == "rejected"
    assert len(fake.calls) == 1 and llm == [] and len(notified) == 1
    run = await _fresh(db, AIAnalysisRun, uuid.UUID(res["run_id"]))
    assert run.status == "failed"


@pytest.mark.asyncio
async def test_a_cancel_that_lands_during_the_gates_wins(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev, notified
):
    """The run is re-read under a row lock before it is closed: a cancel
    that landed meanwhile stands, and nothing is written over it."""
    from app.modules.recruitment.tasks import analyze_resume_only_task
    from sqlalchemy import create_engine, text

    from tests.conftest import TEST_DB_URL

    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()

    class _CancelledMeanwhile(dc.FakeDecisionProvider):
        async def evaluate(self, state, questions):
            engine = create_engine(TEST_DB_URL.replace("+asyncpg", "+psycopg2"))
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE ai_analysis_runs SET status = 'cancelled' WHERE id = :id"
                    ),
                    {"id": res["run_id"]},
                )
            engine.dispose()
            return await super().evaluate(state, questions)

    jev["provider"] = _CancelledMeanwhile(answers=_all_pass(is_resume=0.1))

    outcome = await asyncio.to_thread(
        analyze_resume_only_task.run, res["run_id"], str(tenant.id)
    )

    assert outcome["status"] == "cancelled"
    run = await _fresh(db, AIAnalysisRun, uuid.UUID(res["run_id"]))
    assert run.status == "cancelled"
    assert "pre_check" not in (run.analysis_data or {})
    assert notified == []


@pytest.mark.asyncio
async def test_resume_only_run_goes_on_when_the_gates_pass(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev
):
    from app.modules.recruitment.tasks import analyze_resume_only_task

    jev["provider"] = dc.FakeDecisionProvider(answers=_all_pass())
    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()

    with pytest.raises(RuntimeError, match="stop at the LLM"):
        await asyncio.to_thread(
            analyze_resume_only_task.run, res["run_id"], str(tenant.id)
        )
    assert len(llm) == 1
    run = await _fresh(db, AIAnalysisRun, uuid.UUID(res["run_id"]))
    assert _serialized(run) is None


@pytest.mark.asyncio
async def test_full_run_stops_on_an_unusable_transcript(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev, notified
):
    from app.modules.recruitment.tasks import analyze_interview_task

    interview = await _interview(db, tenant, cv_pair, "Hello? Hello? Can you hear me?")
    run = await _full_run(db, tenant, user, cv_pair, interview)
    fake = dc.FakeDecisionProvider(answers=_all_pass(transcript_usable=0.2))
    jev["provider"] = fake

    outcome = await asyncio.to_thread(
        analyze_interview_task.run, str(interview.id), str(tenant.id)
    )

    assert outcome == {"status": "rejected", "gate": "transcript_usable"}
    assert llm == []
    # The transcript first; its rejection ends the questions.
    ((state, questions),) = fake.calls
    assert (state, set(questions)) == (
        {"document": interview.transcript},
        {"transcript_usable"},
    )
    stored = await _fresh(db, Interview, interview.id)
    assert (stored.analysis_status, stored.analysis_error) == (
        "failed",
        "analysis_precheck_transcript_unusable",
    )
    stopped = await _fresh(db, AIAnalysisRun, run.id)
    assert (stopped.status, stopped.current_stage) == ("failed", "pre_check")
    assert _serialized(stopped) == "analysis_precheck_transcript_unusable"
    assert [n["mode"] for n in notified] == ["full"]


@pytest.mark.asyncio
async def test_full_run_goes_on_without_a_resume_that_is_not_one(
    db: AsyncSession, tenant, user, cv_pair, worker_db, jev, notified, monkeypatch
):
    """HRP-992 (Maxim, 27.11): in a full run the resume is context, not the
    subject. One the gate rejects is left out of the prompt, the run is
    analysed and paid as usual, and the reason is kept as a warning."""
    from app.modules.ai_settings.models import TenantAISettings
    from app.modules.recruitment.prompts_interview import InterviewAnalysisResult
    from app.modules.recruitment.tasks import analyze_interview_task

    prompts: list[str] = []

    async def _verdict(*args, **kwargs):
        prompts.append(kwargs["prompt"])
        return InterviewAnalysisResult(
            data_completeness="partial", verdict_summary="Fine."
        )

    monkeypatch.setattr("app.modules.ai.llm_client.generate_json", _verdict)
    # A content language is set: the resume is still not asked about it.
    db.add(TenantAISettings(tenant_id=tenant.id, content_language="de"))
    interview = await _interview(
        db,
        tenant,
        cv_pair,
        "Interviewer: Tell me about yourself. Candidate: I build APIs.",
    )
    run = await _full_run(db, tenant, user, cv_pair, interview)
    fake = dc.FakeDecisionProvider(answers=_all_pass(is_resume=0.1))
    jev["provider"] = fake

    outcome = await asyncio.to_thread(
        analyze_interview_task.run, str(interview.id), str(tenant.id)
    )

    assert outcome["status"] == "completed"
    assert [(s, set(q)) for s, q in fake.calls] == [
        ({"document": interview.transcript}, {"transcript_usable"}),
        (
            {"document": interview.transcript, "expected_language": "German"},
            {"language_matches"},
        ),
        ({"document": cv_pair["resume"].raw_text}, {"is_resume"}),
    ]
    # The parsed resume ("Acme") never reached the prompt.
    (prompt,) = prompts
    assert "Acme" not in prompt
    stored = await _fresh(db, Interview, interview.id)
    assert (stored.analysis_status, stored.analysis_error) == ("completed", None)
    assert stored.analysis_data["pre_check"]["resume_skipped"]["rejected_by"] == (
        "is_resume"
    )
    done = await _fresh(db, AIAnalysisRun, run.id)
    assert done.status == "completed"
    assert done.analysis_data["had_resume"] is False
    read = resume_analysis_service.serialize_run_for_read(done)
    assert (read.resume_skipped, read.rejection_code) == (True, None)
    assert [n["ok"] for n in notified] == [True]


@pytest.mark.asyncio
async def test_a_resume_only_run_is_not_asked_the_language(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev
):
    """HRP-992 (Maxim, 27.11): the language gate is the transcript's only -
    an English CV at a ru/de tenant is routine and the model reads it."""
    from app.modules.ai_settings.models import TenantAISettings
    from app.modules.recruitment.tasks import analyze_resume_only_task

    db.add(TenantAISettings(tenant_id=tenant.id, content_language="de"))
    fake = dc.FakeDecisionProvider(answers=_all_pass(language_matches=0.0))
    jev["provider"] = fake
    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()

    with pytest.raises(RuntimeError, match="stop at the LLM"):
        await asyncio.to_thread(
            analyze_resume_only_task.run, res["run_id"], str(tenant.id)
        )

    assert [set(q) for _, q in fake.calls] == [{"is_resume"}]
    assert len(llm) == 1


@pytest.mark.asyncio
async def test_full_run_asks_the_transcript_language_against_the_tenant_language(
    db: AsyncSession,
    tenant,
    user,
    cv_pair,
    worker_db,
    llm,
    jev,
    notified,
):
    from app.modules.ai_settings.models import TenantAISettings
    from app.modules.recruitment.tasks import analyze_interview_task

    db.add(TenantAISettings(tenant_id=tenant.id, content_language="de"))
    interview = await _interview(
        db, tenant, cv_pair, "Interviewer: Hi. Candidate: Hello."
    )
    await _full_run(db, tenant, user, cv_pair, interview)
    fake = dc.FakeDecisionProvider(answers=_all_pass(language_matches=0.05))
    jev["provider"] = fake

    outcome = await asyncio.to_thread(
        analyze_interview_task.run, str(interview.id), str(tenant.id)
    )

    assert outcome == {"status": "rejected", "gate": "language_matches"}
    assert fake.calls[-1][0] == {
        "document": interview.transcript,
        "expected_language": "German",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "provider"),
    [
        # Pasted, or a pdf/txt uploaded: no recognition ever ran.
        ("text_transcript", None),
        # Pasted over a recording: the old provider stays on the row.
        ("text_transcript", "whisper"),
        # Typed in by hand with no recording at all.
        ("undecided", None),
        # The demo seed's text, a seeded recording attached to it.
        ("audio", "seeded"),
        # The demo kill-switch's bundled transcript.
        ("audio", "demo-killswitch"),
    ],
)
async def test_a_transcript_not_recognised_is_not_asked_the_language(
    db: AsyncSession,
    tenant,
    user,
    cv_pair,
    worker_db,
    llm,
    jev,
    notified,
    kind,
    provider,
):
    """HRP-992 (decision of 27.11): the language gate is there for speech
    recognised under the wrong hint. Text that was never recognised is not
    asked it - the model reads any language - and the analysis goes on."""
    from app.modules.ai_settings.models import TenantAISettings
    from app.modules.recruitment.tasks import analyze_interview_task

    db.add(TenantAISettings(tenant_id=tenant.id, content_language="de"))
    interview = await _interview(
        db,
        tenant,
        cv_pair,
        "Interviewer: Hi. Candidate: Hello.",
        kind=kind,
        provider=provider,
    )
    await _full_run(db, tenant, user, cv_pair, interview)
    fake = dc.FakeDecisionProvider(answers=_all_pass(language_matches=0.0))
    jev["provider"] = fake

    with pytest.raises(RuntimeError, match="stop at the LLM"):
        await asyncio.to_thread(
            analyze_interview_task.run, str(interview.id), str(tenant.id)
        )

    assert [set(q) for _, q in fake.calls] == [{"transcript_usable"}, {"is_resume"}]
    assert len(llm) == 1


@pytest.mark.asyncio
async def test_a_recording_transcribed_again_after_a_paste_is_asked_the_language(
    db: AsyncSession, tenant, user, worker_db, jev, notified, monkeypatch
):
    """Review of a1e7c222: text pasted over a recording makes the interview
    a text transcript; transcribed again, the transcript is the
    recogniser's and the type says audio - the language gate asks it."""
    from app.modules.ai_settings.models import TenantAISettings
    from app.modules.recruitment import interview_service, media_prep
    from app.modules.recruitment import transcription_service as ts
    from app.modules.recruitment.schemas import TextTranscriptRequest
    from app.modules.recruitment.tasks import (
        analyze_interview_task,
        transcribe_interview_task,
    )

    from tests.unit.test_recruitment_consent_gate import TestWorkerStagesNeedConsent

    db.add(TenantAISettings(tenant_id=tenant.id, content_language="de"))
    pair = await TestWorkerStagesNeedConsent()._with_media(db, tenant, user)
    await interview_service.paste_text_transcript(
        db,
        tenant.id,
        pair["interview_id"],
        TextTranscriptRequest(text="Interviewer: Hi. Candidate: Hello."),
    )
    pasted = await _fresh(db, Interview, pair["interview_id"])
    assert pasted.type == "text_transcript"

    monkeypatch.setattr(ts, "get_transcription_chain_sync", lambda *_a: ["whisper"])
    monkeypatch.setattr(
        "app.core.s3.get_presigned_url", lambda *_a, **_kw: "http://s3/x"
    )
    monkeypatch.setattr(media_prep, "fetch_to_file", lambda _url, path: path)
    monkeypatch.setattr(media_prep, "extract_audio", lambda *_a: None)
    spoken = [
        ts.TranscriptSegment("speaker_0", 0.0, 6.0, "Tell me about your last role."),
        ts.TranscriptSegment("speaker_1", 7.0, 15.0, "I ran the payments platform."),
    ]

    async def recognised(*_a, **_kw):
        return ts.TranscriptionResult(
            full_text=" ".join(seg.text for seg in spoken),
            segments=spoken,
            language=None,
            duration_seconds=15.0,
            provider="yandex_speechkit",
        ), ""

    monkeypatch.setattr(ts, "transcribe_with_chain", recognised)
    await asyncio.to_thread(
        transcribe_interview_task.run, str(pair["interview_id"]), str(tenant.id)
    )
    transcribed = await _fresh(db, Interview, pair["interview_id"])
    assert (transcribed.type, transcribed.transcription_provider) == (
        "audio",
        "yandex_speechkit",
    )

    jev["provider"] = dc.FakeDecisionProvider(answers=_all_pass(language_matches=0.05))
    outcome = await asyncio.to_thread(
        analyze_interview_task.run, str(pair["interview_id"]), str(tenant.id)
    )

    assert outcome == {"status": "rejected", "gate": "language_matches"}


@pytest.mark.asyncio
async def test_a_redelivered_full_task_does_not_analyse_a_stopped_interview(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev, notified
):
    from app.modules.recruitment.tasks import analyze_interview_task

    interview = await _interview(db, tenant, cv_pair, "Hello? Hello?")
    await _full_run(db, tenant, user, cv_pair, interview)
    fake = dc.FakeDecisionProvider(answers=_all_pass(transcript_usable=0.2))
    jev["provider"] = fake
    await asyncio.to_thread(
        analyze_interview_task.run, str(interview.id), str(tenant.id)
    )

    again = await asyncio.to_thread(
        analyze_interview_task.run, str(interview.id), str(tenant.id)
    )

    assert again["status"] == "rejected"
    assert len(fake.calls) == 1 and llm == [] and len(notified) == 1


@pytest.mark.asyncio
async def test_a_failure_of_another_kind_keeps_its_text_off_the_card(
    db: AsyncSession, tenant, user, cv_pair
):
    """Only a gate's code reaches the UI: other failures carry raw
    exception text in ``error_message``."""
    run = AIAnalysisRun(
        tenant_id=tenant.id,
        candidate_vacancy_id=cv_pair["cv_id"],
        mode="resume_only",
        status="failed",
        error_message="Traceback: provider said 500",
        analysis_data={},
    )
    db.add(run)
    await db.commit()

    assert _serialized(run) is None


@pytest.mark.asyncio
async def test_a_run_cancelled_while_the_llm_failed_is_left_cancelled(
    db: AsyncSession, tenant, user, cv_pair, worker_db, jev, monkeypatch
):
    """Review 26.11 (2nd round): the failure handler wrote a cancelled run
    over as failed and retried it - the retry was gated and refunded again,
    and analysed a run nobody wanted. A cancelled run stays as it is."""
    from app.modules.recruitment.tasks import analyze_resume_only_task
    from sqlalchemy import create_engine, text

    from tests.conftest import TEST_DB_URL

    fake = dc.FakeDecisionProvider(answers=_all_pass())
    jev["provider"] = fake
    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()

    async def _cancelled_then_failed(*args, **kwargs):
        engine = create_engine(TEST_DB_URL.replace("+asyncpg", "+psycopg2"))
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE ai_analysis_runs SET status = 'cancelled' WHERE id = :id"),
                {"id": res["run_id"]},
            )
        engine.dispose()
        raise RuntimeError("provider is down")

    monkeypatch.setattr(
        "app.modules.ai.llm_client.generate_json", _cancelled_then_failed
    )

    outcome = await asyncio.to_thread(
        analyze_resume_only_task.run, res["run_id"], str(tenant.id)
    )

    assert outcome == {"status": "closed", "run_id": res["run_id"]}
    run = await _fresh(db, AIAnalysisRun, uuid.UUID(res["run_id"]))
    assert run.status == "cancelled"
    # Redelivered, it is skipped before the gates.
    await asyncio.to_thread(analyze_resume_only_task.run, res["run_id"], str(tenant.id))
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_a_failure_after_the_close_leaves_the_stop_as_it_is(
    db: AsyncSession, tenant, user, cv_pair, worker_db, llm, jev, monkeypatch
):
    """Nothing after the committed close may reach the task's failure
    handler: it would write raw exception text over the code and retry."""
    from app.modules.recruitment.tasks import analysis, analyze_resume_only_task

    def _broken(db, cv_id):
        raise RuntimeError("name lookup failed")

    monkeypatch.setattr(analysis, "_candidate_name_for_cv", _broken)
    jev["provider"] = dc.FakeDecisionProvider(answers=_all_pass(is_resume=0.1))
    res = await resume_analysis_service.enqueue_resume_only_analysis(
        db, tenant.id, cv_pair["cv_id"], user.id
    )
    await db.commit()

    outcome = await asyncio.to_thread(
        analyze_resume_only_task.run, res["run_id"], str(tenant.id)
    )

    assert outcome == {"status": "rejected", "gate": "is_resume"}
    run = await _fresh(db, AIAnalysisRun, uuid.UUID(res["run_id"]))
    assert (run.status, run.error_message) == ("failed", "analysis_precheck_not_resume")


def test_the_card_reads_the_code_from_the_gate_record():
    """Even with raw text in error_message, the card gets the gate's code."""
    run = AIAnalysisRun(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        candidate_vacancy_id=uuid.uuid4(),
        mode="resume_only",
        status="failed",
        error_message="RuntimeError: something else",
        analysis_data={"pre_check": {"rejected_by": "transcript_usable"}},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    assert _serialized(run) == "analysis_precheck_transcript_unusable"
