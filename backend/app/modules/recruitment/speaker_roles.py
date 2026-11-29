"""Recover who spoke when a provider gives no diarization (HRP-646).

Whisper returns one voice for the whole recording: every segment lands as
``speaker_0``, and the analysis then scores competences without knowing
which words are the candidate's and which are the interviewer's own
question. Providers that diarize natively (Deepgram, AssemblyAI,
SpeechKit) make it unnecessary - the pass runs when the transcript came
back single-voiced, or when the provider's speakers flicker (HRP-1108,
``speaker_turns``); a tenant with the decision provider gets Jev for both.

This is role attribution, not acoustic diarization: no audio is involved,
the model reads the turns and decides which ones ask and which ones
answer. For the one-on-one interview this module transcribes that is the
whole distinction; a panel of three will collapse into two roles.

The decision provider (Jev) goes first when the tenant has one (HRP-991):
one request, one ``Choice`` per turn. Without a provider, when it gives
no answer, or for a transcript too long for one request, the LLM pass
labels the transcript exactly as before.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from pydantic import BaseModel, Field

from app.core.pii_filter import redact_pii
from app.modules.ai.prompt_sanitizer import sanitize_inline
from app.modules.recruitment.transcription_service import TranscriptSegment

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "You label the turns of a job interview transcript. The recording has "
    "no speaker separation, so you decide which numbered turns were spoken "
    "by the interviewer (the person asking questions, describing the role, "
    "steering the conversation) and which by the candidate (the person "
    "answering, describing their own experience). Return only the numbers "
    "of the interviewer's turns. Judge by content, not by length: a short "
    "acknowledgement inside a long answer still belongs to whoever was "
    "answering."
)


class _InterviewerTurns(BaseModel):
    interviewer_turns: list[int] = Field(default_factory=list)


# HRP-938 measured these on jev-1.13.0 (``model_registry.JEV_MODEL``): a
# turn answered below this confidence was right 0.83 of the time, above it
# 0.99. Recompute when the pin moves.
JEV_UNSURE_BELOW = 0.95

_JEV_SPEAKERS = ("interviewer", "candidate")
# The question form HRP-938 measured: the turn quoted in the question. The
# same turn referenced only by its index into the state scored 0.57.
_JEV_PREAMBLE = (
    "This is a job interview transcript between an interviewer and a candidate. "
)
_JEV_CRITERIA: dict[str, Any] = {
    "interviewer": (
        "The person asking questions, describing the role or the company, "
        "or steering the conversation."
    ),
    "candidate": (
        "The person answering, describing their own experience, skills or motivation."
    ),
    "unclear": "The turn alone does not tell who spoke.",
}

# Jev takes 64k tokens per request: the state plus every question, and each
# question quotes its turn and repeats the preamble and criteria. A request
# that cannot fit fails at the provider and opens the tenant's breaker, so
# a long transcript goes to the LLM pass without asking. Asking it window by
# window was measured (HRP-991, branch hrp-991-windows) and is off until
# Maxim decides: the corpus holds no long transcript to measure it on.
# ponytail: a character estimate - two characters a token (Cyrillic, the
# worst case) for the text, sent twice, and ~120 tokens of wording a turn,
# kept under three quarters of the limit; count real tokens if it bites.
_JEV_TOKEN_BUDGET = 48_000
_JEV_TOKENS_PER_QUESTION = 120


def _jev_request_fits(turns: list[str], questions: int) -> bool:
    return (
        sum(map(len, turns)) + questions * _JEV_TOKENS_PER_QUESTION <= _JEV_TOKEN_BUDGET
    )


def _jev_request(turns: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(state, questions)`` in the form HRP-938 measured - the whole
    transcript as state, each turn quoted in its own question. The
    measurement script builds its requests here too."""
    from app.modules.ai import decision_client as dc

    questions: dict[str, Any] = {
        f"t{index}": dc.Choice(
            instructions=(
                _JEV_PREAMBLE
                + f'Who spoke this turn (it is `turns[{index}]`): "{text}"?'
            ),
            criteria=_JEV_CRITERIA,
        )
        for index, text in enumerate(turns)
        if text
    }
    return {"turns": turns}, questions


def _jev_interviewer_turns(
    db, tenant_id: uuid.UUID, segments: list[TranscriptSegment]
) -> set[int] | None:
    """Interviewer turns by the decision provider; None means "no answer"."""
    from app.modules.ai import decision_client as dc

    # Strings only: the provider posts the state as JSON, where a UUID or a
    # datetime is a TypeError that counts as a provider failure.
    state, questions = _jev_request([redact_pii(seg.text) for seg in segments])
    if not questions:
        return None
    if not _jev_request_fits(state["turns"], len(questions)):
        logger.info(
            "Jev speaker roles skipped: %s turns are too long for one request",
            len(questions),
            extra={"tenant_id": str(tenant_id), "turns": len(questions)},
        )
        return None
    answers = dc.decide_sync(state, questions, tenant=tenant_id, db=db)
    if answers is None:
        return None

    interviewer: set[int] = set()
    unsure = 0
    # Our own question ids, not the response's keys: an extra key from a
    # proxy in front of the provider must not reach int().
    for qid in questions:
        answer = answers.answers.get(qid)
        if not isinstance(answer, dc.ChoiceAnswer):
            continue
        # The more probable of the two roles; "unclear" on top still
        # leaves one of them ahead, and the turn needs a speaker.
        role = max(_JEV_SPEAKERS, key=lambda r: answer.probabilities.get(r, 0.0))
        if role == "interviewer":
            interviewer.add(int(qid[1:]))
        unsure += answer.confidence < JEV_UNSURE_BELOW
    # The data for deciding on a Jev + LLM hybrid (HRP-991, second stage).
    logger.info(
        "Jev speaker roles: %s of %s turns below %.2f confidence (%.3f)",
        unsure,
        len(questions),
        JEV_UNSURE_BELOW,
        unsure / len(questions),
        extra={
            "tenant_id": str(tenant_id),
            "turns": len(questions),
            "unsure_turns": unsure,
            "unsure_share": round(unsure / len(questions), 3),
            "model": answers.model,
        },
    )
    return interviewer


