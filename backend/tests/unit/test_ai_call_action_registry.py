"""An AI call the product records without an action fails the test that made it.

HRP-1403 (HRP-964). The check itself is the autouse fixture
``unattributed_ai_calls`` in ``tests/conftest.py``: it wraps the two
functions that hand a model call to the journal and fails a test in which
product code made a call with no action in the call context. This file holds
what keeps that fixture honest:

- it notes such a call, for both recorders, and names who made it;
- it is not fooled by a test double between the product and the client;
- it stays silent when an action is bound, and when the caller is a test.

What it cannot see is listed in the fixture's docstring.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest
from app.core import ai_usage_hooks
from app.modules.ai import llm_client
from app.modules.recruitment.transcription_service import (
    TranscriptionResult,
    transcribe_with_chain,
)

PRODUCT = "backend/app/modules/zz_product_path.py"
REPO = Path(__file__).resolve().parents[3]


class _Provider:
    provider_name = "whisper"
    max_request_bytes = None

    async def transcribe(self, audio_path, *, language=None, diarization=True):
        return TranscriptionResult(full_text="ok", provider=self.provider_name)


CALLS = {
    "llm_client": partial(llm_client.generate, "hi", model="gpt-4o-mini"),
    "transcription": partial(transcribe_with_chain, [_Provider()], "https://signed/x"),
}


@pytest.fixture(autouse=True)
def _fake_openai(monkeypatch):
    async def answer(*_args, **_kwargs):
        return "ok", None

    monkeypatch.setattr(llm_client, "_resolve_provider", lambda _model: "openai")
    monkeypatch.setattr(llm_client, "_generate_openai", answer)


async def _from_the_product(call) -> None:
    """Await ``call`` from a function whose file is not a test."""
    scope: dict = {"call": call}
    source = "async def product_path():\n    return await call()\n"
    exec(compile(source, str(REPO / PRODUCT), "exec"), scope)
    assert await scope["product_path"]()


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
async def test_a_product_call_without_an_action_is_noted(call, unattributed_ai_calls):
    await _from_the_product(call)
    noted = list(unattributed_ai_calls)
    unattributed_ai_calls.clear()  # or this test fails at teardown, as it should
    assert noted == [f"{PRODUCT}:2 in product_path"]


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
async def test_a_double_in_between_does_not_hide_the_product(
    call, unattributed_ai_calls
):
    async def counting_double():
        return await call()

    await _from_the_product(counting_double)
    noted = list(unattributed_ai_calls)
    unattributed_ai_calls.clear()
    assert noted == [f"{PRODUCT}:2 in product_path"]


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
async def test_a_product_call_with_an_action_is_not_noted(call, unattributed_ai_calls):
    with ai_usage_hooks.call_context(action="test.registry"):
        await _from_the_product(call)
    assert unattributed_ai_calls == []


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
async def test_a_call_the_test_makes_itself_is_not_noted(call, unattributed_ai_calls):
    assert await call()
    assert unattributed_ai_calls == []
