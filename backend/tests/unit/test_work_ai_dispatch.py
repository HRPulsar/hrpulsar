"""Which model and credentials two work actions call with (HRP-1401).

A step's reclassification and the fit run resolve them the same way: the
tenant's settings, the model those resolve to through the catalog, the
credentials for that model - and the call is made with all three. A model
the catalog refuses ends the action before credentials or a call.
"""

from __future__ import annotations

import json

import pytest
from app.core.errors import AppError
from app.modules.ai import llm_client, providers
from app.modules.ai_settings import service as ai_settings_service
from app.modules.work import fit_service, service
from app.modules.work.schemas import ReclassifyRequest

from tests.unit._work_factories import (
    _competence,
    _container,
    _step,
    no_mapping_enqueue,
    seeded,
)

__all__ = ["no_mapping_enqueue", "seeded"]

pytestmark = pytest.mark.asyncio

MODEL = "model-after-the-catalog"
TARGET = providers.GenerationTarget(provider="openai", api_key="the-tenant-s-key")
_CLASSIFIED = {
    "primitives": ["P1"],
    "responsibility": "none",
    "output_type": "draft",
    "evidence": [{"code": "P1", "quote": "logs the request", "confidence": 0.9}],
}


def _stand_in(monkeypatch, *, refuse: bool) -> list[tuple]:
    """The steps of one action in the order they ran. The settings are read
    for real; the model, the credentials and the call are stood in for."""
    seen: list[tuple] = []
    read_model = ai_settings_service.get_effective_model_async

    async def checked_model(db, tenant_settings, *, dispatch=True):
        if not dispatch:
            # A read projection on the way (a price), not the action's call.
            return await read_model(db, tenant_settings, dispatch=False)
        seen.append(("model", tenant_settings.tenant_id))
        if refuse:
            raise AppError("ai_model_unavailable", 409, model="gpt-gone")
        return MODEL

    async def credentials_for(_db, tenant_id, model):
        seen.append(("credentials", tenant_id, model))
        return TARGET

    async def answer(prompt, *, schema, **kwargs):
        seen.append(
            (
                "call",
                kwargs["model"],
                kwargs["credentials"],
                kwargs["tenant_settings"].tenant_id,
            )
        )
        asked = json.loads(prompt) if schema is fit_service._FitsSchema else {}
        steps = [{"step_id": s["step_id"], "fits": []} for s in asked.get("steps", [])]
        return schema.model_validate({"steps": steps or [_CLASSIFIED]})

    monkeypatch.setattr(ai_settings_service, "get_effective_model_async", checked_model)
    monkeypatch.setattr(providers, "resolve_generation_target", credentials_for)
    monkeypatch.setattr(llm_client, "generate_json", answer)
    return seen


@pytest.fixture
def dispatch(monkeypatch) -> list[tuple]:
    return _stand_in(monkeypatch, refuse=False)


@pytest.fixture
def refused(monkeypatch) -> list[tuple]:
    return _stand_in(monkeypatch, refuse=True)


async def _a_step(db, tenant, user):
    container = await _container(db, tenant, user)
    step = await _step(db, tenant, container, ["P2"], title="Qualify the lead")
    return container, step


async def test_reclassify_calls_the_checked_model_with_its_credentials(
    db, tenant, user, seeded, dispatch
):
    _container_, step = await _a_step(db, tenant, user)
    await service.reclassify_step(
        db, tenant.id, step["id"], ReclassifyRequest(comment="It only logs it")
    )
    assert dispatch == [
        ("model", tenant.id),
        ("credentials", tenant.id, MODEL),
        ("call", MODEL, TARGET, tenant.id),
    ]


async def test_reclassify_of_a_refused_model_asks_for_nothing_more(
    db, tenant, user, seeded, refused
):
    _container_, step = await _a_step(db, tenant, user)
    with pytest.raises(AppError) as exc:
        await service.reclassify_step(
            db, tenant.id, step["id"], ReclassifyRequest(comment="It only logs it")
        )
    assert exc.value.code == "ai_model_unavailable"
    assert refused == [("model", tenant.id)]


async def test_the_fit_run_calls_the_checked_model_with_its_credentials(
    db, tenant, user, seeded, dispatch
):
    container, step = await _a_step(db, tenant, user)
    competence = await _competence(db, tenant.id, ["P2"])
    counts = await fit_service.judge(
        db, tenant.id, container.id, {str(step["id"]): [str(competence.id)]}
    )
    assert counts["batches"] == 1
    assert dispatch == [
        ("model", tenant.id),
        ("credentials", tenant.id, MODEL),
        ("call", MODEL, TARGET, tenant.id),
    ]


async def test_the_fit_run_of_a_refused_model_asks_for_nothing_more(
    db, tenant, user, seeded, refused
):
    container, step = await _a_step(db, tenant, user)
    competence = await _competence(db, tenant.id, ["P2"])
    with pytest.raises(AppError) as exc:
        await fit_service.judge(
            db, tenant.id, container.id, {str(step["id"]): [str(competence.id)]}
        )
    assert exc.value.code == "ai_model_unavailable"
    assert refused == [("model", tenant.id)]
