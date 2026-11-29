"""Pre-check: decision-provider gates in front of the paid analysis (HRP-992).

Each document a run analyses is asked the gates that apply to it: a
resume - is it a résumé; a transcript - is it usable and, when speech
recognition produced it, is it in the tenant's AI content language (the
hint the recogniser got; a tenant without one, or text pasted in, is not
asked). A rejected main document stops the run before
``FIRST_LLM_STAGE``, and the credits come back as on a cancel there; the
caller decides what a rejected context document means (a full run leaves
the resume out and goes on). Fail-open: no provider, or no answer from it,
and the analysis runs exactly as before.

The questions, the request form and the thresholds are the ones HRP-938
measured: one gate per request, the document as state, the expected
language only in the language question's state. Changing any of them
invalidates the thresholds.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from app.core.pii_filter import redact_pii

logger = logging.getLogger(__name__)

GATES = ("is_resume", "transcript_usable", "language_matches")

# Fitted in HRP-938 on jev-1.13.0 (``model_registry.JEV_MODEL``); recompute
# when the pin moves. ``transcript_usable`` sits in a narrow gap - junk
# scored up to 0.60, the most doubtful good transcript (an offer talk) 0.79:
# recheck it whenever a new kind of junk turns up.
THRESHOLDS = {"is_resume": 0.55, "transcript_usable": 0.70, "language_matches": 0.50}

# Stored on the run and the interview; the UI words them in the reader's
# language.
REJECTION_CODES = {
    "is_resume": "analysis_precheck_not_resume",
    "transcript_usable": "analysis_precheck_transcript_unusable",
    "language_matches": "analysis_precheck_wrong_language",
}

_QUESTIONS = {
    "is_resume": (
        "Is the `document` a candidate's résumé (CV), as opposed to another kind "
        "of document such as a cover letter, a contract, an invoice, a job "
        "posting, a certificate, correspondence or unreadable text?"
    ),
    "transcript_usable": (
        "Is the `document` text the transcript of a job interview conversation "
        "between an interviewer and a candidate, complete and coherent enough "
        "to be analysed? A fragment, recogniser noise or repetition, a "
        "monologue of one person, a conversation of another kind, or empty "
        "text is not usable."
    ),
    "language_matches": (
        "Is the `document` text written in the language named in "
        "`expected_language`? Answer yes only when that is the main language "
        "of the text; isolated foreign terms do not count."
    ),
}

_LANGUAGE_NAMES = {"en": "English", "de": "German", "ru": "Russian"}

# Jev takes 32k tokens per question (state + question). A byte-level
# tokenizer never makes more tokens than the text has UTF-8 bytes, so the
# head of the document cut at 30k bytes fits whatever the script. The gates
# read the head of a long document; its first minutes are as telling as
# the rest.
MAX_DOCUMENT_BYTES = 30_000


def check(
    db: Any,
    tenant_id: uuid.UUID,
    *,
    document: str,
    gates: tuple[str, ...],
    expected_language: str | None,
) -> dict[str, Any] | None:
    """The record of the first gate ``document`` fails, else None.

    ``gates`` are the ones that apply to the document. The language gate is
    asked only with an expected language. None also means "no answer"
    (provider off, failed, unpinned model) - fail-open.
    """
    from app.modules.ai import decision_client as dc

    # Strings only: the provider posts the state as JSON.
    head = redact_pii(document).encode()[:MAX_DOCUMENT_BYTES].decode(errors="ignore")
    for gate in GATES:
        if gate not in gates:
            continue
        state = {"document": head}
        if gate == "language_matches":
            if expected_language is None:
                continue
            state["expected_language"] = _LANGUAGE_NAMES.get(
                expected_language, expected_language
            )
        answers = dc.decide_sync(
            state,
            {gate: dc.Noul(instructions=_QUESTIONS[gate])},
            tenant=tenant_id,
            db=db,
        )
        answer = answers.answers.get(gate) if answers is not None else None
        if not isinstance(answer, dc.NoulAnswer):
            continue
        rejected = answer.probability < THRESHOLDS[gate]
        logger.info(
            "Pre-check %s: %s",
            gate,
            "rejected" if rejected else "passed",
            extra={"tenant_id": str(tenant_id), "probability": answer.probability},
        )
        if rejected and answers is not None:
            return {
                "rejected_by": gate,
                "probability": answer.probability,
                "model": answers.model,
            }
    return None


__all__ = ["GATES", "REJECTION_CODES", "THRESHOLDS", "check"]
