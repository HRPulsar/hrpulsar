"""Unit tests for the speaker-role pass (HRP-646, HRP-991).

The pass runs only where a provider gave no diarization, so its contract
is narrow: either it separates the two voices, or it leaves the transcript
exactly as it found it. The decision provider (Jev) goes first; without it,
or without its answer, the LLM pass runs unchanged.
"""

import json
import logging
import uuid
from unittest.mock import MagicMock

import pytest
from app.core.pii_filter import redact_pii
from app.modules.ai import decision_client as dc
from app.modules.ai import llm_client, model_catalog_service, providers
from app.modules.recruitment.speaker_roles import label_speakers_sync
from app.modules.recruitment.transcription_service import TranscriptSegment

# The worker's sync Session; the role pass only opens a savepoint on it.
DB = MagicMock()


def _segments(*texts: str) -> list[TranscriptSegment]:
    return [
        TranscriptSegment(
            speaker="speaker_0", start=float(i * 5), end=float(i * 5 + 5), text=text
        )
        for i, text in enumerate(texts)
    ]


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


@pytest.fixture
def llm(monkeypatch):
    """Capture the prompt and answer with a canned turn list."""
    captured: dict = {}

    class _Creds:
        model = "claude-x"

    def _fake_resolve(db, tenant_id, _):
        return _Creds()

    async def _fake_generate(**kwargs):
        captured["prompt"] = kwargs["prompt"]
        captured["max_tokens"] = kwargs["max_tokens"]
        captured["model"] = kwargs["model"]
        captured["credentials"] = kwargs["credentials"]
        return captured["answer"]

    monkeypatch.setattr(providers, "resolve_generation_target_sync", _fake_resolve)
    monkeypatch.setattr(
        model_catalog_service, "resolve_dispatch_model_sync", lambda db, m: m
    )
    monkeypatch.setattr(llm_client, "generate_json", _fake_generate)
    return captured


def test_turns_are_split_into_interviewer_and_candidate(llm):
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    segments = _segments("Tell me about yourself", "I led a team", "And your goals?")
    llm["answer"] = _InterviewerTurns(interviewer_turns=[0, 2])

    result = label_speakers_sync(DB, None, segments, language="en")

    assert result is not None
    assert [s.speaker for s in result] == ["speaker_0", "speaker_1", "speaker_0"]
    # Timecodes and text are untouched — only the label changes.
    assert [s.text for s in result] == [s.text for s in segments]
    assert [s.start for s in result] == [s.start for s in segments]
    assert "0: Tell me about yourself" in llm["prompt"]


@pytest.mark.parametrize("turns", [[], [0, 1, 2], [7, 9]])
def test_an_answer_that_separates_nobody_leaves_the_transcript_alone(llm, turns):
    """No turns, every turn, or turns that do not exist: each means the
    model did not actually tell the voices apart."""
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    llm["answer"] = _InterviewerTurns(interviewer_turns=turns)

    assert label_speakers_sync(DB, None, _segments("a", "b", "c")) is None


def test_a_failed_llm_call_never_costs_the_transcript(llm, monkeypatch):
    async def _boom(**kwargs):
        raise RuntimeError("provider is down")

    monkeypatch.setattr(llm_client, "generate_json", _boom)

    assert label_speakers_sync(DB, None, _segments("a", "b")) is None


def test_no_segments_means_nothing_to_label(llm):
    assert label_speakers_sync(DB, None, []) is None


def test_the_pass_gets_the_recruitment_output_budget(llm):
    """HRP-993: a thinking model spends the output budget on reasoning
    before the integer list, and 4000 left long transcripts single-voiced."""
    from app.modules.recruitment.ai_service import RECRUITMENT_MAX_TOKENS
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    llm["answer"] = _InterviewerTurns(interviewer_turns=[0])
    label_speakers_sync(DB, None, _segments("Question?", "Answer."))

    assert llm["max_tokens"] == RECRUITMENT_MAX_TOKENS == 32768


def test_the_call_gets_the_credentials_as_resolved_and_the_model_after_the_catalog(
    llm, monkeypatch
):
    """HRP-1401: the sync rule answers ``(credentials, model)``, credentials
    first. Unpacked the other way round, the call would be made with the two
    swapped - so each is checked under its own name."""
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    target = providers.GenerationTarget(provider="openai", model="byok-model")
    asked: list[tuple] = []

    def _credentials(db, tenant_id, model):
        asked.append(("credentials", tenant_id, model))
        return target

    def _catalog(db, model):
        asked.append(("catalog", model))
        return "model-after-the-catalog"

    monkeypatch.setattr(providers, "resolve_generation_target_sync", _credentials)
    monkeypatch.setattr(model_catalog_service, "resolve_dispatch_model_sync", _catalog)
    llm["answer"] = _InterviewerTurns(interviewer_turns=[0])
    tenant_id = uuid.uuid4()

    result = label_speakers_sync(DB, tenant_id, _segments("Question?", "Answer."))

    assert result is not None
    assert asked == [("credentials", tenant_id, None), ("catalog", "byok-model")]
    assert llm["credentials"] is target
    assert llm["model"] == "model-after-the-catalog"


# --- Jev first (HRP-991) -----------------------------------------------------


def _choice(interviewer: float, candidate: float, confidence: float) -> dict:
    unclear = round(1.0 - interviewer - candidate, 6)
    probabilities = {
        "interviewer": interviewer,
        "candidate": candidate,
        "unclear": unclear,
    }
    return {
        "type": "choice",
        "choice": max(probabilities, key=probabilities.get),
        "probabilities": probabilities,
        "confidence": confidence,
    }


TENANT = uuid.uuid4()


