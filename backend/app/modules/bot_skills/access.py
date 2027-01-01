"""Who opens a skill of the library and what they may do with it (HRP-1358).

The one place of the rule: callers pass ``visible(actor)`` or
``visible_to_key()`` to the service and never spell a condition themselves.
A user opens a skill when any of these holds:

* they are the tenant's admin - by role, whatever the section matrix says;
* the skill is ``company``-wide;
* they own it;
* one of its rules names their role, their current position or them.

HR reads every process of Coverage and has no such right here: only a
skill's own Access opens it.

A rule lets edit a ``restricted`` skill too, except one that names the
``employee`` role: every account holds it, so that rule is the whole company,
and the whole company only reads.

The router asks through the dependencies at the bottom: a refusal comes
before the body of the request is validated, and a skill the caller does not open
is the same 404 on every route. ``test_bot_skills_router.py`` fails a route
that has none.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Literal

from fastapi import Depends
from sqlalchemy import ColumnElement, and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rbac_hooks
from app.core.errors import AppError
from app.core.sections import Level
from app.database import get_db
from app.modules.auth.models import User
from app.modules.auth.roles import BASELINE_ROLE_CODE
from app.modules.bot_skills.models import BotSkill, BotSkillAccessRule
from app.modules.work.access import Actor, actor_for, current_actor
from app.modules.work.models import WorkContainer

Access = Literal["admin", "owner", "edit", "read"]


def is_admin(actor: Actor) -> bool:
    return not rbac_hooks.admin_equivalent_codes().isdisjoint(actor.role_codes)


def _named_by_a_rule(actor: Actor, role_codes: Iterable[str]) -> ColumnElement[bool]:
    rule = BotSkillAccessRule
    matches: list[ColumnElement[bool]] = [rule.role_code.in_(role_codes)]
    if actor.position_id is not None:
        matches.append(rule.position_id == actor.position_id)
    if actor.employee_id is not None:
        matches.append(rule.employee_id == actor.employee_id)
    return exists().where(rule.skill_id == BotSkill.id, or_(*matches))


def visible(actor: Actor) -> ColumnElement[bool]:
    """The read condition on ``BotSkill`` for a person. The tenant filter is
    the service's: every function there takes the tenant."""
    alive = BotSkill.deleted_at.is_(None)
    if is_admin(actor):
        return alive
    return and_(
        alive,
        or_(
            BotSkill.visibility == "company",
            BotSkill.owner_id == actor.user_id,
            _named_by_a_rule(actor, actor.role_codes),
        ),
    )


def visible_to_key() -> ColumnElement[bool]:
    """The read condition for a library key: a key is handed to people and
    tools nobody can name, so it opens what the whole company opens."""
    return and_(BotSkill.deleted_at.is_(None), BotSkill.visibility == "company")


def process_visible_to_key() -> ColumnElement[bool]:
    """The condition on ``WorkContainer`` that goes with ``visible_to_key``:
    a skill opened to the company may come from a process that is not."""
    return WorkContainer.visibility == "company"


async def levels(
    db: AsyncSession, actor: Actor, skills: Sequence[BotSkill]
) -> dict[uuid.UUID, Access]:
    """What the actor may do with each of the skills they already read
    (``visible``). On a ``company`` skill the rules are kept but give
    nothing."""
    if is_admin(actor):
        return {skill.id: "admin" for skill in skills}
    out: dict[uuid.UUID, Access] = {
        skill.id: "owner" if skill.owner_id == actor.user_id else "read"
        for skill in skills
    }
    ruled = [
        skill.id
        for skill in skills
        if skill.visibility == "restricted" and out[skill.id] == "read"
    ]
    if ruled:
        roles = [code for code in actor.role_codes if code != BASELINE_ROLE_CODE]
        for skill_id in await db.scalars(
            select(BotSkill.id).where(
                BotSkill.tenant_id == actor.tenant_id,
                BotSkill.id.in_(ruled),
                _named_by_a_rule(actor, roles),
            )
        ):
            out[skill_id] = "edit"
    return out


async def level(db: AsyncSession, actor: Actor, skill: BotSkill) -> Access:
    return (await levels(db, actor, [skill]))[skill.id]


async def section_level(db: AsyncSession, user: User, matrix_level: Level) -> Level:
    """``/auth/me.sections["bot-skills"]``: the admin always, anyone else once
    at least one skill is theirs to read. The menu entry needs a skill; the
    routes behind it do not. ``manage`` is the admin's alone (the section's
    ceilings) and a platform-level role's."""
    if matrix_level != "view":
        return matrix_level
    actor = await actor_for(db, user)
    if is_admin(actor):
        return matrix_level
    found = await db.scalar(
        select(BotSkill.id)
        .where(BotSkill.tenant_id == actor.tenant_id, visible(actor))
        .limit(1)
    )
    return matrix_level if found is not None else "none"


# --- Route dependencies -------------------------------------------------------


async def read_skill(
    skill_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
) -> BotSkill:
    # The service reads the schemas, and those the ``Access`` above.
    from app.modules.bot_skills import service

    return await service.get_skill(
        db, actor.tenant_id, skill_id, visible_to=visible(actor)
    )


async def edit_skill(
    skill: BotSkill = Depends(read_skill),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
) -> BotSkill:
    """Whoever may write a version."""
    if await level(db, actor, skill) == "read":
        raise AppError("bot_skill_edit_forbidden", 403)
    return skill


async def owned_skill(
    skill: BotSkill = Depends(read_skill),
    db: AsyncSession = Depends(get_db),
    actor: Actor = Depends(current_actor),
) -> BotSkill:
    """The Access panel: the owner's and the admin's."""
    if await level(db, actor, skill) not in ("admin", "owner"):
        raise AppError("bot_skill_edit_forbidden", 403)
    return skill


async def admin_skill(
    skill: BotSkill = Depends(read_skill), actor: Actor = Depends(current_actor)
) -> BotSkill:
    """The removal and the change of the owner."""
    if not is_admin(actor):
        raise AppError("auth_insufficient_permissions", 403)
    return skill
