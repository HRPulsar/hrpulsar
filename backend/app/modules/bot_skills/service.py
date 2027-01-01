"""The library of ``SKILL.md`` files (HRP-1358): writing a version and
reading what the caller may see.

Two locks, always in this order: the tenant's name lock (``lock_names``)
around choosing and taking a name, then the skill's row around taking the
next number. Writing a version commits nothing: a generation writes its
skill in the transaction that charges for it. The changes a person makes - a
file, an edit, Access, the owner, the removal - commit themselves.

English only: this file reaches the public tree.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import yaml
from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from app.core.errors import AppError
from app.modules.bot_skills import access
from app.modules.bot_skills.models import (
    BotSkill,
    BotSkillAccessRule,
    BotSkillVersion,
)
from app.modules.bot_skills.schemas import SkillAccessUpdate, SkillRuleRef
from app.modules.bot_skills.upload import FRONTMATTER, SkillFile, title_of
from app.modules.work.access import Actor
from app.modules.work.models import WorkContainer, WorkContainerAccessRule, WorkStep

# The Agent Skills format's limit on ``name``. A generated file keeps it with
# its number too; a file a person uploads may be called longer (``NAME_MAX``).
FILE_NAME_MAX = 64

_NAME_LINE = re.compile(r"^name:[^\r\n]*", re.MULTILINE)


@dataclass(frozen=True)
class StepSkillText:
    """The current text of a step's skill, as stored."""

    skill_id: uuid.UUID
    name: str
    version: int
    body: str


def _yaml_name(name: str) -> str:
    """``name`` as YAML reads it back: in quotes only where the bare word is
    a number, a date, a boolean or nothing at all (``2024``, ``on``,
    ``null``). ``hrp1359skills`` has the same rule: a text it copied has to
    equal the one ``with_name`` makes, or the history holds it twice."""
    try:
        plain = yaml.safe_load(name) == name
    except yaml.YAMLError, ValueError:  # ValueError: a date like 2024-13-45
        plain = False
    return name if plain else json.dumps(name, ensure_ascii=False)


def with_name(body: str, name: str) -> str:
    """``body`` with the ``name:`` line of its frontmatter saying ``name``;
    every other byte as it was. A text with no such line is returned as is."""
    block = FRONTMATTER.match(body)
    if block is None:
        return body
    line = f"name: {_yaml_name(name)}"
    head = _NAME_LINE.sub(lambda _: line, block.group(), count=1)
    return head + body[block.end() :]


# --- Writing ------------------------------------------------------------------


async def lock_names(db: AsyncSession, tenant_id: uuid.UUID) -> None:
    """One writer at a time chooses a name in the tenant's library, until the
    transaction ends: a duplicate-name error would roll back a generation
    that is already paid for. Taken before any skill's row is locked."""
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(f"bot-skills:{tenant_id}")))
    )


async def _free_name(db: AsyncSession, tenant_id: uuid.UUID, name: str) -> str:
    """``name`` of a generated file, or the first of ``name-2``, ``name-3``...
    no living skill has. Under ``lock_names``."""
    # ponytail: reads every name of the tenant; a prefix query once a library
    # outgrows some thousands.
    taken = set(
        await db.scalars(
            select(BotSkill.name).where(
                BotSkill.tenant_id == tenant_id, BotSkill.deleted_at.is_(None)
            )
        )
    )
    candidate, number = name, 1
    while candidate in taken:
        number += 1
        suffix = f"-{number}"
        # The format takes no "--" either.
        candidate = name[: FILE_NAME_MAX - len(suffix)].rstrip("-") + suffix
    return candidate


async def _copy_access(
    db: AsyncSession, skill: BotSkill, container: WorkContainer
) -> None:
    """A new skill starts with the owner, the visibility and the rules of its
    process; what happens to either later is its own. ``hrp1359skills`` does
    the same to the instructions that existed before the library."""
    if container.owner_id is not None:
        skill.owner_id = container.owner_id
    skill.visibility = container.visibility
    rules = await db.scalars(
        select(WorkContainerAccessRule).where(
            WorkContainerAccessRule.container_id == container.id
        )
    )
    db.add_all(
        BotSkillAccessRule(
            tenant_id=skill.tenant_id,
            skill_id=skill.id,
            role_code=rule.role_code,
            position_id=rule.position_id,
            employee_id=rule.employee_id,
        )
        for rule in rules
    )


