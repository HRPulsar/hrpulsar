"""Celery side of the AI decomposition (HRP-755, HRP-775).

A copy of ``ai_competence_generation.tasks`` cut down to two LLM calls
(``v2work.v5``, decision 2026-09-10): load the ``pending`` row, flip to
``running``, split the description into steps with the first call, then
classify the fixed list with the second - the capability codes of the
first call stay in the payload as ``first_pass_codes`` next to the final
ones (HRP-949: the comparison of the two passes on live data), its titles,
descriptions and scales stay. Only
catalog codes are kept, then the payload is persisted, the row flipped to
``ready`` and the credits consumed in one commit - a run that fails or is
cancelled at any point is never charged. The reaper beat job frees a
container whose worker died without updating its row.

``split_steps`` / ``classify_steps`` are the two calls on their own, so
the request-path reclassification (``service.reclassify_step``) and the
review script (``scripts/run_decomposition_review.py``) run the same
prompts as the worker.

Since W6 a step's ``SKILL.md`` is generated here too (§5.12): three
minutes of HTTP is proxy-timeout territory, a closed tab used to lose a
file that had in fact been written, and the bulk generation of §5.11 is
not synchronous at all. Same split as a decomposition - the handler
prechecks, the task consumes in the commit that writes the file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import ai_usage_hooks, billing_hooks
from app.core.celery_app import celery
from app.core.errors import AppError, exception_summary
from app.core.redis import redis_client

# Under its old local name: the tasks below call it, and tests swap it here.
from app.core.task_runner import run_with_async_session as _run_with_async_session
from app.modules.ai import runtime as ai_runtime
from app.modules.work import prompts
from app.modules.work.models import (
    ERROR_CODES,
    HOURS_PER_RUN_MAX,
    HOURS_PER_RUN_MIN,
    QUOTE_MAX,
    RUNS_PER_YEAR_MAX,
    WorkDecompositionSession,
    WorkStepSkill,
)
from app.modules.work.schemas import (
    DecompositionSchema,
    GeneratedSkillSchema,
    StepClassification,
    classification_schema,
)
from app.modules.work.service import demo_preset, release_session_hold

logger = logging.getLogger(__name__)

# No heartbeat refreshes updated_at during an LLM call (compgen has one),
# so the cutoff counts from the run's start and again from the phase flip.
# A healthy call is about a minute; the full retry budget (attempts x 600 s
# SDK timeout) is far longer, and a run reaped mid-call is not charged -
# the worker's guarded flip sees the row is no longer running and drops
# the answer.
REAPER_STUCK_AGE_MINUTES = 30
MIN_ATTEMPTS = 3
WS_EVENT = "work.session.updated"

# HRP-921 (a): the breakdown samples nothing - the same text must give the
# same steps and verdicts, whatever the tenant's effort preset says. One
# place for the parameters; ``llm_client`` hands each to the models that
# take it: all three to the OpenAI chat families (gpt-4*) and Gemini
# 1.x/2.x, only the seed to GPT-5+ and Gemini 3.x/4, the temperature to the
# Anthropic models that still accept one - Sonnet 5 and later accept none,
# and there the result cache below is what keeps a repeated text stable.
DETERMINISTIC_GENERATION: dict[str, Any] = {"temperature": 0.0, "top_p": 1.0, "seed": 0}
# Output budget of the split and the classification (HRP-995). Both calls
# think before they answer and the thinking counts against max_tokens:
# the default 8192 cut a 15-step process off in the HRP-961 measurement.
# 32768 is the largest budget proven without streaming (HRP-432);
# llm_client clamps it per model. Only the tokens used are billed.
BREAKDOWN_MAX_TOKENS = 32768

# HRP-921 (b): a finished breakdown by the normalised text it was made from,
# in Redis for 30 days. The same text run again by the same company gets the
# stored steps without a model call and without a charge. The key carries
# the company - another company's identical text is a miss: it pays for its
# own breakdown and learns nothing about who analysed the text before - and
# everything else the answer depends on: the prompt version, the model, the
# directive for the content language and the catalog in force. Text
# normalisation: NFKC, trimmed, runs of whitespace collapsed; the case is
# kept - names and abbreviations are signal. HRP-952: the company context
# the prompt carries is in the key too - an edited context is a miss.
BREAKDOWN_CACHE_TTL_S = 30 * 24 * 3600


def _normalised(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split())


def breakdown_cache_key(
    container: Mapping[str, Any],
    *,
    tenant_id: uuid.UUID | str,
    language: str,
    model: str,
    catalog: str,
    company_context: Sequence[str] = (),
) -> str:
    material = json.dumps(
        {
            # Only when there is one: a company without a context sends the
            # prompt it sent before, and its stored breakdowns still answer.
            **({"context": list(company_context)} if company_context else {}),
            "tenant": str(tenant_id),
            "container": {
                key: _normalised(container.get(key))
                for key in ("type", "title", "description", "goal")
            },
            "language": language,
            "model": model,
            "prompt": prompts.PROMPT_VERSION,
            # The catalog as the model reads it, not its version: a
            # quarterly revision rewrites a verdict in the table without
            # bumping CATALOG_VERSION, and the prompt changes with it.
            "catalog": hashlib.sha256(catalog.encode()).hexdigest(),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return "work:breakdown:" + hashlib.sha256(material.encode()).hexdigest()


async def _cached_breakdown(key: str) -> dict[str, Any] | None:
    """A Redis outage, or a corrupt or foreign value under the key, is a
    miss: the run then pays for a model call rather than fail."""
    try:
        async with redis_client() as client:
            raw = await client.get(key)
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        logger.warning("work breakdown cache unavailable", exc_info=True)
        return None


async def _remember_breakdown(key: str, payload: dict[str, Any]) -> None:
    try:
        async with redis_client() as client:
            await client.set(
                key, json.dumps(payload, ensure_ascii=False), ex=BREAKDOWN_CACHE_TTL_S
            )
    except Exception:  # noqa: BLE001
        logger.warning("work breakdown cache write failed", exc_info=True)


async def _broadcast(
    sess: WorkDecompositionSession,
    *,
    error_code: str | None = None,
    error_message: str | None = None,
) -> None:
    """Best-effort status fan-out; the editor polls anyway."""
    try:
        from app.core.websocket import manager

        payload: dict[str, Any] = {
            "type": WS_EVENT,
            "payload": {
                "session_id": str(sess.id),
                "container_id": str(sess.container_id),
                "status": sess.status,
                "phase": sess.phase,
            },
        }
        if error_code:
            payload["payload"]["error_code"] = error_code
        if error_message:
            payload["payload"]["error_message"] = error_message
        await manager.publish_to_user(
            str(sess.tenant_id), str(sess.user_id), payload, heed_pause=False
        )
    except Exception:  # noqa: BLE001
        logger.exception("work decomposition ws broadcast failed")


async def _terminate(
    db: AsyncSession,
    sess: WorkDecompositionSession,
    *,
    error_code: str,
    message: str,
    commit: bool = True,
) -> dict[str, Any]:
    """``commit=False`` for the reaper, which ends a whole sweep in one
    transaction and broadcasts once it is in."""
    sess.status = "error"
    sess.phase = None
    sess.error_code = error_code
    sess.error_message = message[:2000]
    sess.finished_at = datetime.now(UTC)
    # The run is over and nothing will be charged against its hold
    # (HRP-547); a cancel released its own on the way past.
    await release_session_hold(db, sess.tenant_id, sess.id)
    if commit:
        await db.commit()
        await _broadcast(sess, error_code=error_code, error_message=sess.error_message)
    return {"status": "error", "session_id": str(sess.id), "error_code": error_code}


async def _force_terminate_running(
    session_factory: async_sessionmaker[AsyncSession],
    session_id: uuid.UUID,
    exc: BaseException,
    *,
    tokens_used: int | None = None,
) -> None:
    """After an unexpected crash the body's session may be unusable: open a
    fresh one and flip the row so the container's active-run slot frees.
    ``tokens_used``: what the run's calls reported before it crashed."""
    async with session_factory() as db:
        sess = await db.get(WorkDecompositionSession, session_id)
        if sess is None or sess.status not in ("pending", "running"):
            return
        if tokens_used is not None:
            sess.tokens_used = tokens_used
        if ai_runtime.is_refusal(exc):
            # A refusal with a reason (HRP-1005): "crashed" would send the
            # reader to try again, which changes nothing.
            await _terminate(db, sess, error_code=exc.code, message=str(exc.detail))
            return
        await _terminate(
            db,
            sess,
            error_code="service_error",
            # The class name is as much of an unexpected exception as a
            # reader gets; ``execute_session`` logged the traceback.
            message=f"Decomposition crashed: {type(exc).__name__}",
        )


