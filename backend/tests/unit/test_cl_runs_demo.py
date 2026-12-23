"""HRP-1295 (design part 8, the demo): the sandbox shows plan against fact
- a bot of its own on a step, run reports from the last 30 days, one step
about on plan and one well below - without a key anybody holds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.modules.ai_workforce.models import AIAgent, AIAgentKey
from app.modules.demo.seed_data_work import DEMO_AGENTS, WORK_CONTAINERS
from app.modules.work import coverage as coverage_service
from app.modules.work.models import WorkContainer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit.test_demo_seed_work import (
    _assessments,
    _catalog,
    _no_mapping_enqueue,
    _seed,
    _seed_origin_levels,
)

__all__ = ["_assessments", "_catalog", "_no_mapping_enqueue", "_seed_origin_levels"]

REQUESTS = next(s for s in WORK_CONTAINERS if s["key"] == "customer_requests")


async def _requests(db: AsyncSession, tenant, user):
    await _seed(db, tenant, user)
    container = (
        await db.execute(
            select(WorkContainer).where(
                WorkContainer.tenant_id == tenant.id,
                WorkContainer.title == REQUESTS["title"],
            )
        )
    ).scalar_one()
    return await coverage_service.compute(db, tenant.id, container.id, user_id=user.id)


@pytest.mark.asyncio
async def test_two_bots_of_one_role_each_on_its_step(db: AsyncSession, tenant, user):
    """HRP-1291: the role has two bots, and the demo shows both at work.
    HRP-1325: each stands where the seed put it."""
    result = await _requests(db, tenant, user)
    on_steps: dict = {}
    for r in result["steps"]:
        if r["agent"] and r["agent"]["agent_id"]:
            assert r["agent"]["agent_manual"] is True
            on_steps.setdefault(r["agent"]["pack_id"], set()).add(
                r["agent"]["agent_name"]
            )
    assert sorted(len(names) for names in on_steps.values()) == [1, 2]


@pytest.mark.asyncio
async def test_every_seeded_bot_stands_where_a_patch_would_put_it(
    db: AsyncSession, tenant, user, auth_client
):
    """HRP-1325 (review): the seed stores what the step's PATCH stores - a
    bot of another role with its role named - so every seeded bot reads on
    its step, and the screen's next move is accepted: the same bot again,
    and the other bot of its role ("Change" on a chatbot step was a 422)."""
    await _seed(db, tenant, user)
    bots = {
        a.name: a
        for a in (
            await db.execute(select(AIAgent).where(AIAgent.tenant_id == tenant.id))
        ).scalars()
    }
    name_of = {a["key"]: a["name"] for a in DEMO_AGENTS}
    seen = 0
    for spec in WORK_CONTAINERS:
        if not any("bot" in step for step in spec["steps"]):
            continue
        container = (
            await db.execute(
                select(WorkContainer).where(
                    WorkContainer.tenant_id == tenant.id,
                    WorkContainer.title == spec["title"],
                )
            )
        ).scalar_one()
        result = await coverage_service.compute(
            db, tenant.id, container.id, user_id=user.id
        )
        for row, step in zip(result["steps"], spec["steps"], strict=True):
            if "bot" not in step:
                assert row["agent"] is None or row["agent"]["agent_id"] is None
                continue
            seen += 1
            bot = bots[name_of[step["bot"]]]
            assert row["agent"]["agent_id"] == bot.id, step["title"]
            # The role is named exactly where the codes give another one.
            assert row["agent"]["pack_manual"] is ("pack" in step), step["title"]
            peers = [b for b in bots.values() if b.pack_id == bot.pack_id]
            for put in (bot, *peers, bot):
                res = await auth_client.patch(
                    f"/api/work/steps/{row['step_id']}",
                    json={"manual_agent_id": str(put.id)},
                )
                assert res.status_code == 200, (step["title"], res.text)
                assert res.json()["manual_agent_id"] == str(put.id)
    assert seen == 11


@pytest.mark.asyncio
async def test_plan_against_fact_is_on_the_demo(db: AsyncSession, tenant, user):
    result = await _requests(db, tenant, user)
    reported = [r for r in result["steps"] if r["runs"]]
    assert len(reported) >= 2
    pace = sorted(r["runs"]["count_30d"] / r["runs"]["plan_30d"] for r in reported)
    assert pace[0] < 0.6, "one step well below the plan"
    assert any(0.85 <= p <= 1.15 for p in pace), "one step about on plan"
    for r in reported:
        assert r["agent"]["reporting"] is True
        assert r["runs"]["silent"] is False
        assert datetime.now(UTC) - r["runs"]["last_at"] < timedelta(days=1)
    fact = result["hours"]["fact_30d"]
    assert fact is not None and fact["steps_reporting"] == len(reported)
    assert 0 < fact["freed"] < fact["plan_freed"]
    # To finish asks no visitor for a bot (HRP-1201).
    assert coverage_service.summary_of(result)["open"]["bots"] == 0
    # HRP-1323: nor for the instruction of a step whose bot already reports.
    assert all(not r["needs_instruction"] and r["todo"] is None for r in reported)
    assert any(r["needs_instruction"] for r in result["steps"])


@pytest.mark.asyncio
async def test_the_keys_are_hashes_nobody_holds(db: AsyncSession, tenant, user):
    await _seed(db, tenant, user)
    keys = (
        (await db.execute(select(AIAgentKey).where(AIAgentKey.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert keys and all(k.revoked_at is None for k in keys)
    assert all(len(k.key_hash) == 64 and k.prefix.startswith("hrpr_") for k in keys)
    bots = (
        (await db.execute(select(AIAgent.id).where(AIAgent.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert {k.agent_id for k in keys} <= set(bots)
