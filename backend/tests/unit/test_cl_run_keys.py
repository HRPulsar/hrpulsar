"""HRP-1295 (design part 8, the bot's key): a run report key per bot - shown
once, stored as a SHA-256 only, one active per bot, rotated and revoked by
whoever runs the bot registry."""

from __future__ import annotations

import hashlib
import os
import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory
from app.config import settings
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgentKey, AIWorkforceAuditLog
from app.modules.company.models import Tenant
from sqlalchemy import event, select

from tests.unit.test_ai_workforce_router import _setup, _user_with_role
from tests.unit.test_schema_drift import _alembic_config
from tests.unit.test_schema_drift import migrated_engine as _migrated

migrated_engine = _migrated
# HRP-1295: the tables migration ``clruns01`` creates.
RUN_TABLES = {"ai_agent_keys", "work_step_runs"}


async def _bot(auth_client, db) -> str:
    packs = await _setup(db)
    created = await auth_client.post(
        "/api/ai-workforce/agents",
        json={
            "name": "Support bot",
            "category": "chat",
            "pack_id": str(packs["drafting"]),
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


async def _keys(db, agent_id) -> list[AIAgentKey]:
    db.expire_all()
    rows = await db.execute(
        select(AIAgentKey)
        .where(AIAgentKey.agent_id == agent_id)
        .order_by(AIAgentKey.created_at)
    )
    return list(rows.scalars().all())


class TestIssue:
    async def test_the_raw_key_is_shown_once_and_only_its_hash_is_kept(
        self, auth_client, db
    ):
        agent_id = await _bot(auth_client, db)
        issued = await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        assert issued.status_code == 201, issued.text
        assert issued.headers["cache-control"] == "no-store"
        body = issued.json()
        raw = body["key"]
        assert raw.startswith("hrpr_") and len(raw) > 40
        assert body["prefix"] == raw[:12]
        assert body["created_at"]

        [row] = await _keys(db, agent_id)
        assert row.key_hash == hashlib.sha256(raw.encode()).hexdigest()
        assert raw not in {row.key_hash, row.prefix}
        assert row.revoked_at is None

        # Never again: the bot's record names the key by its prefix only.
        read = await auth_client.get(f"/api/ai-workforce/agents/{agent_id}")
        assert raw not in read.text
        assert read.json()["run_key"] == {
            "prefix": raw[:12],
            "created_at": body["created_at"],
            "last_used_at": None,
        }
        listed = await auth_client.get("/api/ai-workforce/agents")
        assert raw not in listed.text
        assert listed.json()["items"][0]["run_key"]["prefix"] == raw[:12]

    async def test_a_bot_without_a_key_reads_null(self, auth_client, db):
        agent_id = await _bot(auth_client, db)
        read = await auth_client.get(f"/api/ai-workforce/agents/{agent_id}")
        assert read.json()["run_key"] is None

    async def test_a_second_issue_rotates_the_key(self, auth_client, db):
        agent_id = await _bot(auth_client, db)
        first = (
            await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        ).json()
        second = (
            await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        ).json()
        assert first["key"] != second["key"]
        old, new = await _keys(db, agent_id)
        assert old.revoked_at is not None
        assert new.revoked_at is None
        assert new.prefix == second["prefix"]

    async def test_a_deactivated_bot_gets_no_key(self, auth_client, db):
        agent_id = await _bot(auth_client, db)
        await auth_client.delete(f"/api/ai-workforce/agents/{agent_id}")
        issued = await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        assert issued.status_code == 409
        assert issued.json()["code"] == "ai_agent_inactive"
        assert await _keys(db, agent_id) == []

    async def test_issue_and_revoke_are_audited_without_the_key(self, auth_client, db):
        agent_id = await _bot(auth_client, db)
        raw = (
            await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        ).json()["key"]
        await auth_client.delete(f"/api/ai-workforce/agents/{agent_id}/run-key")
        rows = (
            (
                await db.execute(
                    select(AIWorkforceAuditLog)
                    .where(AIWorkforceAuditLog.target_id == agent_id)
                    .order_by(AIWorkforceAuditLog.created_at)
                )
            )
            .scalars()
            .all()
        )
        actions = [r.action for r in rows]
        assert actions[-2:] == ["agent.run_key_issued", "agent.run_key_revoked"]
        for row in rows[-2:]:
            assert row.payload == {"prefix": raw[:12]}
            assert raw not in str(row.payload)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        assert all(digest not in str(r.payload) for r in rows)


class TestRevoke:
    async def test_revoke_takes_the_key_off_at_once(self, auth_client, db):
        agent_id = await _bot(auth_client, db)
        await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        revoked = await auth_client.delete(
            f"/api/ai-workforce/agents/{agent_id}/run-key"
        )
        assert revoked.status_code == 204
        [row] = await _keys(db, agent_id)
        assert row.revoked_at is not None
        read = await auth_client.get(f"/api/ai-workforce/agents/{agent_id}")
        assert read.json()["run_key"] is None

    async def test_revoke_locks_the_bot_like_a_rotation(
        self, auth_client, db, tenant, user
    ):
        """A revoke racing a rotation waits on the bot row, so it cannot
        leave the fresh key active with no audit entry."""
        tenant_id, user_id = tenant.id, user.id
        agent_id = await _bot(auth_client, db)
        await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        seen: list[str] = []

        def capture(conn, cursor, statement, *args):
            seen.append(statement)

        engine = db.bind.sync_engine
        event.listen(engine, "before_cursor_execute", capture)
        try:
            await agents_service.revoke_run_key(db, tenant_id, agent_id, user_id)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert any("FROM ai_agents" in s and "FOR UPDATE" in s for s in seen)

    async def test_revoke_without_a_key_is_a_no_op(self, auth_client, db):
        agent_id = await _bot(auth_client, db)
        revoked = await auth_client.delete(
            f"/api/ai-workforce/agents/{agent_id}/run-key"
        )
        assert revoked.status_code == 204

    async def test_switching_a_bot_off_revokes_its_key(
        self, auth_client, db, tenant, user
    ):
        """No live key is left on a bot nobody may use; revoking it again
        is a no-op."""
        tenant_id, user_id = tenant.id, user.id
        agent_id = await _bot(auth_client, db)
        raw = (
            await auth_client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        ).json()["key"]
        deleted = await auth_client.delete(f"/api/ai-workforce/agents/{agent_id}")
        assert deleted.status_code == 200
        assert deleted.json()["run_key"] is None
        [row] = await _keys(db, agent_id)
        assert row.revoked_at is not None
        audit = (
            (
                await db.execute(
                    select(AIWorkforceAuditLog).where(
                        AIWorkforceAuditLog.target_id == agent_id,
                        AIWorkforceAuditLog.action == "agent.run_key_revoked",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [a.payload for a in audit] == [
            {"prefix": raw[:12], "reason": "agent_deactivated"}
        ]
        await agents_service.revoke_run_key(db, tenant_id, agent_id, user_id)
        assert len(await _keys(db, agent_id)) == 1


class TestRights:
    async def test_another_tenants_bot_is_not_found(self, auth_client, client, db):
        agent_id = await _bot(auth_client, db)
        other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:8]}")
        db.add(other)
        await db.commit()
        _, token, _ = await _user_with_role(db, other, "admin")
        client.headers["Authorization"] = f"Bearer {token}"
        assert (
            await client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
        ).status_code == 404
        assert (
            await client.delete(f"/api/ai-workforce/agents/{agent_id}/run-key")
        ).status_code == 404
        assert await _keys(db, agent_id) == []

    async def test_only_the_registrys_managers_handle_keys(
        self, auth_client, client, db, tenant
    ):
        """A process editor may not: the key is the bot's, shared by every
        process it works in - a rotation breaks other people's runners."""
        agent_id = await _bot(auth_client, db)
        for role in ("employee", "manager"):
            _, token, _ = await _user_with_role(db, tenant, role)
            client.headers["Authorization"] = f"Bearer {token}"
            assert (
                await client.post(f"/api/ai-workforce/agents/{agent_id}/run-key")
            ).status_code == 403, role
            assert (
                await client.delete(f"/api/ai-workforce/agents/{agent_id}/run-key")
            ).status_code == 403, role
        assert await _keys(db, agent_id) == []


@pytest.mark.migrations
def test_the_migration_goes_down_and_up(migrated_engine):
    url = migrated_engine.url.render_as_string(hide_password=False)
    async_url = url.replace("+psycopg2", "+asyncpg")
    cfg = _alembic_config(url)

    def tables() -> set[str]:
        return set(sa.inspect(migrated_engine).get_table_names())

    previous_url, previous_env = settings.database_url, os.environ.get("DATABASE_URL")
    settings.database_url = async_url
    os.environ["DATABASE_URL"] = async_url
    try:
        assert tables() >= RUN_TABLES
        # Its own down_revision: the migration is re-chained at merge.
        previous = ScriptDirectory.from_config(cfg).get_revision("clruns01")
        command.downgrade(cfg, previous.down_revision)
        assert not RUN_TABLES & tables()
        command.upgrade(cfg, "heads")
        assert tables() >= RUN_TABLES
    finally:
        settings.database_url = previous_url
        if previous_env is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_env
