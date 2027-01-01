"""Reference rows the demo seed reads and the test schema lacks.

Used by the shared demo tenant in conftest and by the column coverage check.
"""

from __future__ import annotations

from app.modules.ai_workforce import service as agents_service
from app.modules.auth.models import Role
from app.modules.primitives import catalog_data
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


async def reference_data(db: AsyncSession) -> None:
    """What migrations ship, the seed reads and no conftest fixture lays down.

    Without the catalog the seed skips its work fixtures whole; without a
    system role it grants nobody that role. Both silently.
    """
    await db.execute(catalog_data.seed_insert())
    await db.commit()
    await agents_service.seed_packs(db)
    for code, name in (
        ("employee", "Employee"),
        ("manager", "Manager"),
        ("hr", "HR"),
        ("recruiter", "Recruiter"),
        ("hiring_manager", "Hiring Manager"),
    ):
        # By the code alone: it is unique whoever the role belongs to.
        if await db.scalar(select(Role.id).where(Role.code == code)) is None:
            db.add(Role(name=name, code=code, is_system=True))
    await db.commit()
