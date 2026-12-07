"""HRP-1295 (design part 8, the demo): the sandbox shows plan against fact
- a bot of its own on a step, run reports from the last 30 days, one step
about on plan and one well below - without a key anybody holds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.modules.ai_workforce.models import AIAgent, AIAgentKey
from app.modules.demo.seed_data_work import DEMO_AGENTS, WORK_CONTAINERS
from app.modules.demo.seed_i18n import localize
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
async def test_a_bot_of_its_own_on_a_step(db: AsyncSession, tenant, user):
    result = await _requests(db, tenant, user)
    manual = [r for r in result["steps"] if r["agent"] and r["agent"]["agent_manual"]]
    assert len(manual) == 1
    [row] = manual
    role_bots = {
        b["name"] for b in result["bots"] if b["pack_id"] == row["agent"]["pack_id"]
    }
    assert len(role_bots) == 2 and row["agent"]["agent_name"] in role_bots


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


@pytest.mark.parametrize("locale", ["de", "ru"])
def test_the_bots_sort_the_same_in_every_locale(locale):
    """The role's bot is the first by name: a locale that reordered them
    would hand the demo's steps to another bot."""
    english = [a["name"] for a in DEMO_AGENTS]
    local = [localize(a, locale)["name"] for a in DEMO_AGENTS]
    assert sorted(range(len(english)), key=english.__getitem__) == sorted(
        range(len(local)), key=local.__getitem__
    )