async def _locked(
    db: AsyncSession, tenant_id: uuid.UUID, *where: ColumnElement[bool]
) -> BotSkill | None:
    """The living skill that answers ``where`` - of several, the latest
    changed - its row locked. The condition is read again once the lock is
    ours, so a skill deleted while we waited is not found."""
    return (
        await db.execute(
            select(BotSkill)
            .where(
                BotSkill.tenant_id == tenant_id, BotSkill.deleted_at.is_(None), *where
            )
            .order_by(BotSkill.updated_at.desc(), BotSkill.id)
            .limit(1)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def append_version(
    db: AsyncSession,
    skill: BotSkill,
    *,
    body: str,
    source: str,
    user_id: uuid.UUID | None,
) -> BotSkillVersion:
    """``body`` as the skill's next version, made the current one. The number
    is taken under the skill's row lock, so two writers get two numbers in a
    row. A skill deleted meanwhile takes no version. Does not commit."""
    await db.flush()
    locked = await _locked(db, skill.tenant_id, BotSkill.id == skill.id)
    if locked is None:
        raise AppError("bot_skill_not_found", 404)
    locked.current_version += 1
    version = BotSkillVersion(
        tenant_id=locked.tenant_id,
        skill_id=locked.id,
        version=locked.current_version,
        body=body,
        source=source,
        created_by_id=user_id,
    )
    db.add(version)
    await db.flush()
    return version


async def _last_generated(db: AsyncSession, skill: BotSkill) -> str | None:
    return await db.scalar(
        select(BotSkillVersion.body)
        .where(
            BotSkillVersion.skill_id == skill.id, BotSkillVersion.source == "coverage"
        )
        .order_by(BotSkillVersion.version.desc())
        .limit(1)
    )


def _named(name: str) -> ColumnElement[bool]:
    """The skill is called ``name``, or ``name`` with a number
    ``_free_name`` gave it."""
    number = func.substring(BotSkill.name, r"-(?:[2-9]|[1-9][0-9]+)$")
    # The pattern has no capturing group, so this is the hyphen with the number.
    cut = func.rtrim(func.left(name, FILE_NAME_MAX - func.length(number)), "-")
    numbered = cut.concat(number)
    return or_(BotSkill.name == name, BotSkill.name == numbered)


async def _step_lost_a_skill(db: AsyncSession, step: WorkStep) -> bool:
    return (
        await db.scalar(
            select(BotSkill.id)
            .where(
                BotSkill.tenant_id == step.tenant_id,
                BotSkill.step_id == step.id,
                BotSkill.deleted_at.is_not(None),
            )
            .limit(1)
        )
    ) is not None


async def record_generated(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    step_id: uuid.UUID,
    name: str,
    body: str,
    user_id: uuid.UUID | None,
    previous_body: str | None = None,
) -> BotSkill:
    """The text a step's generation made, as the next version of the step's
    skill - or as version 1 of a new one. Does not commit: it belongs to the
    transaction that marks the step ready and charges for it.

    The skill keeps its name whatever the model called the file this time;
    the file's ``name:`` line follows the skill. ``previous_body`` is what
    lay on the step before this generation: a text the library never got - a
    worker of the release before wrote it - goes into the history first,
    with no author. The text of a skill an admin deleted does not.

    Lock order: the process, then the step, then ``work_step_skills``, then
    what is taken here. A new skill's foreign keys lock the process and the
    step (``FOR KEY SHARE``), and a new breakdown takes the process first
    and the step's instruction last. A caller that already holds the
    ``work_step_skills`` row must have locked the process and the step
    before it, or the two deadlock."""
    found = (
        await db.execute(
            select(WorkStep, WorkContainer)
            .join(WorkContainer, WorkContainer.id == WorkStep.container_id)
            .where(WorkStep.id == step_id, WorkStep.tenant_id == tenant_id)
            # The caller holds both from before its model call.
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if found is None:
        raise AppError("work_step_not_found", 404)
    step, container = found
    await lock_names(db, tenant_id)
    skill = await _locked(db, tenant_id, BotSkill.step_id == step.id)
    if skill is None:
        if await _step_lost_a_skill(db, step):
            previous_body = None
        # The breakdown was made anew and the step with it: the skill the
        # old step left in the process goes on. The title tells apart two
        # steps whose files the model called the same.
        skill = await _locked(
            db,
            tenant_id,
            BotSkill.step_id.is_(None),
            BotSkill.process_id == container.id,
            BotSkill.source == "coverage",
            BotSkill.title == step.title,
            _named(name),
        )
        if skill is not None:
            skill.step_id = step.id
    if skill is None:
        skill = BotSkill(
            tenant_id=tenant_id,
            name=await _free_name(db, tenant_id, name),
            title=step.title,
            source="coverage",
            process_id=container.id,
            step_id=step.id,
            owner_id=user_id,
            current_version=0,
        )
        db.add(skill)
        await db.flush()
        await _copy_access(db, skill, container)
    skill.title = step.title
    if previous_body and previous_body.strip():
        previous_body = with_name(previous_body, skill.name)
        if previous_body != await _last_generated(db, skill):
            await append_version(
                db, skill, body=previous_body, source="coverage", user_id=None
            )
    await append_version(
        db,
        skill,
        body=with_name(body, skill.name),
        source="coverage",
        user_id=user_id,
    )
    return skill


# --- A person's versions (HRP-1362) ---------------------------------------------


async def _to_write(db: AsyncSession, actor: Actor, skill_id: uuid.UUID) -> BotSkill:
    """The skill, its row locked, and the route's guard once more: the right
    may have gone while we waited for the row."""
    await _to_change(db, actor.tenant_id, skill_id)
    return await access.edit_skill(
        await access.read_skill(skill_id, db, actor), db, actor
    )


async def _write(
    db: AsyncSession, actor: Actor, skill: BotSkill, *, body: str, source: str
) -> int:
    if skill.source == "upload":  # a generated one is called after its step
        skill.title = title_of(body, skill.name)
    version = await append_version(
        db, skill, body=body, source=source, user_id=actor.user_id
    )
    await db.commit()
    return version.version


async def write_version(
    db: AsyncSession,
    actor: Actor,
    skill_id: uuid.UUID,
    file: SkillFile,
    *,
    source: str,
) -> int:
    """The person's text as the next version, and its number. The name is the
    skill's for good: a file that says another one is another skill."""
    skill = await _to_write(db, actor, skill_id)
    if file.name != skill.name:
        raise AppError(
            "bot_skill_name_mismatch", 422, file_name=file.name, name=skill.name
        )
    return await _write(db, actor, skill, body=file.body, source=source)


async def restore_version(
    db: AsyncSession, actor: Actor, skill_id: uuid.UUID, number: int
) -> int:
    """The text of version ``number`` as the next version."""
    skill = await _to_write(db, actor, skill_id)
    if number == skill.current_version:
        raise AppError("bot_skill_version_is_current", 409)
    old = await get_version(
        db, actor.tenant_id, skill.id, number, visible_to=access.visible(actor)
    )
    return await _write(db, actor, skill, body=old.body, source="restore")


async def upload_skill(
    db: AsyncSession, actor: Actor, file: SkillFile
) -> tuple[uuid.UUID, int, bool]:
    """The file as the next version of the skill it names, or as a new skill
    of the person: the skill's id, the version, whether the skill is new. A
    name of a skill they do not see is refused with nothing about it."""
    tenant_id = actor.tenant_id
    await lock_names(db, tenant_id)
    skill = await _locked(db, tenant_id, BotSkill.name == file.name)
    created = skill is None
    if skill is None:
        skill = BotSkill(
            tenant_id=tenant_id,
            name=file.name,
            source="upload",
            owner_id=actor.user_id,
            visibility="restricted",
            current_version=0,
        )
        db.add(skill)
    else:
        if not await db.scalar(
            select(BotSkill.id).where(BotSkill.id == skill.id, access.visible(actor))
        ):
            raise AppError("bot_skill_name_taken", 409)
        await access.edit_skill(skill, db, actor)
    version = await _write(db, actor, skill, body=file.body, source="upload")
    return skill.id, version, created


# --- Access, owner, removal (HRP-1360) -----------------------------------------


async def _to_change(
    db: AsyncSession, tenant_id: uuid.UUID, skill_id: uuid.UUID
) -> BotSkill:
    skill = await _locked(db, tenant_id, BotSkill.id == skill_id)
    if skill is None:
        raise AppError("bot_skill_not_found", 404)
    return skill


async def get_access(
    db: AsyncSession, tenant_id: uuid.UUID, skill: BotSkill
) -> dict[str, Any]:
    """The Access panel of a skill: the form of Coverage's, with no history."""
    # Coverage reads this module, so its own come in here.
    from app.modules.work import service as work_service

    rules = (
        await db.scalars(
            select(BotSkillAccessRule)
            .where(BotSkillAccessRule.skill_id == skill.id)
            .order_by(BotSkillAccessRule.created_at, BotSkillAccessRule.id)
        )
    ).all()
    labels = await work_service.rule_labels(db, tenant_id, rules)
    owner = None
    if skill.owner_id is not None:
        owners = await work_service.owner_summaries(db, tenant_id, {skill.owner_id})
        owner = owners.get(skill.owner_id)
    return {
        "visibility": skill.visibility,
        "owner": owner,
        "rules": [
            {
                "role_code": rule.role_code,
                "position_id": rule.position_id,
                "employee_id": rule.employee_id,
                "label": labels.get(work_service.rule_key(rule)),
            }
            for rule in rules
        ],
    }


async def set_access(
    db: AsyncSession, actor: Actor, skill_id: uuid.UUID, data: SkillAccessUpdate
) -> dict[str, Any]:
    """Replace the visibility and the rules. The skill's row is locked, so
    two saves cannot both insert the same rule. A rule that stays is not
    checked again: someone who left keeps theirs until it is taken out."""
    from app.modules.work import service as work_service

    tenant_id = actor.tenant_id
    await _to_change(db, tenant_id, skill_id)
    # The route's guard once more, now that the row is ours: the admin may
    # have named another owner while we waited for it.
    skill = await access.owned_skill(
        await access.read_skill(skill_id, db, actor), db, actor
    )
    wanted: dict[tuple[str, str], SkillRuleRef] = {}
    for ref in data.rules:
        targets = (ref.role_code, ref.position_id, ref.employee_id)
        if sum(target is not None for target in targets) != 1:
            raise AppError("work_access_rule_invalid", 422)
        wanted.setdefault(work_service.rule_key(ref), ref)
    current = {
        work_service.rule_key(rule): rule
        for rule in await db.scalars(
            select(BotSkillAccessRule).where(BotSkillAccessRule.skill_id == skill.id)
        )
    }
    added = {key: ref for key, ref in wanted.items() if key not in current}
    labels = await work_service.rule_labels(db, tenant_id, list(added.values()))
    for key, ref in added.items():
        if ref.employee_id is not None:
            await work_service.ensure_current_employee(db, tenant_id, ref.employee_id)
        elif ref.position_id is not None and key not in labels:
            raise AppError("work_access_position_invalid", 422)
    skill.visibility = data.visibility
    for key, rule in current.items():
        if key not in wanted:
            await db.delete(rule)
    db.add_all(
        BotSkillAccessRule(tenant_id=tenant_id, skill_id=skill.id, **ref.model_dump())
        for ref in added.values()
    )
    await db.commit()
    return await get_access(db, tenant_id, skill)


async def set_owner(
    db: AsyncSession, tenant_id: uuid.UUID, skill_id: uuid.UUID, owner_id: uuid.UUID
) -> None:
    """The one who had the skill keeps it only by a rule of its Access."""
    from app.modules.work import service as work_service

    skill = await _to_change(db, tenant_id, skill_id)
    people = await work_service.list_people(db, tenant_id)
    if owner_id not in {person["user_id"] for person in people}:
        raise AppError("bot_skill_owner_invalid", 422)
    skill.owner_id = owner_id
    await db.commit()


async def delete_skill(
    db: AsyncSession, tenant_id: uuid.UUID, skill_id: uuid.UUID
) -> None:
    """The skill leaves every list and frees its name; its texts stay in the
    database."""
    skill = await _to_change(db, tenant_id, skill_id)
    skill.deleted_at = datetime.now(UTC)
    await db.commit()


# --- Reading ------------------------------------------------------------------


@dataclass(frozen=True)
class SkillCard:
    """A skill as a list shows it. A process whose own Access does not let the
    reader in (``process_visible_to``) is as absent as a deleted one: its
    fields and its step's are empty. The matrix is not asked: a role Coverage
    is closed to still reads here which process a skill came from
    (docs/core/docs/rbac.md, "Skill library")."""

    skill: BotSkill
    current_version_at: datetime
    process_id: uuid.UUID | None
    process_title: str | None
    step_id: uuid.UUID | None
    step_title: str | None
    step_position: int | None


def _cards(
    tenant_id: uuid.UUID,
    step: type[WorkStep],
    *,
    visible_to: ColumnElement[bool],
    process_visible_to: ColumnElement[bool],
) -> Select:
    """``step`` is the caller's alias of ``WorkStep``. Aliased, as Coverage's
    condition on a process asks about its steps in a subquery, which must not
    take this join for its own; made per call, as an alias configures the
    mappers, and at import not every model is loaded."""
    return (
        select(
            BotSkill,
            BotSkillVersion.created_at,
            WorkContainer.id,
            WorkContainer.title,
            step.id,
            step.title,
            step.position,
        )
        .select_from(BotSkill)
        .join(
            BotSkillVersion,
            and_(
                BotSkillVersion.skill_id == BotSkill.id,
                BotSkillVersion.version == BotSkill.current_version,
            ),
        )
        .outerjoin(
            WorkContainer,
            and_(
                WorkContainer.id == BotSkill.process_id,
                WorkContainer.tenant_id == tenant_id,
                process_visible_to,
            ),
        )
        # Through the process the reader opens, never past it.
        .outerjoin(
            step,
            and_(
                step.id == BotSkill.step_id,
                step.container_id == WorkContainer.id,
            ),
        )
        .where(
            BotSkill.tenant_id == tenant_id,
            BotSkill.deleted_at.is_(None),
            visible_to,
        )
    )


async def list_skills(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    visible_to: ColumnElement[bool],
    process_visible_to: ColumnElement[bool],
    q: str | None = None,
    source: str | None = None,
    process_id: uuid.UUID | None = None,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[SkillCard], int]:
    """One page of the skills the caller sees, the latest changed first, and
    how many there are. ``process_visible_to`` is the caller's condition on
    ``WorkContainer``: a process they may not open neither shows nor finds
    its skill, in ``q`` or in the filter."""
    step = aliased(WorkStep)
    query = _cards(
        tenant_id, step, visible_to=visible_to, process_visible_to=process_visible_to
    )
    if q and (term := q.strip()):
        query = query.where(
            or_(
                *(
                    column.icontains(term, autoescape=True)
                    for column in (
                        BotSkill.title,
                        BotSkill.name,
                        WorkContainer.title,
                        step.title,
                    )
                )
            )
        )
    if source is not None:
        query = query.where(BotSkill.source == source)
    if process_id is not None:
        query = query.where(WorkContainer.id == process_id)
    total = await db.scalar(query.with_only_columns(func.count(BotSkill.id)))
    rows = await db.execute(
        query.order_by(BotSkillVersion.created_at.desc(), BotSkill.id)
        .offset(skip)
        .limit(limit)
    )
    return [SkillCard(*row) for row in rows], total or 0


async def get_card(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skill_id: uuid.UUID,
    *,
    visible_to: ColumnElement[bool],
    process_visible_to: ColumnElement[bool],
) -> SkillCard:
    row = (
        await db.execute(
            _cards(
                tenant_id,
                aliased(WorkStep),
                visible_to=visible_to,
                process_visible_to=process_visible_to,
            ).where(BotSkill.id == skill_id)
        )
    ).one_or_none()
    if row is None:
        raise AppError("bot_skill_not_found", 404)
    return SkillCard(*row)


async def get_skill(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skill_id: uuid.UUID,
    *,
    visible_to: ColumnElement[bool],
) -> BotSkill:
    """A hidden, a deleted, another tenant's and an unknown skill are the
    same 404."""
    skill = (
        await db.execute(
            select(BotSkill).where(
                BotSkill.id == skill_id,
                BotSkill.tenant_id == tenant_id,
                BotSkill.deleted_at.is_(None),
                visible_to,
            )
        )
    ).scalar_one_or_none()
    if skill is None:
        raise AppError("bot_skill_not_found", 404)
    return skill


async def id_by_name(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    name: str,
    *,
    visible_to: ColumnElement[bool],
) -> uuid.UUID:
    """The living skill with exactly this name; one the caller may not see is
    the 404 of ``get_skill``."""
    skill_id = await db.scalar(
        select(BotSkill.id).where(
            BotSkill.tenant_id == tenant_id,
            BotSkill.name == name,
            BotSkill.deleted_at.is_(None),
            visible_to,
        )
    )
    if skill_id is None:
        raise AppError("bot_skill_not_found", 404)
    return skill_id


async def get_version(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skill_id: uuid.UUID,
    version: int,
    *,
    visible_to: ColumnElement[bool],
) -> BotSkillVersion:
    skill = await get_skill(db, tenant_id, skill_id, visible_to=visible_to)
    found = (
        await db.execute(
            select(BotSkillVersion).where(
                BotSkillVersion.skill_id == skill.id,
                BotSkillVersion.version == version,
            )
        )
    ).scalar_one_or_none()
    if found is None:
        raise AppError("bot_skill_not_found", 404)
    return found


async def list_versions(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    skill_id: uuid.UUID,
    *,
    visible_to: ColumnElement[bool],
) -> Sequence[BotSkillVersion]:
    """The skill's history, the current version first, without the texts:
    ``get_version`` reads one."""
    skill = await get_skill(db, tenant_id, skill_id, visible_to=visible_to)
    return (
        await db.scalars(
            select(BotSkillVersion)
            .where(BotSkillVersion.skill_id == skill.id)
            .order_by(BotSkillVersion.version.desc())
            .options(defer(BotSkillVersion.body, raiseload=True))
        )
    ).all()


async def current_bodies(
    db: AsyncSession, tenant_id: uuid.UUID, step_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, StepSkillText]:
    """The current text of each step's living skill; a step with none is not
    in the answer. For Coverage, whose readers are the process's own: no
    condition on who may open the skill in the library."""
    rows = await db.execute(
        select(
            BotSkill.step_id,
            BotSkill.id,
            BotSkill.name,
            BotSkillVersion.version,
            BotSkillVersion.body,
        )
        .join(
            BotSkillVersion,
            and_(
                BotSkillVersion.skill_id == BotSkill.id,
                BotSkillVersion.version == BotSkill.current_version,
            ),
        )
        .where(
            BotSkill.tenant_id == tenant_id,
            BotSkill.step_id.in_(step_ids),
            BotSkill.deleted_at.is_(None),
        )
    )
    return {
        step_id: StepSkillText(skill_id, name, version, body)
        for step_id, skill_id, name, version, body in rows
        if step_id is not None
    }


async def visible_step_skills(
    db: AsyncSession, actor: Actor, step_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """The living skill of each step, where the actor may open it."""
    rows = await db.execute(
        select(BotSkill.step_id, BotSkill.id).where(
            BotSkill.tenant_id == actor.tenant_id,
            BotSkill.step_id.in_(step_ids),
            access.visible(actor),
        )
    )
    return {step_id: skill_id for step_id, skill_id in rows if step_id is not None}


async def handed_out(
    db: AsyncSession, tenant_id: uuid.UUID, step_id: uuid.UUID | None, body: str
) -> str:
    """``body`` as it leaves the platform: plus "Report each run" while a bot
    works on the step and has a run key. The section is never stored. The bot
    kit, which has the steps' bots at hand, asks ``with_report_section``
    itself."""
    # Coverage reads this module, so its own come in here.
    from app.modules.ai_settings import service as ai_settings_service
    from app.modules.work import coverage, runs_service

    if step_id is None or str(step_id) in body:
        return body
    step = (
        await db.execute(
            select(WorkStep).where(
                WorkStep.id == step_id, WorkStep.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if step is None:
        return body
    agent = await coverage.ai_step_bot(db, tenant_id, step)
    if agent is None or not agent["reporting"]:
        return body
    language = (
        await ai_settings_service.get_or_default(db, tenant_id)
    ).content_language
    return runs_service.with_report_section(body, step.id, agent["pack_code"], language)