def _hours(step: Mapping[str, Any]) -> dict[str, Any]:
    """W6: the two estimates, an out-of-range one dropped rather than
    clamped - a clamped number would be our invention, a missing one
    reads as "hours not set" and stays out of the shares.

    HRP-1327: positive hours below what the column holds are the one
    exception - they become its smallest value. A step that takes seconds
    has hours, and dropped they read as an estimate the model never gave."""
    hours, runs = step.get("hours_per_run"), step.get("runs_per_year")
    if runs is not None and math.isfinite(runs):
        # The schema takes a number: a model that answers 0.5 for a biennial
        # step must not fail the whole paid answer over an integer. NaN and
        # infinity (``json`` accepts both) are left for the range check
        # below to drop - ``round`` would raise on them.
        runs = round(runs)
    if hours is not None and 0 < hours < HOURS_PER_RUN_MIN:
        hours = HOURS_PER_RUN_MIN
    if hours is not None and not HOURS_PER_RUN_MIN <= hours <= HOURS_PER_RUN_MAX:
        logger.warning("work decomposition: dropped hours_per_run=%r", hours)
        hours = None
    if runs is not None and not 1 <= runs <= RUNS_PER_YEAR_MAX:
        logger.warning("work decomposition: dropped runs_per_year=%r", runs)
        runs = None
    return {"hours_per_run": hours, "runs_per_year": runs}


def _normalise(steps: Sequence[Mapping[str, Any]], valid_codes: set[str]) -> dict:
    """Keep catalog codes only, and one evidence entry per kept code
    (HRP-776): evidence for an unknown or dropped code goes with it, a
    quote is cut to ``QUOTE_MAX``. The hours estimate is range-checked,
    and how many of the model's numbers that check dropped goes into the
    payload next to the steps (HRP-1327): a session whose steps show no
    hours says through the API whether the model gave none or we threw
    them away."""
    out = []
    dropped = {"hours_per_run": 0, "runs_per_year": 0}
    for step in steps:
        wanted = list(dict.fromkeys(step.get("primitives") or []))
        codes = [c for c in wanted if c in valid_codes]
        if len(codes) != len(wanted):
            logger.warning(
                "work decomposition: dropped unknown codes %s on %r",
                sorted(set(wanted) - valid_codes),
                step.get("title"),
            )
        evidence: dict[str, dict[str, Any]] = {}
        for e in step.get("evidence") or []:
            if e["code"] in codes and e["code"] not in evidence:
                evidence[e["code"]] = {
                    "code": e["code"],
                    "quote": (e.get("quote") or "")[:QUOTE_MAX],
                    "confidence": e["confidence"],
                }
        kept = _hours(step)
        for key, value in kept.items():
            dropped[key] += step.get(key) is not None and value is None
        out.append(
            {
                **step,
                **kept,
                "primitives": codes,
                "evidence": list(evidence.values()),
            }
        )
    return {"steps": out, "dropped": dropped}


def _max_attempts(tenant_settings: Any) -> int:
    from app.modules.ai_settings import service as ai_settings_service

    return max(
        MIN_ATTEMPTS, ai_settings_service.get_effective_max_retries(tenant_settings)
    )