def test_jev_labels_the_turns_and_the_llm_is_not_called(jev, llm, monkeypatch):
    async def _never(**kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("the LLM pass ran although Jev answered")

    monkeypatch.setattr(llm_client, "generate_json", _never)
    jev["provider"] = dc.FakeDecisionProvider(
        answers={
            "t0": _choice(0.97, 0.02, 0.96),
            "t1": _choice(0.03, 0.96, 0.95),
            # "unclear" on top: the more probable of the two roles wins.
            "t2": _choice(0.30, 0.20, 0.40),
        }
    )

    result = label_speakers_sync(
        DB,
        TENANT,
        _segments("Tell me about yourself", "I led a team", "And your goals?"),
    )

    assert result is not None
    assert [s.speaker for s in result] == ["speaker_0", "speaker_1", "speaker_0"]


def test_jev_question_quotes_the_turn_and_the_state_is_plain_json(jev, llm):
    """The measured form: the turn's text in the question (by index alone
    it scored 0.57). And JevProvider posts the state as JSON — the fake does
    not serialize, so this test does: a UUID or a datetime in the state is a
    TypeError that counts as a provider failure."""
    fake = dc.FakeDecisionProvider(
        answers={"t0": _choice(0.9, 0.05, 0.9), "t2": _choice(0.1, 0.85, 0.9)}
    )
    jev["provider"] = fake

    texts = ("Why us? My SSN is 123-45-6789", "", "Fine")
    label_speakers_sync(DB, TENANT, _segments(*texts))

    ((state, questions),) = fake.calls
    json.dumps(state)
    # Redacted before it travels, exactly as the LLM pass sends it.
    assert state == {"turns": [redact_pii(t) for t in texts]}
    assert "123-45-6789" not in json.dumps(state)
    # No question for an empty turn: there is nothing to quote.
    assert set(questions) == {"t0", "t2"}
    assert '"Fine"' in questions["t2"].instructions
    assert "`turns[2]`" in questions["t2"].instructions
    assert set(questions["t0"].criteria) == {"interviewer", "candidate", "unclear"}


def test_no_jev_answer_falls_back_to_the_llm_pass(jev, llm):
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    jev["provider"] = dc.FakeDecisionProvider(error=RuntimeError("jev is down"))
    llm["answer"] = _InterviewerTurns(interviewer_turns=[1])

    result = label_speakers_sync(DB, TENANT, _segments("a", "b", "c"))

    assert [s.speaker for s in result] == ["speaker_1", "speaker_0", "speaker_1"]
    assert "1: b" in llm["prompt"]


def test_provider_switched_off_runs_the_llm_pass(jev, llm):
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    assert jev["provider"] is None
    llm["answer"] = _InterviewerTurns(interviewer_turns=[0])

    result = label_speakers_sync(DB, TENANT, _segments("Question?", "Answer."))

    assert [s.speaker for s in result] == ["speaker_0", "speaker_1"]


def test_jev_logs_the_share_of_unsure_turns(jev, llm, caplog):
    from app.modules.recruitment.speaker_roles import JEV_UNSURE_BELOW

    jev["provider"] = dc.FakeDecisionProvider(
        answers={
            "t0": _choice(0.97, 0.02, 0.97),
            "t1": _choice(0.10, 0.85, 0.80),
            "t2": _choice(0.02, 0.97, JEV_UNSURE_BELOW),
            "t3": _choice(0.60, 0.30, 0.50),
        }
    )

    with caplog.at_level(logging.INFO, logger="app.modules.recruitment.speaker_roles"):
        label_speakers_sync(DB, TENANT, _segments("a", "b", "c", "d"))

    (record,) = [r for r in caplog.records if r.getMessage().startswith("Jev speaker")]
    # t1 and t3 are below 0.95; t2 sits on the threshold and counts as sure.
    assert (record.unsure_turns, record.turns, record.unsure_share) == (2, 4, 0.5)


def test_jev_threshold_is_pinned_with_the_model():
    """Fitted on jev-1.13.0: a pin change must come with a new threshold."""
    from app.modules.ai import model_registry
    from app.modules.recruitment.speaker_roles import JEV_UNSURE_BELOW

    assert (model_registry.JEV_MODEL, JEV_UNSURE_BELOW) == ("jev-1.13.0", 0.95)


def test_a_transcript_too_long_for_one_request_goes_to_the_llm_pass(jev, llm):
    """A request over Jev's limit fails at the provider and opens the
    tenant's breaker; a long transcript is not sent at all (review 26.11)."""
    from app.modules.recruitment.speaker_roles import _InterviewerTurns

    fake = dc.FakeDecisionProvider()
    jev["provider"] = fake
    llm["answer"] = _InterviewerTurns(interviewer_turns=[0])
    long_turns = [f"Turn {i}: " + "word " * 40 for i in range(300)]

    result = label_speakers_sync(DB, TENANT, _segments(*long_turns))

    assert fake.calls == []
    assert result is not None and result[0].speaker == "speaker_0"


def test_an_extra_answer_key_from_a_proxy_is_ignored(jev, llm):
    """The answers are read by our own question ids: a key a proxy adds to
    the response must not reach int() and fail the transcription task."""
    choice = _choice(0.97, 0.02, 0.96)
    jev["provider"] = dc.FakeDecisionProvider(
        response={
            "model": "fake-baseline",
            "answers": {
                "t0": choice,
                "t1": _choice(0.02, 0.97, 0.96),
                "proxy-trace": choice,
            },
            "usage": {"input_tokens": 10, "output_tokens": 0},
        }
    )

    result = label_speakers_sync(DB, TENANT, _segments("Question?", "Answer."))

    assert [s.speaker for s in result] == ["speaker_0", "speaker_1"]
