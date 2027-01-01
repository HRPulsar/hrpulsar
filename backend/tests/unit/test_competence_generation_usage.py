"""HRP-1424: a generation session keeps the tokens its calls spent, the model
that answered and the version of the prompts it was made with."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from app.core import billing_hooks
from app.core.errors import AppError
from app.modules.ai import llm_client
from app.modules.ai import runtime as ai_runtime
from app.modules.ai_competence_generation import service, tasks
from app.modules.ai_competence_generation.models import CompetenceGenerationSession
from app.modules.ai_competence_generation.prompts import PROMPT_VERSION
from app.modules.ai_competence_generation.router import _to_read
from app.modules.ai_competence_generation.schemas import (
    SessionCreate,
    SessionRead,
    SessionRefine,
)
from app.modules.dictionary.models import DictionaryItem
from sqlalchemy import update

_TREE = {
    "groups": [
        {
            "title": "Engineering",
            "description": "Core skills.",
            "children": [],
            "competences": [
                {
                    "title": "API design",
                    "description": "Designing REST APIs.",
                    "type": "hard_skill",
                    "indicators": [
                        {"title": "Knows HTTP semantics", "skill_level": "basic"}
                    ],
                }
            ],
        }
    ]
}
_MALFORMED = {"groups": "not a list"}
_CANCELLED = {"status": "cancelled"}
_REAPED = {"status": "error", "error_code": "reaped_stuck"}


@pytest_asyncio.fixture
async def sess(db, tenant, user, monkeypatch) -> CompetenceGenerationSession:
    db.add(
        DictionaryItem(
            type="specialization",
            title="Backend Engineer",
            tenant_id=tenant.id,
            sort_index=0,
            is_active=True,
        )
    )
    await db.commit()
    # The backoff between attempts is not what these tests are about.
    monkeypatch.setattr(ai_runtime, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    return await service.create_session(
        db, tenant.id, user.id, SessionCreate(scope="whole_base")
    )


@contextmanager
def _provider(*answers, during=None):
    """Stands in for the provider call itself, under ``generate``, so llm_client
    records the reported usage as it does live. ``answers`` are (tree or
    exception, input, output) in call order, the last one repeated;
    ``during`` runs while the first call is on its way."""
    dispatched: list[str] = []

    async def _call(_prompt, _system, model, *_a, **_k):
        answer, tokens_in, tokens_out = answers[min(len(dispatched), len(answers) - 1)]
        dispatched.append(model)
        if during is not None and len(dispatched) == 1:
            await during()
        usage = llm_client._Usage(tokens_in, tokens_out)
        if isinstance(answer, Exception):
            raise llm_client._with_usage(answer, usage)
        if isinstance(answer, BaseException):
            raise answer
        return json.dumps(answer), usage

    with (
        patch.object(llm_client, "_generate_anthropic", side_effect=_call),
        patch.object(llm_client, "_generate_openai", side_effect=_call),
    ):
        yield dispatched


def _flip(session_factory, sess, values):
    """Another process ends the session: the user's cancel or the reaper."""

    async def _run(*_a, **_k):
        async with session_factory() as other:
            await other.execute(
                update(CompetenceGenerationSession)
                .where(CompetenceGenerationSession.id == sess.id)
                .values(**values)
            )
            await other.commit()

    return _run


async def _boom(*_a, **_k):
    raise KeyError("unexpected")


async def test_a_ready_session_counts_every_attempt(db, sess, session_factory):
    with _provider((_MALFORMED, 1000, 200), (_TREE, 1100, 300)) as dispatched:
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert len(dispatched) == 2
    assert (sess.status, sess.tokens_used) == ("ready", 2600)
    assert sess.llm_model == dispatched[-1]
    assert sess.prompt_version == PROMPT_VERSION


