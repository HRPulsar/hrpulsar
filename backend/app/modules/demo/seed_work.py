"""The work section of the demo seed (HRP-746 / W6).

The competence -> primitive mapping, the agents the company runs and the
work containers Coverage reads. Moved out of ``seed.py`` as it stood
(HRP-1399): ``clone_seed_into_demo_tenant`` imports ``_seed_work`` from
here and calls it last, with the "now" it read itself.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai_workforce.models import AIAgent, AIAgentKey, AIAgentPack
from app.modules.ai_workforce.service import (
    RUN_KEY_PREFIX,
    RUN_KEY_SHOWN,
    run_key_hash,
)
from app.modules.demo.seed_data_work import (
    COMPETENCE_PRIMITIVES,
    DEMO_AGENTS,
    WORK_CONTAINERS,
)
from app.modules.demo.seed_i18n import localize
from app.modules.primitives.catalog_data import CATALOG_VERSION
from app.modules.primitives.mapping_service import apply_mapping
from app.modules.primitives.models import (
    CompetenceMappingState,
    Primitive,
)
from app.modules.work import coverage, fit_service
from app.modules.work.models import (
    WorkContainer,
    WorkStep,
    WorkStepCompetenceFit,
    WorkStepPrimitive,
    WorkStepRun,
)

if TYPE_CHECKING:
    # ``seed.py`` imports this module, so its class is here for typing only.
    from app.modules.demo.seed import CompanyContext

logger = logging.getLogger(__name__)


async def _seed_work(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    ctx: CompanyContext,
    *,
    owner_user_id: uuid.UUID,
    now: datetime,
) -> tuple[int, int]:
    """Competence → primitive mapping + the work containers Coverage reads.

    Returns ``(mapped_competence_count, container_count)``.

    Idempotent on both halves: the mapping is upserted per competence, the
    containers are matched by ``(tenant_id, title)``. The mapping goes in
    first — a container is useless to the human layer without it.
    """
    primitives = {
        p.code: p
        for p in (
            (await db.execute(select(Primitive).where(Primitive.retired_in.is_(None))))
            .scalars()
            .all()
        )
    }
    # An empty catalog means migration ``v2prim01`` has not run on this
    # database. Nothing to link to, so the work fixtures are skipped whole
    # rather than half-seeded.
    if not primitives:
        logger.warning("demo seed: primitive catalog is empty, skipping work fixtures")
        return (0, 0)

    mapped = 0
    for competence_key, codes in COMPETENCE_PRIMITIVES.items():
        competence = ctx.competences.get(competence_key)
        if competence is None:
            continue
        existing = (
            await db.execute(
                select(CompetenceMappingState).where(
                    CompetenceMappingState.competence_id == competence.id
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue
        # Through the service, so the seed cannot drift from the invariant
        # it keeps (``tenant_id`` on both tables mirrors the competence).
        # ``reviewed``, not ``ai_suggested``: the demo tenant must look
        # like a company that has confirmed its mapping, and coverage
        # leaves a confirmed mapping alone instead of scheduling an LLM
        # run the moment a visitor opens the page.
        await apply_mapping(
            db,
            competence,
            [code for code in codes if code in primitives],
            status="reviewed",
            reviewed_by_id=owner_user_id,
            commit=False,
        )
        mapped += 1
    await db.flush()

    # HRP-1194: the agents the company already runs - the row "I already use
    # this" writes, a name and a built-in agent type. Before the containers:
    # the summary stored below counts the work they do.
    packs = {
        p.code: p.id
        for p in (
            await db.execute(
                select(AIAgentPack).where(
                    AIAgentPack.tenant_id.is_(None), AIAgentPack.is_active.is_(True)
                )
            )
        ).scalars()
    }
    agent_ids: dict[str, uuid.UUID] = {}
    keyed = set(
        (
            await db.execute(
                select(AIAgentKey.agent_id).where(
                    AIAgentKey.tenant_id == tenant_id, AIAgentKey.revoked_at.is_(None)
                )
            )
        ).scalars()
    )
    for agent_spec in localize(DEMO_AGENTS):
        if agent_spec["pack"] not in packs:
            continue
        taken = (
            await db.execute(
                select(AIAgent.id).where(
                    AIAgent.tenant_id == tenant_id,
                    func.lower(AIAgent.name) == agent_spec["name"].lower(),
                )
            )
        ).scalar()
        if taken is None:
            agent = AIAgent(
                tenant_id=tenant_id,
                name=agent_spec["name"],
                pack_id=packs[agent_spec["pack"]],
                category=agent_spec["category"],
                data_classification=agent_spec["data_classification"],
            )
            db.add(agent)
            await db.flush()
            taken = agent.id
        agent_ids[agent_spec["key"]] = taken
        # HRP-1295: reporting, with a key nobody holds - the hash of bytes
        # thrown away here.
        if agent_spec.get("run_key") and taken not in keyed:
            raw = RUN_KEY_PREFIX + secrets.token_urlsafe(32)
            db.add(
                AIAgentKey(
                    tenant_id=tenant_id,
                    agent_id=taken,
                    key_hash=run_key_hash(raw),
                    prefix=raw[:RUN_KEY_SHOWN],
                    created_by=owner_user_id,
                )
            )
    await db.flush()

    container_count = 0
    for spec in localize(WORK_CONTAINERS):
        existing_id = (
            await db.execute(
                select(WorkContainer.id).where(
                    WorkContainer.tenant_id == tenant_id,
                    WorkContainer.title == spec["title"],
                )
            )
        ).scalar_one_or_none()
        if existing_id is not None:
            continue
        accepted = spec["status"] == "active"
        container = WorkContainer(
            tenant_id=tenant_id,
            type=spec["type"],
            title=spec["title"],
            description=spec["description"],
            goal=spec["goal"],
            status=spec["status"],
            owner_id=owner_user_id,
            created_by_id=owner_user_id,
            source=spec["source"],
            catalog_version=CATALOG_VERSION,
            gap_default_label=spec["gap_default_label"],
            # HRP-810: the demo shows Coverage to every persona.
            visibility="company",
        )
        db.add(container)
        await db.flush()
        # 1-based, like every other writer of WorkStep.position: the UI
        # prints the position verbatim.
        for position, step_spec in enumerate(spec["steps"], start=1):
            step = WorkStep(
                tenant_id=tenant_id,
                container_id=container.id,
                position=position,
                title=step_spec["title"],
                description=step_spec["description"],
                phase=step_spec["phase"],
                subject_area=step_spec["subject_area"],
                responsibility=step_spec["responsibility"],
                hours_per_run=Decimal(str(step_spec["hours_per_run"])),
                runs_per_year=step_spec["runs_per_year"],
                output_type=step_spec["output_type"],
                state="accepted" if accepted else "system_suggested",
                # HRP-1291 / HRP-1325: the bot the company put on the step,
                # with its role where that is not the one the step's
                # capabilities give - what the step's PATCH would store.
                manual_agent_id=agent_ids.get(step_spec.get("bot", "")),
                manual_pack_id=packs.get(step_spec.get("pack", "")),
            )
            db.add(step)
            await db.flush()
            # HRP-1295: what the bot reported over the 30 days before the
            # sandbox opened, spread a day apart.
            reported = step_spec.get("runs_30d")
            if reported and reported["agent"] in agent_ids:
                db.add_all(
                    WorkStepRun(
                        tenant_id=tenant_id,
                        container_id=container.id,
                        step_id=step.id,
                        agent_id=agent_ids[reported["agent"]],
                        status=status,
                        count=total // 30 + (day < total % 30),
                        finished_at=now - timedelta(days=day, hours=2),
                    )
                    for status, total in reported.items()
                    if status != "agent"
                    for day in range(30)
                    if total // 30 + (day < total % 30)
                )
            db.add_all(
                WorkStepPrimitive(
                    tenant_id=tenant_id,
                    step_id=step.id,
                    primitive_id=primitives[code].id,
                    source="system_suggested",
                    # The company confirmed the model's codes when it
                    # accepted the breakdown; a draft one is still the
                    # model's word alone.
                    confirmed_at=now if accepted else None,
                )
                for code in step_spec["primitives"]
                if code in primitives
            )
            # HRP-1278: the demo calls no model, so the "not about this
            # step" verdicts are authored; fresh, so nothing asks again.
            db.add_all(
                WorkStepCompetenceFit(
                    tenant_id=tenant_id,
                    step_id=step.id,
                    competence_id=ctx.competences[key].id,
                    fits=False,
                    fingerprint=fit_service.fingerprint_of(
                        container, step, ctx.competences[key]
                    ),
                )
                for key in step_spec.get("unfit", ())
                if key in ctx.competences
            )
        # HRP-862: the list column reads the summary stored on the
        # container, and nobody has opened a freshly seeded process yet -
        # without this the demo opens on a dash where the figures belong.
        # In the seed's own transaction, so it is one write, not a commit.
        # A process seeded without steps (HRP-1176) has no figures yet.
        await db.flush()
        if spec["steps"]:
            container.coverage_summary = coverage.summary_of(
                await coverage.compute(
                    db,
                    tenant_id,
                    container.id,
                    user_id=owner_user_id,
                    schedule_mapping=False,
                    # The summary follows the modes and the agents: the
                    # tenant's people are not queried once per container.
                    people=False,
                )
            )
        container_count += 1
    await db.flush()

    return (mapped, container_count)
