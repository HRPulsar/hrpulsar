"""The demo seed after another suite left a bare origin default answer scale.

``TestListScales`` (test_assessment_service.py) used to commit an origin
default "Standard 5-Point Scale" without options when the database had none.
The ``default_answer_scale`` fixture handed that row back as is, the seed
found no scoring options and wrote every assessment without answers: blank
scoring forms, results a recompute wipes to nothing, a review nobody can
approve, a match score a point off the matcher — four test_demo_seed.py
failures that only showed when the gate ran both files in one process.

The bare default is put in place for every test here, whatever the process
already holds, and the seed's own answer and recompute checks run on top.
"""

from datetime import UTC, datetime

import pytest
import pytest_asyncio
from app.modules.assessment.models import AnswerScale
from app.modules.demo.seed import clone_seed_into_demo_tenant
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import DemoWorld, ensure_default_answer_scale
from tests.unit import test_demo_seed as seed_checks


@pytest.fixture(autouse=True)
def _seed_origin_levels(skill_levels):
    """The origin ladder the seed binds to, as in test_demo_seed.py."""
    return skill_levels


@pytest_asyncio.fixture
async def bare_origin_default(db: AsyncSession):
    """Make a committed origin default without options the only live one.

    Whatever origin default the process already holds (test_answer_scales
    commits a full one) is hidden for the test — soft-deleted and
    unflagged, so neither the partial unique index nor a default lookup
    that checks only ``is_default`` sees it — and restored afterwards. The
    bare row is soft-deleted and unflagged in its turn rather than removed:
    by then the seeded assessments and answers reference it and its options.
    """
    hidden_ids = list(
        (
            await db.execute(
                select(AnswerScale.id).where(
                    AnswerScale.tenant_id.is_(None),
                    AnswerScale.is_default.is_(True),
                    AnswerScale.deleted_at.is_(None),
                )
            )
        ).scalars()
    )
    for scale_id in hidden_ids:
        hidden = await db.get(AnswerScale, scale_id)
        hidden.deleted_at = datetime.now(UTC)
        hidden.is_default = False
    await db.flush()
    bare = AnswerScale(title="Standard 5-Point Scale", is_default=True, tenant_id=None)
    db.add(bare)
    await db.commit()
    bare_id = bare.id

    yield bare_id

    await db.rollback()
    bare = await db.get(AnswerScale, bare_id)
    bare.deleted_at = datetime.now(UTC)
    bare.is_default = False
    await db.flush()
    for scale_id in hidden_ids:
        hidden = await db.get(AnswerScale, scale_id)
        hidden.deleted_at = None
        hidden.is_default = True
    await db.commit()


@pytest.mark.asyncio
async def test_seed_answers_after_a_bare_default_scale(
    db: AsyncSession,
    tenant,
    user,
    assessment_statuses,
    assessment_types,
    notification_templates,
    bare_origin_default,
):
    scale = await ensure_default_answer_scale(db)
    assert scale.id == bare_origin_default
    # A tenant of its own: the shared one may have been seeded before the bare
    # default was put in place.
    tenant.is_demo = True
    seeded = await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()
    await seed_checks.test_seed_in_progress_and_done_assessments_have_answers(
        db, DemoWorld(tenant, user.id, seeded)
    )


@pytest.mark.asyncio
async def test_seeded_results_survive_a_recompute_after_a_bare_default_scale(
    db: AsyncSession,
    tenant,
    user,
    assessment_statuses,
    assessment_types,
    bare_origin_default,
):
    scale = await ensure_default_answer_scale(db)
    assert scale.id == bare_origin_default
    await seed_checks.test_seeded_results_survive_a_recompute(
        db, tenant, user, assessment_statuses, assessment_types, scale
    )
