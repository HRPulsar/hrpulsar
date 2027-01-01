"""``/api/work`` — containers and steps (HRP-754).

Rights (HRP-810): see ``access`` - the section's managers, the owner, the
access rules and the people on the steps read a container; the managers
and the owner edit it. Every route resolves its container through one of
the ``access`` dependencies, so a hidden container is a 404 everywhere.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import billing_hooks
from app.core.access_scope import get_visible_employee_ids
from app.core.errors import AppError
from app.core.sections import matrix_levels, require_section
from app.database import get_db
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.bot_skills import service as bot_skills_service
from app.modules.recruitment.scope import vacancy_scope
from app.modules.work import access, bundle, coverage, runs_service, service
from app.modules.work.models import WorkContainer, WorkStepSkill
from app.modules.work.schemas import (
    AccessOwnerRead,
    ApplyResult,
    ContainerAccessRead,
    ContainerAccessUpdate,
    ContainerCreate,
    ContainerList,
    ContainerRead,
    ContainerStatus,
    ContainerType,
    ContainerUpdate,
    CoverageRead,
    GapRead,
    HireNeedCreate,
    HireNeedOrigin,
    HireNeedRead,
    ProcessPersonRead,
    ReclassifyRequest,
    SessionApply,
    SessionCreate,
    SessionRead,
    SkillRead,
    StepCreate,
    StepOrder,
    StepPersonRead,
    StepPrimitivesUpdate,
    StepRead,
    StepUpdate,
)

router = APIRouter(prefix="/work", tags=["work"])

# What a skill generation's credit hold is filed against (HRP-547).
SKILL_RESERVE_ENTITY = "work_step_skill"


async def _reads(
    db: AsyncSession, actor: access.Actor, rows: Sequence[WorkContainer]
) -> list[ContainerRead]:
    """``my_access`` is the caller's, ``owner`` (HRP-810 REDO) the summary the
    list's Owner column shows - both on every path a container comes out of,
    so no response silently drops them; the owners are read in one query."""
    owners = await service.owner_summaries(
        db, actor.tenant_id, {r.owner_id for r in rows if r.owner_id is not None}
    )
    return [
        ContainerRead.model_validate(row).model_copy(
            update={
                "my_access": access.level(actor, row),
                "owner": (
                    AccessOwnerRead(**owners[row.owner_id])
                    if row.owner_id in owners
                    else None
                ),
            }
        )
        for row in rows
    ]


async def _read(
    db: AsyncSession, actor: access.Actor, row: WorkContainer
) -> ContainerRead:
    read = (await _reads(db, actor, [row]))[0]
    # HRP-1313: asked for one container, never per row of the list - the
    # confirmation that names the price is on the container's own page.
    preset = await service.demo_preset(
        db, actor.tenant_id, {"description": row.description, "goal": row.goal}
    )
    return read.model_copy(update={"preset_breakdown": preset is not None})


# --- Containers -------------------------------------------------------------


@router.get("/containers", response_model=ContainerList)
async def list_containers(
    type: ContainerType | None = None,
    status: ContainerStatus | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.current_actor),
):
    items, total = await service.list_containers(
        db,
        actor.tenant_id,
        visible_to=access.visible(actor),
        type=type,
        status=status,
        skip=skip,
        limit=limit,
    )
    return {"items": await _reads(db, actor, items), "total": total}


@router.post("/containers", response_model=ContainerRead, status_code=201)
async def create_container(
    data: ContainerCreate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.manage_actor),
):
    row = await service.create_container(
        db, actor.tenant_id, data, user_id=actor.user_id
    )
    return await _read(db, actor, row)


@router.get("/containers/{container_id}", response_model=ContainerRead)
async def get_container(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_container),
):
    row = await service.get_container(db, actor.tenant_id, container_id)
    return await _read(db, actor, row)


@router.patch("/containers/{container_id}", response_model=ContainerRead)
async def update_container(
    container_id: uuid.UUID,
    data: ContainerUpdate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    # The owner edits the process but does not hand it over (HRP-810).
    if "owner_id" in data.model_fields_set and not actor.manage:
        raise AppError("work_container_owner_change_forbidden", 403)
    row = await service.update_container(
        db, actor.tenant_id, container_id, data, user_id=actor.user_id
    )
    return await _read(db, actor, row)


@router.delete("/containers/{container_id}", status_code=204)
async def delete_container(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.manage_actor),
):
    await service.delete_container(db, actor.tenant_id, container_id)
    return Response(status_code=204)


@router.post("/containers/{container_id}/accept", response_model=ContainerRead)
async def accept_container(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    """The owner accepts the breakdown; the section's managers accept any."""
    row = await service.accept_container(
        db,
        actor.tenant_id,
        container_id,
        user_id=actor.user_id,
        can_manage=actor.manage,
    )
    return await _read(db, actor, row)