def _failure_message(exc: RuntimeError, phase: str) -> tuple[str, str]:
    """``error_message`` is shown to everyone who reads the container, so
    the provider's own words - which can quote the prompt, the endpoint or
    a response body from whatever that endpoint really is - go to the log
    and the row keeps our code."""
    code = str(exc) or "service_error"
    logger.warning(
        "work decomposition failed while %s (%s): %s",
        phase,
        code,
        exception_summary(exc.__cause__ or exc),
    )
    message = {
        "output_truncated": "Model output exceeded the output-token budget",
        "wrong_language": "The steps came back in the wrong language",
    }.get(code, f"Decomposition failed while {phase}")
    return code, message


# --- The two calls ----------------------------------------------------------
# Both raise ``RuntimeError(error_code)`` after the retry budget, like
# ``ai_runtime.generate_with_retries`` they wrap. ``container`` is the
# snapshot dict (type / title / description / goal), ``primitives`` the
# active catalog rows in catalog order.


def _language(tenant_settings: Any) -> str:
    from app.modules.ai_settings import service as ai_settings_service

    return ai_settings_service.build_language_directive(tenant_settings)


def _company_context(tenant_settings: Any) -> list[str]:
    """HRP-952: the company context of the AI settings, the block the skill
    generation gets - ``build_system_prompt_extras`` after its first entry,
    the language directive, which the breakdown places itself. Empty when
    the company wrote none."""
    from app.modules.ai_settings import service as ai_settings_service

    return ai_settings_service.build_system_prompt_extras(tenant_settings)[1:]


# HRP-1239: the steps are checked against the content language by the script
# they are written in - the share of Cyrillic among the letters of their
# titles and descriptions - whatever the prompt asked for and whatever
# language the description is in. A generated text quotes names from the
# description, so the bar is where the other script takes over, not where
# it shows up.
# - English or German fails when a title or a description is Cyrillic alone
#   - a step left untranslated among translated ones, often too few for a
#   share to catch - or when Cyrillic is the majority of the letters: of all
#   of them, of the titles, of the descriptions. A share is taken only where
#   one long quoted name is unlikely to be most of the letters: the whole
#   from three steps and 40 letters, the titles or the descriptions on their
#   own from 100 - a breakdown's few descriptions may be one sentence naming
#   a Russian document. Under those floors Russian steps that each carry a
#   Latin name pass, and above them three short titles beside one long name
#   still fail. A title or a description that is a Russian name alone costs
#   a retry, whose correction asks for the work to be named, and fails only
#   if the model repeats it.
# - Russian fails when Cyrillic is nearly absent, from all of it or from the
#   titles: it is written with Latin names and terms (Jira, SLA, code review)
#   by the dozen, so one title in Latin letters is no leak. No floor here:
#   a short answer all in English is the leak this check is for, and one
#   all in jargon goes against the prompt.
# ponytail: a script check. It cannot tell English from German, or any two
# languages of one script apart - English and German share theirs, and only
# the prompt keeps them apart; a real detector goes here when that leaks.
CYRILLIC_LANGUAGES = frozenset({"ru"})
MAX_CYRILLIC_SHARE_IN_LATIN = 0.5
MIN_CYRILLIC_SHARE_IN_CYRILLIC = 0.1
MIN_STEPS_FOR_THE_WHOLE = 3
MIN_LETTERS_FOR_THE_WHOLE = 40
MIN_LETTERS_FOR_A_PART = 100
# Shorter, a title may be a name alone.
MIN_LETTERS_OF_A_TEXT = 5


def _cyrillic_share(texts: Iterable[str], *, at_least: int = 1) -> float | None:
    """Among the letters of ``texts``; None below ``at_least`` letters."""
    letters = [ch for text in texts for ch in text if ch.isalpha()]
    if len(letters) < at_least:
        return None
    cyrillic = sum(unicodedata.name(ch, "").startswith("CYRILLIC") for ch in letters)
    return cyrillic / len(letters)


def _in_content_language(
    steps: Sequence[Mapping[str, Any]], language: str | None
) -> bool:
    """``language`` is the content language's code; one the directive does
    not know is answered in English, so it reads as a Latin one here."""
    titles = [step.get("title") or "" for step in steps]
    descriptions = [step.get("description") or "" for step in steps]
    # HRP-1280: a phase is written text too, judged with the rest.
    texts = titles + descriptions + [step.get("phase") or "" for step in steps]
    if language in CYRILLIC_LANGUAGES:
        return all(
            share is None or share >= MIN_CYRILLIC_SHARE_IN_CYRILLIC
            for share in (_cyrillic_share(texts), _cyrillic_share(titles))
        )
    if any(
        _cyrillic_share([text], at_least=MIN_LETTERS_OF_A_TEXT) == 1 for text in texts
    ):
        return False
    whole = (
        _cyrillic_share(texts, at_least=MIN_LETTERS_FOR_THE_WHOLE)
        if len(steps) >= MIN_STEPS_FOR_THE_WHOLE
        else None
    )
    return all(
        share is None or share <= MAX_CYRILLIC_SHARE_IN_LATIN
        for share in (
            whole,
            _cyrillic_share(titles, at_least=MIN_LETTERS_FOR_A_PART),
            _cyrillic_share(descriptions, at_least=MIN_LETTERS_FOR_A_PART),
        )
    )


