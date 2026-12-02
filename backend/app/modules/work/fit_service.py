"""Does a competence fit what a step is about (HRP-1278).

Coverage matches a person to a step by capability codes, and a code names
a kind of work, not its subject: reviewing an API and qualifying a lead for
machine tools are both P2, so a developer with a passed API review was
offered for the lead. The match now counts a code only from a competence
that fits the step, and this module keeps the model's verdict on each
(step, competence) pair - the only writer of ``work_step_competence_fits``
apart from the demo, whose verdicts are authored (it calls no model): the
seed (``demo.seed._seed_work``) and the preset's breakdown as it lands
(``work.service._demo_preset_fits``).

A pair is asked about once per set of texts (``fingerprint_of``: the
process, the step, the competence). A pair with no verdict yet counts as
before; one whose texts changed keeps its verdict until the next run
replaces it. The run is started by a manager's coverage read, the way the
competence mapping is, one per process at a time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai import llm_client
from app.modules.ai import providers as ai_providers
from app.modules.ai_settings import service as ai_settings_service
from app.modules.competence.models import Competence
from app.modules.primitives.models import CompetencePrimitive, Primitive
from app.modules.work.models import WorkContainer, WorkStep, WorkStepCompetenceFit

logger = logging.getLogger(__name__)

_Todo = tuple[WorkStep, list[Competence]]

# One run per process per window: coverage sets the key when it schedules
# a run, the task deletes it when the run is over.
LOCK_TTL_SECONDS = 600
STEPS_PER_CALL = 15
# A call names each competence once, so its input is at most this many
# competence texts (~150 tokens each) plus its steps - inside a 32k context
# - and its answer at most this many ids (~30 tokens each), which the
# ceiling holds (llm_client clamps it to the model; the SDK default can cut
# mid-JSON).
PAIRS_PER_CALL = 100
MAX_OUTPUT_TOKENS = 16000
TEXT_MAX = 400
CONTEXT_MAX = 1500
# A hire need takes 5 competences of its steps' codes and SKILL.md 8, best
# overlap first; the run judges this many of a step's so the ones they end
# up with have a verdict even after the unfit are dropped.
# ponytail: past 20 a competence is unjudged and counts as before; raise it
# if a tenant's library maps more than that to one code and the tail shows.
POOL_PER_STEP = 20

SYSTEM_PROMPT = "\n".join(
    [
        "You decide which of a company's competences fit the subject of a step",
        "of a business process.",
        "Each step lists the ids of the competences to judge for it; their",
        "texts are under 'competences'. Every one of them already exercises the",
        "same kind of capability as the step (for example, both check something",
        "against a reference). The capability is settled; your question is the",
        "subject: does a person who has proven this competence know the matter",
        "the step works on - its domain, its objects, its counterpart?",
        "Rules:",
        "- A competence fits when its subject is the step's subject or is",
        "  directly needed to do the step. For 'Qualify the lead: is the client",
        "  interested in buying CNC machines', sales, lead qualification and",
        "  work with customers fit; API design and backend security do not.",
        "- A general skill of working with people - communication, negotiation,",
        "  presentation - fits a step whose work is that kind of interaction,",
        "  whatever the industry.",
        "- Judge by meaning, not by shared words. Texts may be in any language.",
        "- When in doubt, it does not fit: a wrong fit names the wrong person,",
        "  a missing one leaves the step for the company to assign.",
        "Return one item for every step with the ids of the competences that",
        "fit, an empty list when none does. Use only the ids listed for that",
        "step.",
    ]
)


def lock_key(container_id: uuid.UUID | str) -> str:
    return f"work:coverage:fit:{container_id}"


def fingerprint_of(
    container: WorkContainer, step: WorkStep, competence: Competence
) -> str:
    """sha256 over every text a verdict was given for - the process is in
    the prompt too, so rewriting its goal asks again."""
    text = "\n".join(
        t or ""
        for t in (
            container.title,
            container.goal,
            container.description,
            step.title,
            step.description,
            competence.title,
            competence.description,
        )
    )
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass
class Verdicts:
    # step -> competences the model said do not fit it
    unfit: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    # step -> competences with no verdict for their current texts
    unjudged: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=dict)


async def _competences(
    db: AsyncSession, tenant_id: uuid.UUID, ids: set[uuid.UUID]
) -> dict[uuid.UUID, Competence]:
    """This tenant's own and the shared library's - fail closed on the rest."""
    if not ids:
        return {}
    rows = await db.execute(
        select(Competence).where(
            Competence.id.in_(list(ids)),
            or_(Competence.tenant_id == tenant_id, Competence.tenant_id.is_(None)),
        )
    )
    return {c.id: c for c in rows.scalars().all()}


async def _stored(
    db: AsyncSession, tenant_id: uuid.UUID, step_ids: Sequence[uuid.UUID]
) -> dict[tuple[uuid.UUID, uuid.UUID], WorkStepCompetenceFit]:
    rows = await db.execute(
        select(WorkStepCompetenceFit).where(
            WorkStepCompetenceFit.tenant_id == tenant_id,
            WorkStepCompetenceFit.step_id.in_(list(step_ids)),
        )
    )
    return {(r.step_id, r.competence_id): r for r in rows.scalars().all()}


async def read_verdicts(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    container: WorkContainer,
    steps: Sequence[WorkStep],
    candidates: Mapping[uuid.UUID, set[uuid.UUID]],
) -> Verdicts:
    """What the model said about each (step, competence) of ``candidates``
    and which pairs it has yet to be asked about."""
    out = Verdicts()
    competences = await _competences(
        db, tenant_id, {cid for ids in candidates.values() for cid in ids}
    )
    if not competences:
        return out
    rows = await _stored(db, tenant_id, list(candidates))
    for step in steps:
        for cid in sorted(candidates.get(step.id, ()), key=str):
            competence = competences.get(cid)
            if competence is None:
                continue
            row = rows.get((step.id, cid))
            if row is not None and not row.fits:
                out.unfit.setdefault(step.id, set()).add(cid)
            if row is None or row.fingerprint != fingerprint_of(
                container, step, competence
            ):
                out.unjudged.setdefault(step.id, []).append(cid)
    return out


async def mapped(
    db: AsyncSession, tenant_id: uuid.UUID, codes: Sequence[str]
) -> dict[uuid.UUID, tuple[set[str], str]]:
    """``{competence: (its codes among ``codes``, title)}`` for every
    competence a hire need or a SKILL.md may name: active, the tenant's own
    or the shared library's, for people (not agent-only)."""
    out: dict[uuid.UUID, tuple[set[str], str]] = {}
    if not codes:
        return out
    rows = await db.execute(
        select(CompetencePrimitive.competence_id, Primitive.code, Competence.title)
        .join(Competence, Competence.id == CompetencePrimitive.competence_id)
        .join(Primitive, Primitive.id == CompetencePrimitive.primitive_id)
        .where(
            CompetencePrimitive.visible_to(tenant_id),
            Competence.is_active.is_(True),
            Competence.applicable_to != "agent",
            Primitive.code.in_(list(codes)),
        )
    )
    for competence_id, code, title in rows.all():
        out.setdefault(competence_id, (set(), title))[0].add(code)
    return out