@router.get("/containers/{container_id}/access", response_model=ContainerAccessRead)
async def get_container_access(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    """The owner's and the managers' panel: who else reads, and the history."""
    return await service.get_container_access(db, actor.tenant_id, container_id)


@router.put("/containers/{container_id}/access", response_model=ContainerAccessRead)
async def set_container_access(
    container_id: uuid.UUID,
    data: ContainerAccessUpdate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    return await service.set_container_access(
        db,
        actor.tenant_id,
        container_id,
        data,
        user_id=actor.user_id,
    )


@router.get("/containers/{container_id}/people", response_model=list[ProcessPersonRead])
async def list_people(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    """Who the editor of this process can name: owner, rule, assignee."""
    return await service.list_people(db, actor.tenant_id)


# --- Steps ------------------------------------------------------------------


@router.get("/containers/{container_id}/steps", response_model=list[StepRead])
async def list_steps(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_container),
):
    return await service.list_steps(db, actor.tenant_id, container_id)


@router.post(
    "/containers/{container_id}/steps", response_model=StepRead, status_code=201
)
async def create_step(
    container_id: uuid.UUID,
    data: StepCreate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    return await service.create_step(db, actor.tenant_id, container_id, data)


@router.put("/containers/{container_id}/steps/order", response_model=list[StepRead])
async def reorder_steps(
    container_id: uuid.UUID,
    data: StepOrder,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_container),
):
    return await service.reorder_steps(db, actor.tenant_id, container_id, data.step_ids)


@router.patch("/steps/{step_id}", response_model=StepRead)
async def update_step(
    step_id: uuid.UUID,
    data: StepUpdate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    return await service.update_step(db, actor.tenant_id, step_id, data)


@router.get("/steps/{step_id}/people", response_model=list[StepPersonRead])
async def list_step_people(
    step_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
    current_user: User = Depends(get_current_user),
):
    """HRP-1197: who can do the step, ranked by how much of it they hold -
    the assign dialog's list, for the editors who name the executors."""
    visible = await get_visible_employee_ids(db, current_user)
    return await coverage.step_people(db, actor.tenant_id, step_id, visible=visible)


@router.delete("/steps/{step_id}", status_code=204)
async def delete_step(
    step_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    await service.delete_step(db, actor.tenant_id, step_id)
    return Response(status_code=204)


@router.put("/steps/{step_id}/primitives", response_model=StepRead)
async def set_step_primitives(
    step_id: uuid.UUID,
    data: StepPrimitivesUpdate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    return await service.set_step_primitives(db, actor.tenant_id, step_id, data.codes)


@router.delete("/steps/{step_id}/primitives/{code}", response_model=StepRead)
async def remove_step_primitive(
    step_id: uuid.UUID,
    code: str,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    """Drop one capability of the step (HRP-776); the others are untouched."""
    return await service.remove_step_primitive(db, actor.tenant_id, step_id, code)


@router.post("/steps/{step_id}/primitives/{code}/confirm", response_model=StepRead)
async def confirm_step_primitive(
    step_id: uuid.UUID,
    code: str,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    """The company vouches for a code the model was unsure of (HRP-776)."""
    return await service.confirm_step_primitive(db, actor.tenant_id, step_id, code)


@router.post("/steps/{step_id}/reclassify", response_model=StepRead)
async def reclassify_step(
    step_id: uuid.UUID,
    data: ReclassifyRequest,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    """Synchronous: one classification call with the comment in context;
    the updated step comes back in the response."""
    return await service.reclassify_step(db, actor.tenant_id, step_id, data)


# --- Coverage (HRP-758) -----------------------------------------------------


@router.get("/containers/{container_id}/coverage", response_model=CoverageRead)
async def get_coverage(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_container),
    current_user: User = Depends(get_current_user),
):
    """A manager's read refreshes the competence mapping; a plain reader's
    does not start a model run. A matched colleague and what an assignee
    lacks come from assessments, so they are named within the reader's HR
    scope: everyone for admin / hr, the managed subtree for a manager, the
    reader themselves for anyone else (HRP-810, HRP-623). Leave shows to
    every reader, ``view`` as ``manage`` (HRP-1020 REDO)."""
    result = await coverage.compute(
        db,
        actor.tenant_id,
        container_id,
        user_id=actor.user_id,
        schedule_mapping=actor.manage,
        # HRP-913: a candidate's load counts the processes this reader sees.
        readable=access.visible(actor),
    )
    # Before the summary write: a failed write rolls back, and that expires
    # ``current_user`` - reading its roles afterwards would lazy-load in an
    # async session.
    visible = await get_visible_employee_ids(db, current_user)
    # HRP-1363: the row links to the skill for whoever may open it. The matrix
    # alone is asked about the section: ``/auth/me`` still hides it from a
    # reader whose first skill this is, and the link is what tells the screen
    # to read the account again.
    skill_ids: dict[uuid.UUID, uuid.UUID] = {}
    if (await matrix_levels(db, current_user))["bot-skills"] != "none":
        skill_ids = await bot_skills_service.visible_step_skills(
            db, actor, [row["step_id"] for row in result["steps"]]
        )
    # HRP-862: the list shows these figures without computing anything. Before
    # the redaction on purpose - the summary carries no people to redact.
    await coverage.remember_summary(db, actor.tenant_id, container_id, result)
    return coverage.redact_people(result, visible=visible, skill_ids=skill_ids)


@router.get("/containers/{container_id}/gaps", response_model=list[GapRead])
async def list_gaps(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_container),
    current_user: User = Depends(get_current_user),
):
    """HRP-1198: an ``unassigned`` row names the person the match found,
    within the reader's HR scope - the coverage read's own rule."""
    visible = await get_visible_employee_ids(db, current_user)
    return await coverage.gaps(
        db,
        actor.tenant_id,
        container_id,
        user_id=actor.user_id,
        schedule_mapping=actor.manage,
        visible=visible,
        readable=access.visible(actor),
    )


@router.post(
    "/containers/{container_id}/gaps/hire-need",
    response_model=HireNeedRead,
    status_code=201,
    # HRP-821: a draft vacancy is Recruitment's record, so the caller needs
    # that section as well. Coverage became the tenant's to hand out, and
    # handing it to a role must not open a door into a section the matrix
    # keeps closed for them.
    dependencies=[Depends(require_section("recruitment", "manage"))],
)
async def create_hire_need(
    container_id: uuid.UUID,
    data: HireNeedCreate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.manage_actor),
):
    """A person opens the hire need (§6): the section's managers who also
    manage Recruitment. The owner does not: a draft vacancy is
    Recruitment's record (HRP-810)."""
    need = await service.create_hire_need(
        db, actor.tenant_id, container_id, data, user_id=actor.user_id
    )
    cards = await coverage.live_talent_cards(db, actor.tenant_id, {need.vacancy_id})
    return HireNeedRead.model_validate(need).model_copy(
        update={"talent_card_id": coverage.need_link(need, cards)["talent_card_id"]}
    )


# HRP-801 (QA 23.10): "Based on {process}" on the vacancy and on its talent
# card. ``recruitment`` and ``talent_market`` learn nothing about ``work``,
# so their pages ask here. Both paths are shared reads (``SHARED_READS``):
# the Coverage gate does not apply - whoever sees the vacancy or the card
# sees where it came from, under that section's own guard.


async def _origin(
    db: AsyncSession, actor: access.Actor, user: User, container: WorkContainer | None
) -> HireNeedOrigin | None:
    """The title links only for a reader who may open the coverage: the
    section open to them and this container among the ones they read."""
    if container is None:
        return None
    can_open = (await matrix_levels(db, user))[access.SECTION] != "none"
    if can_open:
        try:
            await access.ensure(db, actor, container.id, edit=False)
        except AppError:
            can_open = False
    return HireNeedOrigin(
        container_id=container.id,
        type=container.type,  # type: ignore[arg-type]
        title=container.title,
        can_open=can_open,
    )


@router.get(
    "/origin/vacancies/{vacancy_id}",
    response_model=HireNeedOrigin | None,
    # GET /recruitment/vacancies/{id}'s own guard: the section gate at
    # ``view`` and the vacancy in the reader's recruitment scope.
    dependencies=[Depends(require_section("recruitment")), Depends(vacancy_scope)],
)
async def get_vacancy_origin(
    vacancy_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.current_actor),
    current_user: User = Depends(get_current_user),
):
    container = await service.hire_need_origin(
        db, actor.tenant_id, vacancy_id=vacancy_id
    )
    return await _origin(db, actor, current_user, container)


@router.get(
    "/origin/talent-cards/{card_id}",
    response_model=HireNeedOrigin | None,
    dependencies=[Depends(require_section("talent-market"))],
)
async def get_talent_card_origin(
    card_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.current_actor),
    current_user: User = Depends(get_current_user),
):
    """Answered as for a card without an origin unless the reader may open
    the card - ``get_card_detail``'s own rule, asked only when there is an
    origin to give."""
    from app.modules.talent_market import card_service

    container = await service.hire_need_origin(db, actor.tenant_id, card_id=card_id)
    if container is None:
        return None
    # ponytail: reads the whole card to ask whether the caller may; a scope
    # predicate exported by talent_market if this shows in profiles.
    try:
        await card_service.get_card_detail(
            db, actor.tenant_id, card_id, current_user=current_user
        )
    except AppError:
        return None
    return await _origin(db, actor, current_user, container)


# --- Step skills (HRP-760) ---------------------------------------------------


async def _skill_read(
    db: AsyncSession, tenant_id: uuid.UUID, skill: WorkStepSkill
) -> SkillRead:
    """The one answer about a step's instruction: its generation is the
    step's, the name and the text are what the platform hands out."""
    name, content, in_library = await runs_service.delivered(db, tenant_id, skill)
    return SkillRead.model_validate(skill).model_copy(
        update={"skill_name": name, "content": content, "in_library": in_library}
    )


@router.post("/steps/{step_id}/skill", response_model=SkillRead, status_code=202)
async def generate_step_skill(
    step_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_step),
):
    """Create the step's bot instruction (``SKILL.md``) for the AI role on
    it. Queued (W6, §5.12): the row comes back ``generating`` and the
    screen polls ``GET`` until it is ready. Prechecked before the row is
    claimed, so a tenant without credits is refused rather than left with
    a row that blocks the button until it goes stale."""
    action = service.BILLING_ACTION_SKILL
    cost = await billing_hooks.resolve_cost(db, actor.tenant_id, action)
    await billing_hooks.precheck_action(
        db, actor.tenant_id, action, amount_override=cost
    )
    row = await service.start_step_skill(
        db, actor.tenant_id, step_id, user_id=actor.user_id
    )
    row_id, stamp = row.id, row.updated_at

    from app.core.task_enqueue import enqueue_task
    from app.modules.work.tasks import generate_step_skill as task

    try:
        # HRP-547 hold for the minute the worker takes (§5.11): To finish
        # queues a whole batch at once, and without a hold every one
        # of those requests would pass the same balance check before the
        # first worker deducted anything - a tenant with credit for one
        # skill could queue twelve and end up overdrawn.
        await billing_hooks.reserve_action(
            db,
            actor.tenant_id,
            actor.user_id,
            action,
            entity_type=SKILL_RESERVE_ENTITY,
            entity_id=row_id,
            ttl=service.SKILL_GENERATING_TIMEOUT,
            amount_override=cost,
        )
        await db.commit()
        enqueue_task(
            task,
            str(row_id),
            stamp.isoformat(),
            cost,
            tenant_id=actor.tenant_id,
            user_id=actor.user_id,
            module="work",
            action=action,
        )
    except Exception as exc:
        # The row is already committed as generating and nothing will run
        # it: the hold was refused (a parallel request took the last of the
        # balance between the precheck and here) or the queue is down. Left
        # alone it would block the button until it goes stale
        # (``SKILL_GENERATING_TIMEOUT``), and a hold would sit on the balance
        # until the sweep.
        await db.rollback()
        await billing_hooks.release_action(
            db,
            actor.tenant_id,
            entity_type=SKILL_RESERVE_ENTITY,
            entity_id=row_id,
            action=action,
        )
        # The row says what the response says: on a refused hold that is
        # "credit limit reached", not a generic failure the user cannot act
        # on once the toast is gone. The code travels too, so every later
        # reader gets the text in their own locale (HRP-854); the en
        # message stays as the fallback for rows without a known code.
        await service.fail_step_skill(
            db,
            row_id,
            exc.detail
            if isinstance(exc, AppError) and isinstance(exc.detail, str)
            else "Could not start the generation",
            code=exc.code if isinstance(exc, AppError) else "service_error",
        )
        raise
    return await _skill_read(db, actor.tenant_id, row)


@router.get("/steps/{step_id}/skill", response_model=SkillRead)
async def get_step_skill(
    step_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_step),
):
    """The step's bot instruction and where its generation stands. HRP-1295:
    as handed out - with "Report each run" once the step's bot has a run
    key; the stored file is not touched. HRP-1363: the text is the current
    version of the step's skill in the library, for every reader of the
    process, whoever may open the skill there."""
    skill = await service.get_step_skill(db, actor.tenant_id, step_id)
    return await _skill_read(db, actor.tenant_id, skill)


@router.get("/steps/{step_id}/skill/download")
async def download_step_skill(
    step_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_step),
):
    """The step's bot instruction as a file, as ``get_step_skill`` hands it
    out. The name is fixed ASCII (the Agent Skills format wants
    ``SKILL.md``), so no RFC 5987 encoding is needed."""
    skill = await service.get_step_skill(db, actor.tenant_id, step_id)
    _name, content, _ = await runs_service.delivered(db, actor.tenant_id, skill)
    if content is None:
        raise AppError("work_skill_not_found", 404)
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="SKILL.md"'},
    )


