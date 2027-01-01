"""``/api/bot-skills`` - the team's library of ``SKILL.md`` files (HRP-1360, HRP-1362).

Who may do what is ``access``: every route that names a skill resolves it
through one of the dependencies there, and the list filters by
``access.visible``. A deleted skill is gone from all of them; a single
version is never deleted, so that path has no ``DELETE``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import make_limiter, user_rate_key
from app.core.upload_validation import assert_declared_size_within_limit
from app.database import get_db
from app.modules.bot_skills import access, service, upload
from app.modules.bot_skills.models import BotSkill, BotSkillVersion
from app.modules.bot_skills.schemas import (
    NO_NUL,
    SkillAccessRead,
    SkillAccessUpdate,
    SkillList,
    SkillOwnerUpdate,
    SkillRead,
    SkillSource,
    SkillUploadRead,
    SkillVersionCreate,
    SkillVersionRead,
    SkillVersionText,
)
from app.modules.work import access as work_access
from app.modules.work import service as work_service
from app.modules.work.access import Actor, current_actor
from app.modules.work.schemas import ProcessPersonRead

router = APIRouter(prefix="/bot-skills", tags=["bot-skills"])

# A version is up to 256 KB, is never deleted on its own and costs nothing, so
# a loop would fill the database. One budget for the three ways to write one.
limiter = make_limiter(user_rate_key)
WRITE_LIMIT = "30/minute;300/hour"
write_limit = limiter.shared_limit(WRITE_LIMIT, scope="bot-skill-write")

# The column's range: a larger number is no version of anything.
VersionNumber = Annotated[int, Path(ge=1, le=2**31 - 1)]
# What the list's query can take: beyond it Postgres refuses the statement.
SearchText = Annotated[str | None, Query(pattern=NO_NUL)]
SkipRows = Annotated[int, Query(ge=0, le=2**31 - 1)]


async def _reads(
    db: AsyncSession, actor: Actor, cards: Sequence[service.SkillCard]
) -> list[SkillRead]:
    owners = await work_service.owner_summaries(
        db, actor.tenant_id, {c.skill.owner_id for c in cards if c.skill.owner_id}
    )
    levels = await access.levels(db, actor, [c.skill for c in cards])
    return [
        SkillRead.model_validate(
            {
                "id": card.skill.id,
                "name": card.skill.name,
                "title": card.skill.title,
                "source": card.skill.source,
                "process_id": card.process_id,
                "process_title": card.process_title,
                "step_id": card.step_id,
                "step_title": card.step_title,
                "step_position": card.step_position,
                "current_version": card.skill.current_version,
                "current_version_at": card.current_version_at,
                "owner": owners.get(card.skill.owner_id)
                if card.skill.owner_id
                else None,
                "visibility": card.skill.visibility,
                "my_access": levels[card.skill.id],
            }
        )
        for card in cards
    ]


async def _read(db: AsyncSession, actor: Actor, skill_id: uuid.UUID) -> SkillRead:
    card = await service.get_card(
        db,
        actor.tenant_id,
        skill_id,
        visible_to=access.visible(actor),
        process_visible_to=work_access.visible(actor),
    )
    return (await _reads(db, actor, [card]))[0]


async def _versions(
    db: AsyncSession, actor: Actor, versions: Sequence[BotSkillVersion]
) -> list[SkillVersionRead]:
    authors = await work_service.owner_summaries(
        db, actor.tenant_id, {v.created_by_id for v in versions if v.created_by_id}
    )
    return [
        SkillVersionRead.model_validate(v).model_copy(
            update={
                "author_name": (
                    authors[v.created_by_id]["name"]
                    if v.created_by_id in authors
                    else None
                )
            }
        )
        for v in versions
    ]


async def _handed_out(
    db: AsyncSession, actor: Actor, skill: BotSkill, number: int
) -> tuple[BotSkillVersion, str]:
    version = await service.get_version(
        db, actor.tenant_id, skill.id, number, visible_to=access.visible(actor)
    )
    return version, await service.handed_out(
        db, actor.tenant_id, skill.step_id, version.body
    )


def skill_file(content: str) -> Response:
    # The name is fixed ASCII, as the Agent Skills format wants it.
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="SKILL.md"'},
    )


@router.get("", response_model=SkillList)
async def list_skills(
    q: SearchText = None,
    source: SkillSource | None = None,
    process_id: uuid.UUID | None = None,
    skip: SkipRows = 0,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
):
    cards, total = await service.list_skills(
        db,
        actor.tenant_id,
        visible_to=access.visible(actor),
        process_visible_to=work_access.visible(actor),
        q=q,
        source=source,
        process_id=process_id,
        skip=skip,
        limit=limit,
    )
    return {"items": await _reads(db, actor, cards), "total": total}


@router.post(
    "/upload",
    response_model=SkillUploadRead,
    dependencies=[Depends(assert_declared_size_within_limit)],
)
@write_limit
async def upload_skill(
    request: Request,
    file: UploadFile = File(...),
    skill_id: uuid.UUID | None = Form(None),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
):
    """A ``.md`` or a zip with one ``SKILL.md``. With ``skill_id`` it is the
    next version of that skill; without, the ``name`` of the file decides."""
    if skill_id is not None:
        # The guard of the routes that name the skill in the path.
        skill = await access.read_skill(skill_id, db, actor)
        await access.edit_skill(skill, db, actor)
    data = await file.read(upload.ZIP_MAX + 1)
    # An archive of many thousand entries takes a while to open.
    parsed, ignored = await run_in_threadpool(upload.read_file, file.filename, data)
    created = False
    if skill_id is not None:
        version = await service.write_version(
            db, actor, skill_id, parsed, source="upload"
        )
    else:
        skill_id, version, created = await service.upload_skill(db, actor, parsed)
    card = await _read(db, actor, skill_id)
    return SkillUploadRead(
        **card.model_dump(), created=created, version=version, ignored_files=ignored
    )


@router.get("/{skill_id}", response_model=SkillRead)
async def get_skill(
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.read_skill),
):
    return await _read(db, actor, skill.id)


@router.delete("/{skill_id}", status_code=204)
async def delete_skill(
    db: AsyncSession = Depends(get_db),
    skill: BotSkill = Depends(access.admin_skill),
) -> None:
    await service.delete_skill(db, skill.tenant_id, skill.id)


@router.get("/{skill_id}/skill.md", response_class=Response)
async def download_skill(
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.read_skill),
):
    _, content = await _handed_out(db, actor, skill, skill.current_version)
    return skill_file(content)


# --- Versions -----------------------------------------------------------------


@router.get("/{skill_id}/versions", response_model=list[SkillVersionRead])
async def list_versions(
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.read_skill),
):
    versions = await service.list_versions(
        db, actor.tenant_id, skill.id, visible_to=access.visible(actor)
    )
    return await _versions(db, actor, versions)


@router.get("/{skill_id}/versions/{version}", response_model=SkillVersionText)
async def get_version(
    version: VersionNumber,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.read_skill),
):
    found, content = await _handed_out(db, actor, skill, version)
    read = (await _versions(db, actor, [found]))[0]
    return SkillVersionText(**read.model_dump(), body=found.body, handed_out=content)


@router.get("/{skill_id}/versions/{version}/skill.md", response_class=Response)
async def download_version(
    version: VersionNumber,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.read_skill),
):
    _, content = await _handed_out(db, actor, skill, version)
    return skill_file(content)


@router.post(
    "/{skill_id}/versions",
    response_model=SkillRead,
    dependencies=[Depends(assert_declared_size_within_limit)],
)
@write_limit
async def write_version(
    request: Request,
    data: SkillVersionCreate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.edit_skill),
):
    parsed = await run_in_threadpool(upload.parse, data.body)
    await service.write_version(db, actor, skill.id, parsed, source="edit")
    return await _read(db, actor, skill.id)


@router.post("/{skill_id}/versions/{version}/restore", response_model=SkillRead)
@write_limit
async def restore_version(
    request: Request,
    version: VersionNumber,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.edit_skill),
):
    """Make current: the old text under a new number."""
    await service.restore_version(db, actor, skill.id, version)
    return await _read(db, actor, skill.id)


# --- Access and owner ---------------------------------------------------------


@router.get("/{skill_id}/access", response_model=SkillAccessRead)
async def get_access(
    db: AsyncSession = Depends(get_db),
    skill: BotSkill = Depends(access.owned_skill),
):
    return await service.get_access(db, skill.tenant_id, skill)


@router.put("/{skill_id}/access", response_model=SkillAccessRead)
async def set_access(
    data: SkillAccessUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.owned_skill),
):
    return await service.set_access(db, actor, skill.id, data)


@router.get("/{skill_id}/people", response_model=list[ProcessPersonRead])
async def list_people(
    db: AsyncSession = Depends(get_db),
    skill: BotSkill = Depends(access.owned_skill),
):
    """Whom a rule can name, and whom the admin can make the owner."""
    return await work_service.list_people(db, skill.tenant_id)


@router.post("/{skill_id}/owner", response_model=SkillRead)
async def set_owner(
    data: SkillOwnerUpdate,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
    skill: BotSkill = Depends(access.admin_skill),
):
    await service.set_owner(db, actor.tenant_id, skill.id, data.owner_id)
    return await _read(db, actor, skill.id)
