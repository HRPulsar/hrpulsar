"""Factories and fixtures of the Coverage tests: a process and its steps,
the people and their assessments, the positions, the bots. Moved out of
test_coverage_matching.py (HRP-1391), which still exports every name for the
modules that import them from there."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from app.core.security import hash_password
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgentPack
from app.modules.ai_workforce.schemas import AgentCreate, PrimitiveOverride
from app.modules.assessment.models import (
    Assessment,
    AssessmentResult,
    AssessmentStatus,
    AssessmentType,
)
from app.modules.auth.models import User
from app.modules.competence.models import Competence, CompetenceGroup, SkillLevel
from app.modules.dictionary.models import DictionaryItem
from app.modules.employee.models import Employee
from app.modules.grade_system.models import GradeCompetenceLink, GradeSpecialization
from app.modules.position.models import Position
from app.modules.primitives import catalog_data
from app.modules.primitives.mapping_service import source_fingerprint
from app.modules.primitives.models import (
    CompetenceMappingState,
    CompetencePrimitive,
    Primitive,
)
from app.modules.work import coverage, service
from app.modules.work.schemas import ContainerCreate, StepCreate, StepUpdate
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
async def seeded(db: AsyncSession):
    await db.execute(catalog_data.seed_insert())
    await db.commit()
    await agents_service.seed_packs(db)


@pytest.fixture(autouse=True)
def no_mapping_enqueue():
    """Coverage schedules a competence mapping when it finds unmapped
    competences; the tests that care patch this themselves."""
    with patch.object(coverage, "_schedule_mapping", new=AsyncMock(return_value=False)):
        yield


@pytest.fixture
async def origin_competence(db: AsyncSession):
    """Origin rows (tenant_id IS NULL) are global and this suite has no
    per-test cleanup, so one left behind is mapped and matched in every later
    tenant's run. The links, the state row and any result cascade off the
    competence; the group has to go by hand."""
    made: list[Competence] = []

    async def make(codes, **kwargs) -> Competence:
        comp = await _competence(db, None, codes, **kwargs)
        made.append(comp)
        return comp

    yield make
    for comp in made:
        await db.execute(delete(Competence).where(Competence.id == comp.id))
        await db.execute(
            delete(CompetenceGroup).where(CompetenceGroup.id == comp.group_id)
        )
    await db.commit()


async def _container(db, tenant, user, **overrides):
    data = ContainerCreate(
        **{
            "type": "process",
            "title": "Month-end close",
            "description": "Finance closes the month",
            **overrides,
        }
    )
    return await service.create_container(db, tenant.id, data, user_id=user.id)


async def _step(db, tenant, container, codes, **attrs):
    return await service.create_step(
        db,
        tenant.id,
        container.id,
        StepCreate(
            title=attrs.pop("title", " ".join(codes) or "sign"),
            primitive_codes=codes,
            **attrs,
        ),
    )


async def _primitive_ids(db, codes) -> dict[str, uuid.UUID]:
    rows = await db.execute(
        select(Primitive.code, Primitive.id).where(Primitive.code.in_(codes))
    )
    return dict(rows.tuples().all())


async def _employee(
    db, tenant, *, last_name="Doe", status="active", position=None
) -> Employee:
    u = User(
        email=f"e-{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password("testpass123"),
        first_name="Jane",
        last_name=last_name,
        tenant_id=tenant.id,
        email_verified_at=datetime.now(UTC),
    )
    db.add(u)
    await db.flush()
    emp = Employee(
        user_id=u.id,
        tenant_id=tenant.id,
        hire_date=date(2024, 1, 1),
        status=status,
        position_id=position.id if position else None,
    )
    db.add(emp)
    await db.commit()
    return emp


async def _competence(
    db, tenant_id, codes, *, applicable_to="both", mapped=True
) -> Competence:
    group = CompetenceGroup(title=f"G {uuid.uuid4().hex[:6]}", tenant_id=tenant_id)
    db.add(group)
    await db.flush()
    comp = Competence(
        title=f"C {uuid.uuid4().hex[:6]}",
        description="d",
        group_id=group.id,
        tenant_id=tenant_id,
        applicable_to=applicable_to,
    )
    db.add(comp)
    await db.flush()
    ids = await _primitive_ids(db, codes)
    db.add_all(
        CompetencePrimitive(
            competence_id=comp.id, primitive_id=ids[c], tenant_id=tenant_id
        )
        for c in codes
    )
    if mapped:
        db.add(
            CompetenceMappingState(
                competence_id=comp.id,
                tenant_id=tenant_id,
                status="manual",
                source_fingerprint=source_fingerprint(comp.title, comp.description),
            )
        )
    await db.commit()
    return comp


async def _done(
    db, tenant, emp, competence, percent, *, days_ago=1, status="done", **attrs
) -> Assessment:
    # Rows conftest seeds: a missing one is an error, never created here.
    status = (
        await db.execute(
            select(AssessmentStatus).where(AssessmentStatus.code == status)
        )
    ).scalar_one()
    kind = (
        await db.execute(select(AssessmentType).where(AssessmentType.code == "self"))
    ).scalar_one()
    a = Assessment(
        tenant_id=tenant.id,
        employee_id=emp.id,
        type_id=kind.id,
        status_id=status.id,
        initiator_id=emp.user_id,
        **{"finished_at": datetime.now(UTC) - timedelta(days=days_ago), **attrs},
    )
    db.add(a)
    await db.flush()
    db.add(
        AssessmentResult(
            assessment_id=a.id,
            competence_id=competence.id,
            avg_score=1,
            percent=percent,
        )
    )
    await db.commit()
    return a


async def _position_expecting(
    db, tenant, competence, *, passing_score=None
) -> Position:
    """A position whose grade matrix requires ``competence``."""
    suffix = uuid.uuid4().hex[:6]
    spec = DictionaryItem(
        type="specialization", title=f"Spec {suffix}", tenant_id=tenant.id
    )
    grade = DictionaryItem(type="grade", title=f"Grade {suffix}", tenant_id=tenant.id)
    level = SkillLevel(tenant_id=tenant.id, title=f"L {suffix}")
    db.add_all([spec, grade, level])
    await db.flush()
    gs = GradeSpecialization(
        tenant_id=tenant.id,
        grade_id=grade.id,
        specialization_id=spec.id,
        salary_currency="EUR",
        passing_score=passing_score,
    )
    db.add(gs)
    await db.flush()
    db.add(
        GradeCompetenceLink(
            grade_specialization_id=gs.id,
            competence_id=competence.id,
            skill_level_id=level.id,
        )
    )
    pos = Position(
        tenant_id=tenant.id,
        title=f"Pos {suffix}",
        source="manual",
        specialization_id=spec.id,
        grade_id=grade.id,
    )
    db.add(pos)
    await db.commit()
    return pos


async def _pack_id(db, code) -> uuid.UUID:
    return (
        await db.execute(
            select(AIAgentPack.id).where(
                AIAgentPack.code == code, AIAgentPack.tenant_id.is_(None)
            )
        )
    ).scalar_one()


async def _agent(
    db, tenant, user, pack_code, *, name="Cursor", add=(), category="other"
):
    # HRP-1324: a model's bot by default - code does a step with no bot
    # instruction and no bot to wait for, which is not what most tests mean.
    return await agents_service.create_agent(
        db,
        tenant.id,
        AgentCreate(
            name=name,
            category=category,
            pack_id=await _pack_id(db, pack_code),
            primitives=[PrimitiveOverride(code=c, mode="add") for c in add],
        ),
        user_id=user.id,
    )


async def _put(db, tenant, step, agent, **more):
    """HRP-1325: the company puts the bot on the step, as the panel does."""
    return await service.update_step(
        db, tenant.id, step["id"], StepUpdate(manual_agent_id=agent["id"], **more)
    )


async def _row(db, tenant, container, step_id):
    result = await coverage.compute(db, tenant.id, container.id)
    return next(s for s in result["steps"] if s["step_id"] == step_id), result