def ranked(
    found: Mapping[uuid.UUID, tuple[set[str], str]],
    marks: Mapping[uuid.UUID, set[bool | None]],
) -> list[uuid.UUID]:
    """The competences of ``found`` in the order a consumer names them:
    judged to fit first, then the largest overlap, then the title as a
    person reads it (case aside, as the database's collation had it); one
    judged not to fit on every step it serves is left out."""
    return sorted(
        (cid for cid in found if marks.get(cid) != {False}),
        key=lambda cid: (
            True not in marks.get(cid, set()),
            -len(found[cid][0]),
            found[cid][1].casefold(),
            found[cid][1],
            str(cid),
        ),
    )


async def pool(
    db: AsyncSession, tenant_id: uuid.UUID, codes_by_step: Mapping[uuid.UUID, set[str]]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Per step, the competences a hire need or a SKILL.md for it would
    draw from - the first POOL_PER_STEP by overlap - so the run judges
    them too: they need not be anyone's assessed competence."""
    found = await mapped(
        db, tenant_id, sorted({c for codes in codes_by_step.values() for c in codes})
    )
    out: dict[uuid.UUID, set[uuid.UUID]] = {}
    for step_id, codes in codes_by_step.items():
        own = {cid: (cs & codes, t) for cid, (cs, t) in found.items() if cs & codes}
        if own:
            out[step_id] = set(ranked(own, {})[:POOL_PER_STEP])
    return out


async def marks(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    steps: Mapping[uuid.UUID, set[str]],
    found: Mapping[uuid.UUID, tuple[set[str], str]],
) -> dict[uuid.UUID, set[bool | None]]:
    """``{competence: its verdict on each of ``steps`` whose codes it
    grants}`` - None where there is none yet, which counts as before: a
    competence unfit for one step of a need and unjudged on another stays.
    A stale verdict counts until replaced, as in the match."""
    stored = await _stored(db, tenant_id, list(steps))
    out: dict[uuid.UUID, set[bool | None]] = {}
    for cid, (codes, _title) in found.items():
        for step_id, step_codes in steps.items():
            if codes & step_codes:
                row = stored.get((step_id, cid))
                out.setdefault(cid, set()).add(None if row is None else row.fits)
    return out


async def schedule(
    tenant_id: uuid.UUID,
    container_id: uuid.UUID,
    pairs: Mapping[uuid.UUID, Sequence[uuid.UUID]],
    user_id: uuid.UUID | None,
) -> bool:
    """Enqueue one run per process per window, as coverage does for the
    competence mapping. True when a run is now in flight (this call's or an
    earlier one's); False when it could not be arranged - coverage is still
    answered from the verdicts there are."""
    key = lock_key(container_id)
    try:
        from app.core.redis import redis_client

        async with redis_client() as client:
            if not await client.set(key, "1", nx=True, ex=LOCK_TTL_SECONDS):
                return True
            try:
                from app.core.task_enqueue import enqueue_task
                from app.modules.work.tasks import judge_step_fits_task

                enqueue_task(
                    judge_step_fits_task,
                    str(tenant_id),
                    str(container_id),
                    {str(s): [str(c) for c in cids] for s, cids in pairs.items()},
                    tenant_id=tenant_id,
                    user_id=user_id,
                    module="work",
                    action="judge_step_fits",
                )
            except Exception:
                # Free the slot: the next read should retry, not wait it out.
                await client.delete(key)
                raise
        return True
    except Exception:  # noqa: BLE001 - never fail coverage over the trigger
        logger.exception("coverage: could not schedule fit run for %s", container_id)
        return False


async def release(container_id: uuid.UUID | str) -> None:
    from app.core.redis import redis_client

    async with redis_client() as client:
        await client.delete(lock_key(container_id))


# --- The run ------------------------------------------------------------------


class _StepFits(BaseModel):
    """Lenient: one malformed item must not discard a paid batch."""

    step_id: str
    fits: list[str] | None = None


class _FitsSchema(BaseModel):
    steps: list[_StepFits]


def _cut(text: str | None, limit: int) -> str | None:
    return text if text is None or len(text) <= limit else text[:limit] + "…"


def _batches(todo: list[_Todo]) -> list[list[_Todo]]:
    """Steps in order, a call closed at STEPS_PER_CALL steps or once the
    next step would take it past PAIRS_PER_CALL pairs. A step with more
    pairs than that is cut into parts of its own: a part answered alone
    is still a verdict on each of its pairs."""
    out: list[list[_Todo]] = []
    size = PAIRS_PER_CALL
    for step, own in todo:
        for start in range(0, len(own), PAIRS_PER_CALL):
            part = own[start : start + PAIRS_PER_CALL]
            if (
                not out
                or len(out[-1]) >= STEPS_PER_CALL
                or size + len(part) > PAIRS_PER_CALL
            ):
                out.append([])
                size = 0
            out[-1].append((step, part))
            size += len(part)
    return out


def _prompt(process: dict, batch: list[_Todo]) -> str:
    """Each competence once, each step with the ids it is asked about."""
    named: dict[uuid.UUID, Competence] = {}
    for _step, own in batch:
        named.update((c.id, c) for c in own)
    return json.dumps(
        {
            "process": process,
            "competences": [
                {
                    "competence_id": str(c.id),
                    "title": c.title,
                    "description": _cut(c.description, TEXT_MAX),
                }
                for c in named.values()
            ],
            "steps": [
                {
                    "step_id": str(step.id),
                    "title": step.title,
                    "description": _cut(step.description, TEXT_MAX),
                    "competence_ids": [str(c.id) for c in own],
                }
                for step, own in batch
            ],
        },
        ensure_ascii=False,
    )


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def judge(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    container_id: uuid.UUID,
    pairs: Mapping[str, Sequence[str]],
) -> dict[str, int]:
    """Ask the model about ``pairs`` (step id -> competence ids) and store
    a verdict on each. Ids out of the task's arguments buy nothing: steps
    are this tenant's and this process's, competences this tenant's own or
    the shared library's; a pair already judged for its current texts - a
    retry, an overlapping run - is not paid for again."""
    counts = {"pairs": 0, "fit": 0, "unfit": 0, "unanswered": 0, "batches": 0}
    container = (
        await db.execute(
            select(WorkContainer).where(
                WorkContainer.id == container_id, WorkContainer.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    step_ids = [s for s in (_uuid(k) for k in pairs) if s is not None]
    if container is None or not step_ids:
        return counts
    steps = (
        (
            await db.execute(
                select(WorkStep)
                .where(
                    WorkStep.id.in_(step_ids),
                    WorkStep.container_id == container.id,
                    WorkStep.tenant_id == tenant_id,
                )
                .order_by(WorkStep.position, WorkStep.id)
            )
        )
        .scalars()
        .all()
    )
    competences = {
        cid: c
        for cid, c in (
            await _competences(
                db,
                tenant_id,
                {c for ids in pairs.values() for c in (_uuid(i) for i in ids) if c},
            )
        ).items()
        if c.is_active
    }
    stored = await _stored(db, tenant_id, [s.id for s in steps])
    todo: list[_Todo] = []
    for step in steps:
        own = []
        for cid in (_uuid(i) for i in pairs[str(step.id)]):
            competence = competences.get(cid) if cid else None
            row = stored.get((step.id, cid)) if cid else None
            if competence is not None and (
                row is None
                or row.fingerprint != fingerprint_of(container, step, competence)
            ):
                own.append(competence)
        if own:
            todo.append((step, own))
    if not todo:
        return counts

    tenant_settings = await ai_settings_service.get_or_default(db, tenant_id)
    model = await ai_settings_service.get_effective_model_async(db, tenant_settings)
    credentials = await ai_providers.resolve_generation_target(db, tenant_id, model)
    process = {
        "title": container.title,
        "goal": _cut(container.goal, CONTEXT_MAX),
        "description": _cut(container.description, CONTEXT_MAX),
    }

    for batch in _batches(todo):
        prompt = _prompt(process, batch)
        # Last statement before the call: the commit releases the connection,
        # so the idle-in-transaction timeout cannot kill it under a long
        # generation. Nothing may touch ``db`` until the call ends.
        await db.commit()
        parsed = await llm_client.generate_json(
            prompt,
            system=SYSTEM_PROMPT,
            model=model,
            tenant_settings=tenant_settings,
            schema=_FitsSchema,
            max_tokens=MAX_OUTPUT_TOKENS,
            db=db,
            tenant_id=tenant_id,
            credentials=credentials,
        )
        if not isinstance(parsed, _FitsSchema):
            raise TypeError(f"generate_json returned {type(parsed).__name__}")
        counts["batches"] += 1
        answered: dict[uuid.UUID, set[uuid.UUID]] = {}
        for item in parsed.steps:
            step_id = _uuid(item.step_id)
            if step_id is None or step_id in answered:
                continue
            answered[step_id] = {c for c in (_uuid(i) for i in item.fits or []) if c}
        if not answered.keys() & {step.id for step, _own in batch}:
            # Not one step of the call named: a malfunction, not a verdict.
            # Storing it would drop every person off these steps until a
            # text changes; the task retries once and stores nothing.
            raise ValueError("fit run: the answer names no step of the call")
        values = []
        for step, own in batch:
            if step.id not in answered:
                # The answer parsed whole (a cut one raises before here), so
                # a step left out is "none fits" - what models most often
                # mean by it, and the side the prompt asks for in doubt.
                # Waiting for an explicit item would ask, and pay, again on
                # every read.
                counts["unanswered"] += 1
                logger.info("fit run: no item for step %s, none fits", step.id)
            fits = answered.get(step.id, set())
            for competence in own:
                ok = competence.id in fits
                counts["pairs"] += 1
                counts["fit" if ok else "unfit"] += 1
                values.append(
                    {
                        "tenant_id": tenant_id,
                        "step_id": step.id,
                        "competence_id": competence.id,
                        "fits": ok,
                        "fingerprint": fingerprint_of(container, step, competence),
                    }
                )
        stmt = pg_insert(WorkStepCompetenceFit).values(values)
        await db.execute(
            stmt.on_conflict_do_update(
                constraint="uq_work_step_comp_fit",
                set_={
                    "fits": stmt.excluded.fits,
                    "fingerprint": stmt.excluded.fingerprint,
                    "updated_at": func.now(),
                },
            )
        )
        await db.commit()
    return counts