@pytest.mark.parametrize(
    ("answers", "code", "spent"),
    [
        ([(_MALFORMED, 100, 20)], "parse_error", 5 * 120),
        # An outage reports no tokens; the malformed answer before it did.
        (
            [(_MALFORMED, 100, 20), (RuntimeError("overloaded"), None, None)],
            "service_error",
            120,
        ),
        (
            [(llm_client.LLMOutputTruncatedError("anthropic", 8000), 100, 8000)],
            "output_truncated",
            8100,
        ),
    ],
)
async def test_a_failed_session_keeps_what_its_attempts_spent(
    db, sess, session_factory, answers, code, spent
):
    with _provider(*answers):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert (sess.status, sess.error_code, sess.tokens_used) == ("error", code, spent)
    assert sess.prompt_version == PROMPT_VERSION


@pytest.mark.parametrize("answer", [_TREE, _MALFORMED], ids=["answered", "failed"])
@pytest.mark.parametrize("ended", [_CANCELLED, _REAPED], ids=["cancelled", "reaped"])
async def test_a_session_ended_under_its_call_keeps_the_tokens_and_its_outcome(
    db, sess, session_factory, answer, ended
):
    calls = 1 if answer is _TREE else 5
    with _provider((answer, 1000, 200), during=_flip(session_factory, sess, ended)):
        result = await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert result["status"] == sess.status == ended["status"]
    assert sess.error_code == ended.get("error_code")
    assert sess.tokens_used == calls * 1200
    assert sess.payload is None
    assert sess.prompt_version == PROMPT_VERSION


async def test_a_session_cancelled_while_it_is_shown_keeps_the_tokens(
    db, sess, session_factory, monkeypatch
):
    monkeypatch.setattr(
        tasks,
        "_stream_progress_after_parse",
        _flip(session_factory, sess, _CANCELLED),
    )
    with _provider((_TREE, 1000, 200)):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert (sess.status, sess.tokens_used) == ("cancelled", 1200)
    assert sess.prompt_version == PROMPT_VERSION


async def test_a_killed_worker_leaves_the_tokens_unknown(db, sess, session_factory):
    with (
        _provider((asyncio.CancelledError(), None, None)),
        pytest.raises(asyncio.CancelledError),
    ):
        await tasks.execute_session(session_factory, sess.id)
    stale = datetime.now(UTC) - timedelta(minutes=30)
    await _flip(session_factory, sess, {"updated_at": stale})()
    await tasks._reap_stuck_sessions_body(session_factory)
    await db.refresh(sess)
    assert (sess.error_code, sess.tokens_used) == ("reaped_stuck", None)
    assert sess.prompt_version == PROMPT_VERSION


async def test_a_crash_after_the_call_keeps_the_tokens(db, sess, session_factory):
    """The charge raises inside the ready commit: the rollback drops the
    payload, not what the call spent."""
    with (
        _provider((_TREE, 1000, 200)) as dispatched,
        patch.object(billing_hooks, "consume_action", side_effect=_boom),
    ):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert (sess.status, sess.error_code) == ("error", "service_error")
    assert (sess.tokens_used, sess.payload) == (1200, None)
    assert sess.llm_model == dispatched[-1]
    assert sess.prompt_version == PROMPT_VERSION


async def test_a_crash_of_a_session_already_cancelled_keeps_both(
    db, sess, session_factory, monkeypatch
):
    async def _cancel_then_crash(*_a, **_k):
        await _flip(session_factory, sess, _CANCELLED)()
        raise KeyError("unexpected")

    monkeypatch.setattr(tasks, "_stream_progress_after_parse", _cancel_then_crash)
    with _provider((_TREE, 1000, 200)):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert (sess.status, sess.error_code) == ("cancelled", None)
    assert sess.tokens_used == 1200


