"""HRP-1131: under the employee persona the demo's talent-market beat ends
in a plan request — Will Gapp reacts to "Senior Account Executive", is
short of the bar, and asks his manager for a development plan. The seed
has to give that request someone to go to."""

from __future__ import annotations

import pytest
from app.modules.auth.models import User
from app.modules.company.models import Division
from app.modules.demo.seed import clone_seed_into_demo_tenant
from app.modules.demo.seed_data_employees import NAME_POOL, email_for
from app.modules.demo.service import DEMO_EMPLOYEE_PERSONA_INDEX
from app.modules.employee.models import Employee
from app.modules.talent_market.candidate_service import (
    react_to_card,
    request_development_plan,
)
from app.modules.talent_market.common import resolve_manager_user
from app.modules.talent_market.models import TalentCandidate, TalentCard
from sqlalchemy import select
from sqlalchemy.orm import selectinload


@pytest.fixture(autouse=True)
def _seed_origin_levels(skill_levels):
    return skill_levels


@pytest.mark.asyncio
async def test_the_employee_persona_can_ask_for_a_plan_on_the_ae_card(
    db, tenant, user, assessment_statuses, assessment_types, default_answer_scale
):
    tenant.is_demo = True
    await db.commit()
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    first, last = NAME_POOL[DEMO_EMPLOYEE_PERSONA_INDEX]
    will = (
        await db.execute(
            select(User)
            .options(selectinload(User.roles))
            .where(User.tenant_id == tenant.id, User.email == email_for(first, last))
        )
    ).scalar_one()
    card = (
        await db.execute(
            select(TalentCard).where(
                TalentCard.tenant_id == tenant.id,
                TalentCard.title.like("Senior Account Executive%"),
            )
        )
    ).scalar_one()

    await react_to_card(db, tenant.id, card.id, will)
    result = await request_development_plan(db, tenant.id, card.id, will)

    assert result


@pytest.mark.asyncio
async def test_every_candidate_on_a_published_card_has_a_manager_to_ask(
    db, tenant, user, assessment_statuses, assessment_types, default_answer_scale
):
    """The invariant behind HRP-1131: a candidate's plan request (and the
    card's letters about them) need their division head, and that head
    must not compete on the same card (HRP-971 fences rivals off)."""
    tenant.is_demo = True
    await db.commit()
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    cards = (
        (
            await db.execute(
                select(TalentCard).where(
                    TalentCard.tenant_id == tenant.id,
                    TalentCard.status == "published",
                )
            )
        )
        .scalars()
        .all()
    )
    assert cards
    checked = 0
    for card in cards:
        rows = (
            await db.execute(
                select(TalentCandidate, Employee)
                .join(Employee, Employee.id == TalentCandidate.employee_id)
                .where(TalentCandidate.card_id == card.id)
            )
        ).all()
        for _row, emp in rows:
            division = await db.get(Division, emp.division_id)
            if division is not None and division.manager_id == emp.id:
                continue  # a head asks nobody; the request answers that itself
            manager = await resolve_manager_user(db, emp, card.id)
            assert manager is not None, (
                f"{card.title}: employee {emp.id} has no manager to ask "
                f"(division {division.name if division else None})"
            )
            checked += 1
    assert checked