async def split_steps(
    container: Mapping[str, Any],
    *,
    primitives: Sequence[Any],
    tenant_settings: Any,
    credentials: Any,
    model: str | None,
    max_attempts: int,
    still_wanted: Callable[[], Awaitable[bool]] | None = None,
) -> list[dict[str, Any]]:
    """Phase one: the v4 prompt as it was - steps with their attributes.
    The codes it returns are a first guess the second phase replaces; the
    worker keeps them in the payload for the comparison (HRP-949).

    HRP-1239: an answer that is not in the content language is asked for
    once more, told what was wrong with it; a second one raises
    ``RuntimeError("wrong_language")`` - a failed call like any other, so
    the worker ends the run unbilled and releases its hold. The second call
    is made only while ``still_wanted()`` - the run was not cancelled during
    the first - and samples: a pinned request would repeat the answer."""
    language = f"{_language(tenant_settings)} {prompts.LANGUAGE_RULE}"
    attempts: tuple[tuple[str, dict[str, Any]], ...] = (
        ("", DETERMINISTIC_GENERATION),
        (f"\n\n{prompts.LANGUAGE_CORRECTION}", {}),
    )
    for attempt, (correction, sampling) in enumerate(attempts):
        if attempt and still_wanted is not None and not await still_wanted():
            # Not an error code: the run is already over, and the worker's
            # handler returns its status as it finds it.
            raise RuntimeError("cancelled")
        parsed, _ = await ai_runtime.generate_with_retries(
            # Restated last: the JSON schema and the English examples come
            # after the system prompt and would otherwise out-argue the
            # directive.
            user_prompt=(
                f"{prompts.build_user_prompt(container)}\n\n{language}{correction}"
            ),
            # The shared prefix alone in the first block - the same bytes on
            # both calls of a session and for every tenant, so the provider
            # caches it (HRP-951); the directive and the company context
            # vary by tenant and follow.
            system=[
                prompts.build_system_prompt(primitives),
                language,
                *_company_context(tenant_settings),
            ],
            max_tokens=BREAKDOWN_MAX_TOKENS,
            schema=DecompositionSchema,
            tenant_settings=tenant_settings,
            max_attempts=max_attempts,
            credentials=credentials,
            model=model,
            **sampling,
        )
        assert isinstance(parsed, DecompositionSchema)
        steps = [s.model_dump() for s in parsed.steps]
        if _in_content_language(steps, tenant_settings.content_language):
            return steps
        logger.warning(
            "work decomposition: the steps are not in the content language %r",
            tenant_settings.content_language,
        )
    raise RuntimeError("wrong_language")


async def classify_steps(
    container: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    *,
    primitives: Sequence[Any],
    tenant_settings: Any,
    credentials: Any,
    model: str | None,
    max_attempts: int,
    only: int | None = None,
    comment: str | None = None,
) -> list[dict[str, Any]]:
    """Phase two: codes, responsibility and output type for the fixed
    list, one entry per step in order. With ``only`` (a 0-based index) the
    same prompt classifies that one step, the rest being context, and the
    result is a one-element list."""
    language = _language(tenant_settings)
    schema = classification_schema(1 if only is not None else len(steps))
    parsed, _ = await ai_runtime.generate_with_retries(
        user_prompt=(
            f"{prompts.build_classify_user_prompt(container, steps, only=only, comment=comment)}"
            f"\n\n{language}"
        ),
        system=[
            *prompts.classify_system_blocks(primitives),
            language,
            *_company_context(tenant_settings),
        ],
        max_tokens=BREAKDOWN_MAX_TOKENS,
        schema=schema,
        tenant_settings=tenant_settings,
        max_attempts=max_attempts,
        credentials=credentials,
        model=model,
        **DETERMINISTIC_GENERATION,
    )
    return [
        StepClassification.model_validate(c).model_dump()
        for c in parsed.model_dump()["steps"]
    ]