@pytest.mark.parametrize("reason", ["cancelled", "no_data", *ai_runtime.REFUSAL_CODES])
async def test_a_session_that_made_no_call_has_no_tokens(
    db, sess, session_factory, monkeypatch, reason
):
    if reason == "cancelled":
        build = tasks._build_scope_prompt

        async def _cancel_then_build(ctx):
            await _flip(session_factory, sess, _CANCELLED)()
            return await build(ctx)

        monkeypatch.setattr(tasks, "_build_scope_prompt", _cancel_then_build)
        expected = ("cancelled", None)
    elif reason == "no_data":
        failure = tasks._PromptFailure("insufficient_data", "Nothing to build on")
        monkeypatch.setattr(
            tasks, "_build_scope_prompt", AsyncMock(return_value=failure)
        )
        expected = ("error", "insufficient_data")
    else:
        refusal = AppError(reason, 409, model="m")
        monkeypatch.setattr(
            ai_runtime, "resolve_credentials", AsyncMock(side_effect=refusal)
        )
        expected = ("error", reason)
    with _provider((_TREE, 1000, 200)) as dispatched:
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert dispatched == []
    assert (sess.status, sess.error_code) == expected
    assert sess.tokens_used is None
    assert sess.prompt_version == PROMPT_VERSION


async def test_tokens_the_provider_did_not_report_are_unknown_not_zero(
    db, sess, session_factory
):
    with _provider((_TREE, None, None)):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert (sess.status, sess.tokens_used) == ("ready", None)
    assert sess.prompt_version == PROMPT_VERSION


@pytest.mark.parametrize("outcome", ["ready", "cancelled", "failed", "crashed"])
async def test_the_model_that_answered_is_written(
    db, sess, session_factory, monkeypatch, outcome
):
    """A processor substitute (HRP-1005) answered: the session records it, not
    the model it asked for, whichever way the run ended."""
    from app.modules.ai import providers

    async def _substitute(_db, _tenant_id, _model):
        return providers.GenerationTarget(
            provider="openai", model="gpt-4o-mini", forced_model=True
        )

    during = None
    if outcome == "cancelled":
        during = _flip(session_factory, sess, _CANCELLED)
    elif outcome == "crashed":
        monkeypatch.setattr(billing_hooks, "consume_action", _boom)
    answer = _MALFORMED if outcome == "failed" else _TREE
    with (
        patch.object(providers, "resolve_generation_target", _substitute),
        _provider((answer, 1000, 200), during=during) as dispatched,
    ):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert set(dispatched) == {"gpt-4o-mini"}
    assert sess.status == {"failed": "error", "crashed": "error"}.get(outcome, outcome)
    assert sess.llm_model == "gpt-4o-mini"
    assert sess.prompt_version == PROMPT_VERSION


async def test_readers_of_the_session_do_not_see_its_tokens(db, sess, session_factory):
    """The tokens are the platform's bookkeeping, as in work (HRP-950)."""
    with _provider((_TREE, 1000, 200)):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    assert sess.tokens_used == 1200
    assert "tokens_used" not in _to_read(sess)
    assert "tokens_used" not in SessionRead.model_fields


@pytest.mark.parametrize("again", ["regenerate", "refine"])
async def test_a_child_session_counts_its_own(
    db, tenant, user, sess, session_factory, again
):
    # The parent is one of the old rows: the child does not inherit its label.
    sess.prompt_version = "cr11.v1"
    await db.commit()
    with _provider((_TREE, 1000, 200)):
        await tasks.execute_session(session_factory, sess.id)
    await db.refresh(sess)
    if again == "regenerate":
        child = await service.regenerate_session(
            db, sess.id, user_id=user.id, tenant_id=tenant.id
        )
    else:
        child = await service.refine_session(
            db,
            sess.id,
            user_id=user.id,
            tenant_id=tenant.id,
            refine=SessionRefine(general="Shorter"),
        )
    assert (child.tokens_used, child.prompt_version) == (None, PROMPT_VERSION)
    with _provider((_TREE, 10, 5)):
        await tasks.execute_session(session_factory, child.id)
    await db.refresh(child)
    await db.refresh(sess)
    assert (child.tokens_used, child.prompt_version) == (15, PROMPT_VERSION)
    assert (sess.tokens_used, sess.prompt_version) == (1200, "cr11.v1")


async def test_old_rows_keep_the_default_label(db, tenant, user):
    row = CompetenceGenerationSession(
        tenant_id=tenant.id, user_id=user.id, scope="whole_base", status="cancelled"
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    assert (row.tokens_used, row.prompt_version) == (None, "cr11.v1")
    assert PROMPT_VERSION != "cr11.v1"