def speaker_turns(
    db,
    tenant_id: uuid.UUID,
    segments: list[TranscriptSegment],
    *,
    language: str | None = None,
) -> list[TranscriptSegment]:
    """The provider's segments as the transcript's turns.

    The provider's speakers stand when it separated them. A single-voiced
    transcript (Whisper), or one whose diarization flickers (HRP-1108), is
    read as whole sentences by the role pass; without its answer a
    single-voiced transcript keeps the sentences and a flickering one its
    provider's speakers - what it had before.
    """
    from dataclasses import replace

    from app.modules.recruitment.transcription_service import (
        diarization_flickers,
        join_segments,
    )

    single = len({seg.speaker for seg in segments}) < 2
    if not single and not diarization_flickers(segments):
        return join_segments(segments)
    if not single:
        logger.info(
            "Diarization flickers: %s segments go to the role pass", len(segments)
        )
    units = join_segments(
        [replace(seg, speaker="speaker_0") for seg in segments], by_sentence=True
    )
    relabelled = label_speakers_sync(db, tenant_id, units, language=language)
    if relabelled:
        return join_segments(relabelled)
    return units if single else join_segments(segments)


def label_speakers_sync(
    db,
    tenant_id: uuid.UUID,
    segments: list[TranscriptSegment],
    *,
    language: str | None = None,
) -> list[TranscriptSegment] | None:
    """Split single-voiced segments into interviewer and candidate.

    Returns a new segment list, or ``None`` when the pass did not produce
    a usable answer — the caller keeps the single-speaker transcript, which
    is what it had before. A failure here must never cost the interview its
    transcript.
    """

    if not segments:
        return None

    interviewer = _jev_interviewer_turns(db, tenant_id, segments)
    if interviewer is None:
        interviewer = _llm_interviewer_turns(db, tenant_id, segments, language)
    if interviewer is None:
        return None

    # All turns or none means the model did not actually separate anyone —
    # a single label is what we already have, so nothing is gained by
    # rewriting the transcript with it.
    if not interviewer or len(interviewer) == len(segments):
        logger.info(
            "Speaker role labelling returned %s of %s turns as interviewer — "
            "keeping one speaker",
            len(interviewer),
            len(segments),
        )
        return None

    return [
        TranscriptSegment(
            # speaker_0 is the interviewer, matching the labels the manual
            # "Interviewer:"/"Candidate:" transcript parser assigns.
            speaker="speaker_0" if index in interviewer else "speaker_1",
            start=seg.start,
            end=seg.end,
            text=seg.text,
            confidence=seg.confidence,
        )
        for index, seg in enumerate(segments)
    ]


def _llm_interviewer_turns(
    db,
    tenant_id: uuid.UUID,
    segments: list[TranscriptSegment],
    language: str | None,
) -> set[int] | None:
    """Interviewer turns by the LLM pass (HRP-646); None on failure."""
    from app.modules.ai.llm_client import generate_json
    from app.modules.ai.model_catalog_service import resolve_dispatch_model_sync
    from app.modules.ai.providers import resolve_generation_target_sync
    from app.modules.recruitment.ai_service import RECRUITMENT_MAX_TOKENS

    # Redacted before it travels: the stored transcript is redacted too, so
    # the model sees exactly what the analysis will later read.
    turns = "\n".join(
        f"{index}: {sanitize_inline(redact_pii(seg.text))}"
        for index, seg in enumerate(segments)
        if seg.text
    )
    prompt = (
        f"Interview language: {language or 'unknown'}\n"
        f"Numbered turns:\n{turns}\n\n"
        "Return the numbers of the turns spoken by the interviewer."
    )

    try:
        creds = resolve_generation_target_sync(db, tenant_id, None)
        answer = asyncio.run(
            generate_json(
                prompt=prompt,
                system=_SYSTEM_PROMPT,
                schema=_InterviewerTurns,
                temperature=0.0,
                # The answer is a short list of integers, but a thinking
                # model spends the output budget on reasoning first: 4000
                # left long transcripts single-voiced (HRP-993). The same
                # budget as every other recruitment call; llm_client clamps
                # it per model.
                max_tokens=RECRUITMENT_MAX_TOKENS,
                credentials=creds,
                model=resolve_dispatch_model_sync(db, creds.model),
            )
        )
    except Exception:  # noqa: BLE001 - a failed role pass must not fail the transcript
        logger.exception("Speaker role labelling failed; keeping one speaker")
        return None

    if not isinstance(answer, _InterviewerTurns):
        return None

    return {i for i in answer.interviewer_turns if 0 <= i < len(segments)}


__all__ = ["label_speakers_sync", "speaker_turns"]