async def _deliver(
    db: AsyncSession,
    sess: WorkDecompositionSession,
    payload: dict[str, Any],
    *,
    charge: bool,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Flip the row to ``ready`` with the payload and settle the credits.

    A cancel (or the reaper) may have landed during the LLM call: the
    answer is discarded and nothing is billed. The flip is guarded on the
    row so a cancel committed between the check and the write cannot be
    overwritten - and then charged. ``charge=False`` is a result served
    from the cache (HRP-921): no model was called, nothing is consumed,
    the hold goes either way.
    """
    flipped = await db.execute(
        update(WorkDecompositionSession)
        .where(
            WorkDecompositionSession.id == sess.id,
            WorkDecompositionSession.status == "running",
        )
        .values(
            status="ready",
            phase=None,
            payload=payload,
            finished_at=datetime.now(UTC),
            **(usage or {}),
        )
        .returning(WorkDecompositionSession.id)
    )
    if flipped.scalar_one_or_none() is None:
        session_id = sess.id
        await db.rollback()
        if usage:
            await _keep_usage(db, session_id, usage)
        await db.refresh(sess)
        return {"status": sess.status, "session_id": str(sess.id)}
    params = sess.params or {}
    # HRP-922: ``free`` - a run of the public check's sandbox, never charged.
    if charge and not params.get("free"):
        await billing_hooks.consume_action(
            db,
            sess.tenant_id,
            sess.user_id,
            params.get("billing_action") or "work_decomposition.start",
            amount_override=params.get("cost"),
        )
    await release_session_hold(db, sess.tenant_id, sess.id)
    await db.commit()
    await db.refresh(sess)
    await _broadcast(sess)
    return {"status": "ready", "session_id": str(sess.id)}


def _token_usage(
    sess: WorkDecompositionSession,
    split: Sequence[ai_usage_hooks.CallRecord],
    classify: Sequence[ai_usage_hooks.CallRecord] = (),
) -> dict[str, Any]:
    """HRP-950: the tokens the run's calls reported, every attempt counted -
    the total in ``tokens_used``, the two phases next to the run's own
    bookkeeping in ``params``: one column holds no breakdown, and the
    journal's rows (EE) carry no phase."""
    from app.modules.ai import llm_client

    calls = [*split, *classify]
    usage: dict[str, Any] = {
        "tokens_used": llm_client.tokens_used(calls),
        "params": {
            **(sess.params or {}),
            "tokens": {
                "splitting": llm_client.tokens_used(split),
                "classifying": llm_client.tokens_used(classify),
            },
        },
    }
    # The model that answered, not the one asked for: a processor
    # substitute (HRP-1005) is what the tokens were spent on.
    if answered := llm_client.answered_by(calls):
        usage["llm_model"] = answered
    return usage


async def _keep_usage(
    db: AsyncSession, session_id: uuid.UUID, usage: dict[str, Any]
) -> None:
    """A run cancelled or reaped under its call spent what the call reported:
    the tokens go on the row whatever its status. By id: after a rollback
    the loaded row is expired."""
    await db.execute(
        update(WorkDecompositionSession)
        .where(WorkDecompositionSession.id == session_id)
        .values(**usage)
    )
    await db.commit()


def _bind_session_context(sess: Any) -> None:
    """HRP-964: attribute the run's model calls to the decomposition session.
    Reset by celery_signals.on_task_postrun. HRP-922: a run made for another
    record - the public check - names that record in ``usage_entity``."""
    params = sess.params or {}
    entity = params.get("usage_entity") or {}
    ai_usage_hooks.bind(
        tenant_id=sess.tenant_id,
        user_id=sess.user_id,
        action=params.get("billing_action") or "work_decomposition.start",
        entity_type=entity.get("type") or "work_container",
        entity_id=uuid.UUID(entity["id"]) if entity.get("id") else sess.container_id,
        work_unit_id=ai_usage_hooks.work_unit_id_or(sess.id),
    )


async def _execute_body(
    session_factory: async_sessionmaker[AsyncSession], session_id: uuid.UUID
) -> dict[str, Any]:
    from app.modules.ai import llm_client
    from app.modules.ai_settings import service as ai_settings_service
    from app.modules.primitives.models import Primitive

    async with session_factory() as db:
        sess = await db.get(WorkDecompositionSession, session_id)
        if sess is None:
            logger.warning("work decomposition session %s not found", session_id)
            return {"status": "missing"}
        if sess.status != "pending":
            return {"status": sess.status, "session_id": str(sess.id)}
        sess.status = "running"
        sess.phase = "splitting"
        await db.commit()
        await _broadcast(sess)
        _bind_session_context(sess)

        tenant_settings = await ai_settings_service.get_or_default(db, sess.tenant_id)
        language = (sess.params or {}).get("content_language")
        if language:
            # HRP-922: the public check answers in the visitor's language, not
            # the sandbox's; HRP-1208: a demo preset run keeps the language it
            # was started in. Detached first: nothing may write it back.
            if tenant_settings in db:
                db.expunge(tenant_settings)
            tenant_settings.content_language = language
        effective_model = await ai_settings_service.get_effective_model_async(
            db, tenant_settings
        )
        primitives = (
            (
                await db.execute(
                    select(Primitive)
                    .where(Primitive.retired_in.is_(None))
                    .order_by(Primitive.sort_index, Primitive.code)
                )
            )
            .scalars()
            .all()
        )
        container = sess.base_snapshot.get("container") or {}
        max_attempts = _max_attempts(tenant_settings)
        # A cancel may have landed since the running flip: check before
        # paying for the call.
        await db.refresh(sess, attribute_names=["status"])
        if sess.status == "cancelled":
            return {"status": "cancelled", "session_id": str(sess.id)}
        # HRP-1208: the demo's own process, unchanged - the steps prepared
        # with the seed, through the same flip as a model's answer, so the
        # screen tells the two apart by speed alone. No call, no charge.
        preset = await demo_preset(
            db, sess.tenant_id, container, language=tenant_settings.content_language
        )
        if preset is not None:
            return await _deliver(db, sess, preset, charge=False)
        # Not on the preset: a model's answer, served now or from the cache.
        sess.llm_model = effective_model
        codes = {p.code for p in primitives}
        cache_key = breakdown_cache_key(
            container,
            tenant_id=sess.tenant_id,
            language=_language(tenant_settings),
            model=effective_model,
            catalog=prompts.build_system_prompt(primitives)
            + prompts.build_classify_system_prompt(primitives),
            company_context=_company_context(tenant_settings),
        )
        cached = await _cached_breakdown(cache_key)
        if cached is not None:
            # HRP-921: this text was broken down before - the stored steps,
            # no model call, no charge.
            return await _deliver(db, sess, cached, charge=False)
        if (sess.params or {}).get("preset"):
            # HRP-1208: started as the demo's preset - free, so neither
            # prechecked nor held - and the snapshot no longer is the preset.
            # A paid call is never made unchecked: the balance is asked now,
            # and a refusal ends the run the way a refused start does.
            action = sess.params.get("billing_action") or "work_decomposition.start"
            try:
                cost = await billing_hooks.resolve_cost(db, sess.tenant_id, action)
                await billing_hooks.precheck_action(
                    db, sess.tenant_id, action, amount_override=cost
                )
            except AppError as exc:
                return await _terminate(
                    db,
                    sess,
                    error_code=exc.code if exc.code in ERROR_CODES else "service_error",
                    message="Could not start the decomposition",
                )
        credentials = await ai_runtime.resolve_credentials(
            db, sess.tenant_id, effective_model
        )
        call: dict[str, Any] = {
            "primitives": primitives,
            "tenant_settings": tenant_settings,
            "credentials": credentials,
            "model": effective_model,
            "max_attempts": max_attempts,
        }
        # Last statement before an LLM phase: the commit releases the
        # connection, so the idle-in-transaction timeout cannot kill it
        # under a long call. Nothing may touch ``db`` until the call ends.
        await db.commit()

        async def still_running() -> bool:
            # HRP-1239: between the split's answer and its retry - a cancel
            # during the first call spares the second one, and the commit
            # releases the connection again before it.
            await db.refresh(sess, attribute_names=["status"])
            running = sess.status == "running"
            await db.commit()
            return running

        try:
            with llm_client.collect_usage() as split_calls:
                steps = await split_steps(container, **call, still_wanted=still_running)
        except RuntimeError as exc:
            await db.refresh(sess, attribute_names=["status"])
            if sess.status != "running":
                # Cancelled (or reaped) while the model was failing.
                await _keep_usage(db, sess.id, _token_usage(sess, split_calls))
                return {"status": sess.status, "session_id": str(sess.id)}
            code, message = _failure_message(exc, "splitting")
            for column, value in _token_usage(sess, split_calls).items():
                setattr(sess, column, value)
            return await _terminate(db, sess, error_code=code, message=message)

        # Between the phases: a cancel or the reaper ends the run unbilled,
        # and the phase flip refreshes updated_at for the reaper's cutoff.
        await db.refresh(sess, attribute_names=["status"])
        if sess.status != "running":
            await _keep_usage(db, sess.id, _token_usage(sess, split_calls))
            return {"status": sess.status, "session_id": str(sess.id)}
        sess.phase = "classifying"
        await db.commit()
        await _broadcast(sess)

        try:
            with llm_client.collect_usage() as classify_calls:
                classes = await classify_steps(container, steps, **call)
        except RuntimeError as exc:
            await db.refresh(sess, attribute_names=["status"])
            if sess.status != "running":
                await _keep_usage(
                    db, sess.id, _token_usage(sess, split_calls, classify_calls)
                )
                return {"status": sess.status, "session_id": str(sess.id)}
            code, message = _failure_message(exc, "classifying")
            usage = _token_usage(sess, split_calls, classify_calls)
            for column, value in usage.items():
                setattr(sess, column, value)
            return await _terminate(db, sess, error_code=code, message=message)
        merged = [
            # HRP-949: the first call's codes, filtered like the final ones,
            # stay next to them for the comparison of the two passes on live
            # data; nothing on screen reads them.
            {
                **step,
                **cls,
                "first_pass_codes": [
                    c for c in dict.fromkeys(step.get("primitives") or []) if c in codes
                ],
            }
            for step, cls in zip(steps, classes, strict=True)
        ]
        payload = _normalise(merged, codes)
        result = await _deliver(
            db,
            sess,
            payload,
            charge=True,
            usage=_token_usage(sess, split_calls, classify_calls),
        )
        # Kept only once paid for: a run cancelled during the model call is
        # billed nothing, and its answer must not serve the next run on the
        # same text from the cache for free.
        if result["status"] == "ready":
            await _remember_breakdown(cache_key, payload)
        return result


async def execute_session(
    session_factory: async_sessionmaker[AsyncSession], session_id: uuid.UUID
) -> dict[str, Any]:
    """Drive one session pending -> ready/error. Separate from the Celery
    task so tests call it with their own session factory."""
    # ponytail: no heartbeat pulser (HRP-122) - two LLM calls of about a
    # minute each; add it if /health/celery flips during a decomposition or
    # the 30-minute reaper cutoff proves too tight.
    from app.modules.ai import llm_client

    try:
        # HRP-950: every call of the run, for a crash that leaves no phase
        # behind to write them.
        with llm_client.collect_usage() as calls:
            return await _execute_body(session_factory, session_id)
    except Exception as exc:  # noqa: BLE001 - the row must not stay running
        logger.exception("work decomposition %s crashed", session_id)
        try:
            await _force_terminate_running(
                session_factory,
                session_id,
                exc,
                tokens_used=llm_client.tokens_used(calls),
            )
        except Exception:  # noqa: BLE001
            logger.exception("work decomposition %s: could not mark error", session_id)
        return {
            "status": "error",
            "session_id": str(session_id),
            "error_code": "service_error",
        }


@celery.task(bind=True, max_retries=0, name="work.run_decomposition_session")
def run_decomposition_session(self, session_id_str: str) -> dict[str, Any]:
    session_id = uuid.UUID(session_id_str)
    return _run_with_async_session(lambda sf: execute_session(sf, session_id))


async def _reap_stuck_sessions_body(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """OOM / SIGKILL / host reboot leave a row in ``running`` forever, a
    broker that lost the message leaves one in ``pending`` - either holds
    the container's active-run slot. Flip such rows to ``error``."""
    cutoff = datetime.now(UTC) - timedelta(minutes=REAPER_STUCK_AGE_MINUTES)
    message = (
        f"Decomposition worker exited without finishing within "
        f"{REAPER_STUCK_AGE_MINUTES} minutes."
    )
    async with session_factory() as db:
        rows = await db.execute(
            select(WorkDecompositionSession).where(
                WorkDecompositionSession.status.in_(("pending", "running")),
                WorkDecompositionSession.updated_at < cutoff,
            )
        )
        stuck = list(rows.scalars().all())
        for sess in stuck:
            await _terminate(
                db, sess, error_code="reaped_stuck", message=message, commit=False
            )
        if stuck:
            # One sweep, one transaction: the rows were selected together
            # and nothing about one of them depends on another.
            await db.commit()
            for sess in stuck:
                await _broadcast(
                    sess, error_code="reaped_stuck", error_message=sess.error_message
                )
    return {"reaped": len(stuck)}


@celery.task(bind=True, max_retries=0, name="work.reap_stuck_sessions")
def reap_stuck_sessions(self) -> dict[str, Any]:
    return _run_with_async_session(_reap_stuck_sessions_body)


# --- The step's SKILL.md (W6, §5.12) ----------------------------------------


async def _release_skill_hold(
    db: AsyncSession, tenant_id: uuid.UUID, skill_id: uuid.UUID
) -> None:
    """Drop the hold the handler took for this run (HRP-547). Idempotent,
    and the expiry sweep is the backstop for a run that never reached
    here at all."""
    from app.modules.work.router import SKILL_RESERVE_ENTITY

    await billing_hooks.release_action(
        db,
        tenant_id,
        entity_type=SKILL_RESERVE_ENTITY,
        entity_id=skill_id,
        action="work_skill.generate",
    )


def _skill_failure(exc: Exception) -> tuple[str, str]:
    """``(message, code)`` of a failed generation: a refusal says why, of
    anything else a reader gets the class name."""
    if ai_runtime.is_refusal(exc):
        return str(exc.detail), exc.code
    return type(exc).__name__, "service_error"


async def _fail_skill(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skill_id: uuid.UUID,
    claimed_at: datetime,
    message: str,
    code: str = "service_error",
    *,
    tokens_used: int | None = None,
) -> dict[str, Any]:
    """A failure writes the status and the error but never clears
    ``content``: the last working file stays in place, and nothing is
    charged - the tenant pays for a delivered skill only.

    Guarded on the claim stamp like the success path: a call that finally
    raises after its row was read as stale and re-claimed must not mark
    the newer run failed, nor overwrite the file that run is about to
    deliver.

    ``code`` is what the reader's locale renders (HRP-854); ``message``
    stays the en fallback shown for rows without a known code.

    The credit hold goes either way: nothing will be charged against it.
    ``tokens_used`` (HRP-950): what a failed call spent, when one was made."""
    spent = {"tokens_used": tokens_used} if tokens_used is not None else {}
    flipped = await db.execute(
        update(WorkStepSkill)
        .where(
            WorkStepSkill.id == skill_id,
            WorkStepSkill.status == "generating",
            WorkStepSkill.updated_at == claimed_at,
        )
        .values(status="failed", error_code=code, error_message=message[:2000], **spent)
        .returning(WorkStepSkill.id)
    )
    if flipped.scalar_one_or_none() is None:
        await db.rollback()
        left = await db.scalar(
            select(WorkStepSkill.id).where(WorkStepSkill.id == skill_id)
        )
        # Gone: the breakdown was replaced under a call that failed.
        status = "missing" if left is None else "superseded"
        return {"status": status, "skill_id": str(skill_id)}
    await _release_skill_hold(db, tenant_id, skill_id)
    await db.commit()
    return {"status": "failed", "skill_id": str(skill_id), "error": message[:200]}


async def _execute_skill_body(
    session_factory: async_sessionmaker[AsyncSession],
    skill_id: uuid.UUID,
    claimed_at: datetime,
    cost: float | None,
) -> dict[str, Any]:
    from app.modules.ai import llm_client
    from app.modules.ai_settings import service as ai_settings_service
    from app.modules.ai_workforce import service as agents_service
    from app.modules.bot_skills import service as bot_skills_service
    from app.modules.primitives.models import Primitive
    from app.modules.work import coverage, skills
    from app.modules.work.models import WorkContainer, WorkStep, WorkStepPrimitive

    async with session_factory() as db:
        row = await db.get(WorkStepSkill, skill_id)
        if row is None:
            logger.warning("work skill row %s not found", skill_id)
            return {"status": "missing"}
        if row.status != "generating":
            return {"status": row.status, "skill_id": str(skill_id)}
        step = await db.get(WorkStep, row.step_id)
        container = await db.get(WorkContainer, step.container_id) if step else None
        if step is None or container is None:  # the breakdown was replaced
            return {"status": "missing", "skill_id": str(skill_id)}
        primitives = (
            (
                await db.execute(
                    select(Primitive)
                    .join(
                        WorkStepPrimitive,
                        WorkStepPrimitive.primitive_id == Primitive.id,
                    )
                    .where(WorkStepPrimitive.step_id == step.id)
                    .order_by(Primitive.sort_index, Primitive.code)
                )
            )
            .scalars()
            .all()
        )
        # Re-read, not trusted from the claim: the step's capabilities or
        # its responsibility may have been edited while the task queued,
        # and the tenant must not pay for a skill the service would now
        # refuse to start.
        mode = coverage.effective_mode(step, primitives)
        if mode is None or mode.startswith("blocked_"):
            return await _fail_skill(
                db,
                row.tenant_id,
                skill_id,
                claimed_at,
                "The step is no longer one an agent may perform",
                code="work_skill_not_applicable",
            )
        packs = await agents_service.list_packs(db, row.tenant_id)
        pack = next((p for p in packs if p["id"] == row.pack_id), None)
        if pack is None:  # deactivated between the claim and the run
            return await _fail_skill(
                db,
                row.tenant_id,
                skill_id,
                claimed_at,
                "The agent pack is no longer available",
                code="work_skill_pack_unavailable",
            )

        tenant_settings = await ai_settings_service.get_or_default(db, row.tenant_id)
        model = await ai_settings_service.get_effective_model_async(db, tenant_settings)
        indicators = await skills.load_indicators(
            db, row.tenant_id, step.id, [p.code for p in primitives]
        )
        # The pack's skeleton and rules in the first block, the tenant's
        # directive and context after it: the first block is what the
        # provider caches (HRP-951) - below its minimum today, in place for
        # when the skeleton grows.
        system = [
            skills.build_system_prompt(pack["code"], step),
            *ai_settings_service.build_system_prompt_extras(tenant_settings),
        ]
        prompt = skills.build_user_prompt(
            container=container, step=step, primitives=primitives, indicators=indicators
        )
        credentials = await ai_runtime.resolve_credentials(db, row.tenant_id, model)
        pack_code, tenant_id, user_id = pack["code"], row.tenant_id, row.generated_by_id
        ai_usage_hooks.bind(
            tenant_id=tenant_id,
            user_id=user_id,
            action="work_skill.generate",
            entity_type="work_container",
            entity_id=container.id,
            work_unit_id=ai_usage_hooks.work_unit_id_or(skill_id),
        )
        title, step_id, container_id = step.title, step.id, container.id
        # HRP-1363: the text this generation replaces; the library takes it
        # into the history when it never got it.
        previous_body = row.content
        # Last statement before the LLM call: the commit releases the
        # connection, so the idle-in-transaction timeout cannot kill it
        # under a long call. Nothing may touch ``db`` until the call ends.
        await db.commit()

        try:
            with llm_client.collect_usage() as calls:
                parsed = await llm_client.generate_json(
                    prompt,
                    system=system,
                    schema=GeneratedSkillSchema,
                    tenant_settings=tenant_settings,
                    credentials=credentials,
                    model=model,
                )
        except Exception as exc:  # noqa: BLE001 - any failure lands on the row
            logger.exception("skill generation failed for skill row %s", skill_id)
            return await _fail_skill(
                db,
                tenant_id,
                skill_id,
                claimed_at,
                *_skill_failure(exc),
                tokens_used=llm_client.tokens_used(calls),
            )
        assert isinstance(parsed, GeneratedSkillSchema)

        skill_name, content = skills.render(
            pack_code,
            parsed.name or title,
            parsed.description,
            parsed.body,
            fallback_name=title,
        )
        # HRP-1363: the process, then the step, before the skill row below -
        # the order a new breakdown takes them in. The library's foreign keys
        # lock both anyway, and after the row that would be a deadlock.
        for held in (
            select(WorkContainer.id).where(WorkContainer.id == container_id),
            select(WorkStep.id).where(WorkStep.id == step_id),
        ):
            if await db.scalar(held.with_for_update(read=True, key_share=True)) is None:
                await db.rollback()  # the breakdown was replaced meanwhile
                return {"status": "missing", "skill_id": str(skill_id)}
        # Guarded on the claim stamp, not merely on the status: a run
        # restarted after this one was read as stale holds the same row,
        # and the older answer must be dropped unbilled rather than
        # overwrite the newer file and charge a second time.
        flipped = await db.execute(
            update(WorkStepSkill)
            .where(
                WorkStepSkill.id == skill_id,
                WorkStepSkill.status == "generating",
                WorkStepSkill.updated_at == claimed_at,
            )
            .values(
                status="ready",
                skill_name=skill_name,
                content=content,
                error_code=None,
                error_message=None,
                # HRP-950: the model that answered (a processor substitute,
                # HRP-1005, is not the one asked for) and what it reported.
                llm_model=llm_client.answered_by(calls) or model,
                tokens_used=llm_client.tokens_used(calls),
                generated_at=datetime.now(UTC),
            )
            .returning(WorkStepSkill.id)
        )
        if flipped.scalar_one_or_none() is None:
            await db.rollback()
            return {"status": "superseded", "skill_id": str(skill_id)}
        # In the transaction that charges: a version nobody could write is a
        # generation nobody pays for.
        await bot_skills_service.record_generated(
            db,
            tenant_id=tenant_id,
            step_id=step_id,
            name=skill_name,
            body=content,
            user_id=user_id,
            previous_body=previous_body,
        )
        await billing_hooks.consume_action(
            db, tenant_id, user_id, "work_skill.generate", amount_override=cost
        )
        await _release_skill_hold(db, tenant_id, skill_id)
        await db.commit()
        return {"status": "ready", "skill_id": str(skill_id)}


async def execute_skill(
    session_factory: async_sessionmaker[AsyncSession],
    skill_id: uuid.UUID,
    claimed_at: datetime,
    cost: float | None = None,
    *,
    tenant_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Drive one skill row generating -> ready/failed. Separate from the
    Celery task so tests call it with their own session factory.

    ``tenant_id`` is whose credits are held: a row that went with its step -
    a new breakdown, a step or a process deleted - can no longer say."""
    try:
        done = await _execute_skill_body(session_factory, skill_id, claimed_at, cost)
        if done["status"] == "missing" and tenant_id is not None:
            # No row, so no other run the hold could belong to.
            async with session_factory() as db:
                await _release_skill_hold(db, tenant_id, skill_id)
                await db.commit()
        return done
    except Exception as exc:  # noqa: BLE001 - the row must not stay generating
        logger.exception("work skill %s crashed", skill_id)
        try:
            async with session_factory() as db:
                row = await db.get(WorkStepSkill, skill_id)
                if row is not None:
                    await _fail_skill(
                        db,
                        row.tenant_id,
                        skill_id,
                        claimed_at,
                        *_skill_failure(exc),
                    )
                elif tenant_id is not None:  # gone under the call, as above
                    await _release_skill_hold(db, tenant_id, skill_id)
                    await db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("work skill %s: could not mark failed", skill_id)
        return {"status": "failed", "skill_id": str(skill_id)}


@celery.task(bind=True, max_retries=0, name="work.generate_step_skill")
def generate_step_skill(
    self, skill_id_str: str, claimed_at_iso: str, cost: float | None = None
) -> dict[str, Any]:
    skill_id = uuid.UUID(skill_id_str)
    claimed_at = datetime.fromisoformat(claimed_at_iso)
    # ``enqueue_task`` stamps it on the message.
    tenant = (self.request.headers or {}).get("tenant_id")
    tenant_id = uuid.UUID(tenant) if tenant else None
    return _run_with_async_session(
        lambda sf: execute_skill(sf, skill_id, claimed_at, cost, tenant_id=tenant_id)
    )


@celery.task(
    bind=True, max_retries=1, default_retry_delay=10, name="work.judge_step_fits"
)
def judge_step_fits_task(
    self, tenant_id: str, container_id: str, pairs: dict[str, list[str]]
) -> dict[str, int]:
    """HRP-1278: the model's verdict on which competences fit each step's
    subject, started by a manager's coverage read. Batches already stored
    carry their fingerprint, so a retry asks only about the rest."""
    from app.modules.work import fit_service

    async def _run(session_factory: async_sessionmaker[AsyncSession]) -> dict:
        ai_usage_hooks.bind(
            tenant_id=uuid.UUID(tenant_id),
            action="work.judge_step_fits",
            work_unit_id=ai_usage_hooks.celery_task_uuid(self.request.id),
        )
        async with session_factory() as db:
            counts = await fit_service.judge(
                db, uuid.UUID(tenant_id), uuid.UUID(container_id), pairs
            )
        # The run is over: free the slot now, so the screen's "pending" ends
        # here and not with the ten-minute window.
        try:
            await fit_service.release(container_id)
        except Exception:  # noqa: BLE001 - the key expires on its own
            logger.warning("fit run: coverage lock not released", exc_info=True)
        return counts

    try:
        return _run_with_async_session(_run)
    except json.JSONDecodeError as exc:
        # The answer stopped mid-JSON: worth the single retry.
        logger.exception("fit run: model output was not valid JSON")
        raise self.retry(exc=exc)
    except ValidationError:
        # Deterministic for a given prompt: a retry would pay for the same
        # answer. The schema is lenient, so the JSON shape itself is off.
        logger.exception("fit run: model output failed validation")
        raise
    except Exception as exc:  # noqa: BLE001 — provider/network errors retry once
        logger.exception("fit run failed, retrying once")
        raise self.retry(exc=exc)