@router.get("/containers/{container_id}/agent-bundle")
async def download_agent_bundle(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_container),
):
    """HRP-866: every ready bot instruction (``SKILL.md``) of the steps AI
    takes, plus a README naming the AI roles and the order of actions, as
    one zip. Whoever reads the container downloads a single bot instruction,
    so they download the set; a read - nothing is generated and nothing is
    billed."""
    return Response(
        content=await bundle.build(db, actor.tenant_id, container_id),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{bundle.ARCHIVE_NAME}"'
        },
    )


# --- AI decomposition (HRP-755) ---------------------------------------------


@router.post("/decomposition/sessions", response_model=SessionRead, status_code=201)
async def create_session(
    data: SessionCreate,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.current_actor),
):
    # The container arrives in the body, so the edit check is here.
    container = await access.ensure(db, actor, data.container_id, edit=True)
    # HRP-1208: the demo's own process, unchanged, is answered by the worker
    # without a model call - it costs nothing, so it is neither prechecked
    # nor held. The decision is frozen on the session with the language it
    # was made in: the worker matches the preset in that language, and a
    # free run that misses it asks the balance before any paid call.
    from app.modules.ai_settings import service as ai_settings_service

    language = (
        await ai_settings_service.get_or_default(db, actor.tenant_id)
    ).content_language
    free = (
        await service.demo_preset(
            db,
            actor.tenant_id,
            {"description": container.description, "goal": container.goal},
            language=language,
        )
        is not None
    )
    # Precheck before the row exists: a 402 must not leave a pending row
    # holding the container's one-active-run slot.
    action = service.BILLING_ACTION_START
    cost = None
    if not free:
        cost = await billing_hooks.resolve_cost(db, actor.tenant_id, action)
        await billing_hooks.precheck_action(
            db, actor.tenant_id, action, amount_override=cost
        )
    sess = await service.create_session(
        db,
        actor.tenant_id,
        actor.user_id,
        data.container_id,
        cost=cost,
        preset_language=language if free else None,
    )
    session_id = sess.id
    # Imported here like the other routers: Celery stays out of the
    # request-path import graph.
    from app.core.task_enqueue import enqueue_task
    from app.modules.work import tasks

    try:
        # HRP-547 hold for the minutes the worker takes, as the SKILL.md
        # path does: the one-active-run guard is per container, so without
        # a hold a tenant can start one run per container and every one of
        # them passes the same balance check before the first worker
        # deducts anything. The TTL is the reaper's cutoff - past it no
        # worker of this run is left to charge.
        if not free:
            await billing_hooks.reserve_action(
                db,
                actor.tenant_id,
                actor.user_id,
                action,
                entity_type=service.DECOMPOSITION_RESERVE_ENTITY,
                entity_id=session_id,
                ttl=timedelta(minutes=tasks.REAPER_STUCK_AGE_MINUTES),
                amount_override=cost,
            )
        await db.commit()
        result = enqueue_task(
            tasks.run_decomposition_session,
            str(session_id),
            tenant_id=actor.tenant_id,
            user_id=actor.user_id,
            module="work",
            action=action,
        )
    except Exception as exc:
        # The hold was refused (a parallel start took the last of the
        # balance between the precheck and here) or the queue is down. The
        # reaper only collects `running` rows: a pending row nobody will
        # ever run would hold the container's slot until someone deletes
        # it, and a hold would sit on the balance until the sweep. The code
        # names the cause, so the reader's locale can render it (HRP-854).
        await db.rollback()
        await service.release_session_hold(db, actor.tenant_id, session_id)
        await service.fail_session(
            db,
            session_id,
            "Could not start the decomposition",
            code=exc.code if isinstance(exc, AppError) else "service_error",
        )
        raise
    sess.celery_task_id = result.id
    await db.commit()
    await db.refresh(sess)
    return sess


@router.get(
    "/containers/{container_id}/decomposition/latest",
    response_model=SessionRead | None,
)
async def latest_session(
    container_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_container),
):
    return await service.latest_session(db, actor.tenant_id, container_id)


@router.get("/decomposition/sessions/{session_id}", response_model=SessionRead)
async def get_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.read_session),
):
    return await service.get_session(db, actor.tenant_id, session_id)


@router.post("/decomposition/sessions/{session_id}/apply", response_model=ApplyResult)
async def apply_session(
    session_id: uuid.UUID,
    data: SessionApply,
    force: bool = Query(
        False,
        description=(
            "Replace steps that carry a generated bot instruction or the "
            "tenant's own edits; without it such a container answers 409."
        ),
    ),
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_session),
):
    return await service.apply_session(
        db,
        actor.tenant_id,
        session_id,
        idempotency_key=data.idempotency_key,
        force=force,
    )


@router.delete("/decomposition/sessions/{session_id}", response_model=SessionRead)
async def cancel_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: access.Actor = Depends(access.edit_session),
):
    return await service.cancel_session(db, actor.tenant_id, session_id)
