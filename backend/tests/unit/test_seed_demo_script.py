"""``scripts/seed_demo.py`` - the admin it creates (HRP-1425)."""

from __future__ import annotations

import importlib.util
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from app.modules.auth.models import Role, User, user_roles
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "seed_demo.py"


class _Populated(Exception):
    """Stops the script where its admin is ready, ahead of its commit."""


async def test_the_demo_admin_also_holds_the_employee_role(
    db: AsyncSession, admin_role, monkeypatch: pytest.MonkeyPatch
):
    """The class of HRP-832: an admin left without the baseline role."""
    if await db.scalar(select(Role.id).where(Role.code == "employee")) is None:
        db.add(Role(name="Employee", code="employee", is_system=True))
        await db.flush()

    spec = importlib.util.spec_from_file_location("seed_demo_script", _SCRIPT)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    # The script puts "backend" on sys.path as it loads.
    monkeypatch.setattr(sys, "path", [*sys.path])
    spec.loader.exec_module(script)

    @asynccontextmanager
    async def session():
        yield db

    async def ref_data(_db):
        return {"role_map": {"admin": admin_role}}

    seeded = {}

    async def populate(_db, *, admin_user: User, **_):
        seeded["admin"] = admin_user.id
        raise _Populated

    slug = f"seed-script-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(script, "async_session", session)
    monkeypatch.setattr(script, "fetch_ref_data", ref_data)
    monkeypatch.setattr(script, "populate_tenant", populate)
    monkeypatch.setattr(script, "DEMO_SLUG", slug)
    monkeypatch.setattr(script, "DEMO_ADMIN_EMAIL", f"{slug}@example.com")
    with pytest.raises(_Populated):
        await script.seed()

    codes = await db.scalars(
        select(Role.code)
        .join(user_roles, user_roles.c.role_id == Role.id)
        .where(user_roles.c.user_id == seeded["admin"])
    )
    assert set(codes) == {"admin", "employee"}
    await db.rollback()
