"""HRP-1295 (design part 8, API): a bot reports its runs - counts and a
status per step, nothing about people or content - with its own key, and
the key opens nothing else."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.config import settings
from app.main import app
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgentKey
from app.modules.public_api import router as public_router
from app.modules.public_api import service as public_api_service
from app.modules.public_api.router import _get_api_key_for_rate_limit, limiter
from app.modules.work.models import WorkStepRun
from limits import parse
from sqlalchemy import select

from tests.conftest import bare_request
from tests.unit.test_coverage_matching import _agent, _container, _step
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_coverage_tenant_isolation import _other_tenant
from tests.unit.test_work_containers import _user_with_role

no_mapping_enqueue = _quiet
seeded = _seeded

URL = "/api/v1/runs"


@pytest.fixture
async def setup(db, tenant, user, seeded):
    bot = await _agent(db, tenant, user, "drafting", name="Alpha")
    raw, _key = await agents_service.issue_run_key(db, tenant.id, bot["id"], user.id)
    c = await _container(db, tenant, user)
    first = await _step(db, tenant, c, ["P5"])
    second = await _step(db, tenant, c, ["P5"], title="Second")
    return {
        "tenant_id": tenant.id,
        "bot": bot,
        "key": raw,
        "container": c,
        "steps": [first, second],
    }


def _mac(ref: str) -> str:
    """How a ref is stored: HMAC-SHA256 under the signing secret."""
    return hmac.new(
        settings.jwt_secret.encode(), f"run-ref:{ref}".encode(), hashlib.sha256
    ).hexdigest()


def _run(step, **fields) -> dict:
    return {"step_id": str(step["id"]), "status": "done", **fields}


async def _post(client, key, runs, **extra):
    # ASCII-escaped JSON, as most clients send it.
    return await client.post(
        URL,
        content=json.dumps({"runs": runs, **extra}),
        headers={"X-API-Key": key, "Content-Type": "application/json"},
    )


async def _rows(db, setup) -> list[WorkStepRun]:
    """This test's rows: the suite keeps every test's data."""
    tenant_id = setup["tenant_id"]
    db.expire_all()
    rows = await db.execute(
        select(WorkStepRun).where(WorkStepRun.tenant_id == tenant_id)
    )
    return list(rows.scalars().all())


class TestAccepted:
    async def test_a_report_is_stored_against_the_key_and_the_step(
        self, client, db, tenant, setup
    ):
        step = setup["steps"][0]
        tenant_id, container_id = tenant.id, setup["container"].id
        finished = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0)
        r = await _post(
            client,
            setup["key"],
            [_run(step, count=30, finished_at=finished.isoformat(), ref="run-1")],
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"accepted": 1, "duplicates": 0}
        [row] = await _rows(db, setup)
        assert row.tenant_id == tenant_id
        assert row.container_id == container_id
        assert row.step_id == step["id"]
        assert row.agent_id == setup["bot"]["id"]
        assert (row.status, row.count) == ("done", 30)
        # The runner's id is kept as a digest only: free text could be
        # anything, a customer's name included.
        assert row.ref_hash == _mac("run-1")
        # Keyed with the server's secret: a dump cannot confirm a guessed ref.
        assert row.ref_hash != hashlib.sha256(b"run-1").hexdigest()
        assert "ref" not in WorkStepRun.__table__.c
        assert row.finished_at == finished

    async def test_defaults_count_one_and_finished_now(self, client, db, setup):
        before = datetime.now(UTC)
        r = await _post(client, setup["key"], [_run(setup["steps"][0])])
        assert r.json() == {"accepted": 1, "duplicates": 0}
        [row] = await _rows(db, setup)
        assert row.count == 1 and row.ref_hash is None
        assert before - timedelta(seconds=1) <= row.finished_at <= datetime.now(UTC)

    async def test_a_time_without_a_zone_is_utc(self, client, db, setup):
        naive = (datetime.now(UTC) - timedelta(hours=1)).replace(
            tzinfo=None, microsecond=0
        )
        r = await _post(
            client,
            setup["key"],
            [_run(setup["steps"][0], finished_at=naive.isoformat())],
        )
        assert r.status_code == 200, r.text
        [row] = await _rows(db, setup)
        assert row.finished_at == naive.replace(tzinfo=UTC)

    async def test_a_ref_counts_once_per_bot_and_step(self, client, db, setup):
        first, second = setup["steps"]
        r = await _post(
            client,
            setup["key"],
            [
                _run(first, ref="run-1"),
                _run(first, ref="run-1"),  # the same run twice in one batch
                _run(second, ref="run-1"),  # another step's run-1
                _run(first),
                _run(first),  # no ref: every one counts
                # An empty ref - a runner's variable that came out blank -
                # is no ref, not one id every run shares.
                _run(first, ref=""),
                _run(first, ref=""),
            ],
        )
        assert r.json() == {"accepted": 6, "duplicates": 1}
        again = await _post(client, setup["key"], [_run(first, ref="run-1")])
        assert again.json() == {"accepted": 0, "duplicates": 1}
        assert len(await _rows(db, setup)) == 6

    @pytest.mark.parametrize("ref", ["run\x00one", "a\tb\x1fc", "x" * 200])
    async def test_any_ref_is_kept_as_a_digest(self, client, db, setup, ref):
        """A NUL or a control character in the runner's id is no 500:
        only its digest is stored, and it still dedups."""
        step = setup["steps"][0]
        r = await _post(
            client, setup["key"], [_run(step, ref=ref), _run(step, ref=ref)]
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"accepted": 1, "duplicates": 1}
        [row] = await _rows(db, setup)
        digest = _mac(ref)
        assert row.ref_hash == digest

    async def test_a_blank_ref_is_no_ref(self, client, db, setup):
        step = setup["steps"][0]
        r = await _post(
            client, setup["key"], [_run(step, ref="  "), _run(step, ref="  ")]
        )
        assert r.json() == {"accepted": 2, "duplicates": 0}
        assert {row.ref_hash for row in await _rows(db, setup)} == {None}

    async def test_a_ref_is_trimmed_before_its_digest(self, client, db, setup):
        step = setup["steps"][0]
        r = await _post(
            client, setup["key"], [_run(step, ref="run-7"), _run(step, ref=" run-7\n")]
        )
        assert r.json() == {"accepted": 1, "duplicates": 1}
        [row] = await _rows(db, setup)
        assert row.ref_hash == _mac("run-7")

    async def test_a_step_another_bot_does_now_keeps_the_reporting_bot(
        self, client, db, tenant, user, setup
    ):
        """The company changed the step's bot and the old runner still
        reports: the fact is kept, under the bot that sent it."""
        beta = await _agent(db, tenant, user, "drafting", name="Beta")
        step = setup["steps"][0]
        from tests.unit.test_coverage_overrides import _patch

        await _patch(db, tenant, step, manual_agent_id=beta["id"])
        r = await _post(client, setup["key"], [_run(step)])
        assert r.json() == {"accepted": 1, "duplicates": 0}
        [row] = await _rows(db, setup)
        assert row.agent_id == setup["bot"]["id"]

    async def test_the_key_is_seen_in_use(self, client, db, setup):
        await _post(client, setup["key"], [_run(setup["steps"][0])])
        db.expire_all()
        key = (
            await db.execute(
                select(AIAgentKey).where(AIAgentKey.agent_id == setup["bot"]["id"])
            )
        ).scalar_one()
        assert key.last_used_at is not None


class TestRefused:
    async def test_a_step_of_another_tenant_writes_nothing(self, client, db, setup):
        other = await _other_tenant(db)
        other_id = other.id
        admin, _ = await _user_with_role(db, other, "admin")
        c = await _container(db, other, admin)
        foreign = await _step(db, other, c, ["P5"])
        r = await _post(client, setup["key"], [_run(setup["steps"][0]), _run(foreign)])
        assert r.status_code == 404
        body = r.json()
        assert body["code"] == "step_not_found"
        assert body["detail"]["index"] == 1
        assert await _rows(db, setup) == []
        assert await _rows(db, {"tenant_id": other_id}) == []

    async def test_a_step_that_does_not_exist_is_not_found(self, client, db, setup):
        r = await _post(
            client, setup["key"], [{"step_id": str(uuid.uuid4()), "status": "done"}]
        )
        assert r.status_code == 404
        assert r.json()["detail"]["index"] == 0

    @pytest.mark.parametrize(
        "field",
        [{"customer": "Jane Doe"}, {"text": "the reply we sent"}, {"employee_id": "x"}],
    )
    async def test_no_field_for_people_or_content(self, client, db, setup, field):
        r = await _post(client, setup["key"], [_run(setup["steps"][0], **field)])
        assert r.status_code == 422
        r = await _post(client, setup["key"], [_run(setup["steps"][0])], **field)
        assert r.status_code == 422
        assert await _rows(db, setup) == []

    @pytest.mark.parametrize(
        "shift", [timedelta(days=7, minutes=1), timedelta(minutes=-6)]
    )
    async def test_finished_at_outside_the_window(self, client, db, setup, shift):
        at = (datetime.now(UTC) - shift).isoformat()
        r = await _post(
            client,
            setup["key"],
            [_run(setup["steps"][0]), _run(setup["steps"][1], finished_at=at)],
        )
        assert r.status_code == 422
        assert r.json()["code"] == "run_finished_at_out_of_range"
        assert r.json()["detail"]["index"] == 1
        assert await _rows(db, setup) == []

    @pytest.mark.parametrize(
        "runs",
        [
            [],
            "many",
            [{"status": "done"}],
            "bad-status",
            "count-0",
            "count-10001",
            "long-ref",
        ],
    )
    async def test_a_malformed_batch_is_refused(self, client, db, setup, runs):
        step = setup["steps"][0]
        runs = (
            {
                "many": [_run(step)] * 101,
                "bad-status": [_run(step, status="ok")],
                "count-0": [_run(step, count=0)],
                "count-10001": [_run(step, count=10_001)],
                "long-ref": [_run(step, ref="x" * 201)],
            }.get(runs, runs)
            if isinstance(runs, str)
            else runs
        )
        r = await _post(client, setup["key"], runs)
        assert r.status_code == 422
        assert await _rows(db, setup) == []

    async def test_a_hundred_runs_are_one_batch(self, client, db, setup):
        r = await _post(client, setup["key"], [_run(setup["steps"][0])] * 100)
        assert r.json() == {"accepted": 100, "duplicates": 0}


class TestKeys:
    async def _refused(self, client, key, setup):
        r = await _post(client, key, [_run(setup["steps"][0])])
        assert r.status_code == 401, r.text
        assert r.json()["code"] == "invalid_run_key"

    async def test_a_wrong_key(self, client, setup):
        await self._refused(client, "hrpr_" + "x" * 43, setup)
        await self._refused(client, "nonsense", setup)

    async def test_a_rotated_key(self, client, db, tenant, user, setup):
        await agents_service.issue_run_key(db, tenant.id, setup["bot"]["id"], user.id)
        await self._refused(client, setup["key"], setup)

    async def test_a_revoked_key(self, client, db, tenant, user, setup):
        await agents_service.revoke_run_key(db, tenant.id, setup["bot"]["id"], user.id)
        await self._refused(client, setup["key"], setup)

    async def test_the_key_of_a_deactivated_bot(self, client, db, tenant, user, setup):
        await agents_service.delete_agent(
            db, tenant.id, setup["bot"]["id"], user_id=user.id
        )
        await self._refused(client, setup["key"], setup)

    async def test_a_public_api_key_does_not_report(
        self, client, db, tenant, user, setup
    ):
        api_key = await public_api_service.create_api_key(
            db, tenant.id, user.id, "Sync"
        )
        await self._refused(client, api_key["key"], setup)

    async def test_a_bot_key_opens_no_other_endpoint(self, client, setup):
        for path in ("/api/v1/employees", "/api/v1/divisions"):
            r = await client.get(path, headers={"X-API-Key": setup["key"]})
            assert r.status_code == 401, path
        r = await client.post(
            "/api/v1/employees:batch",
            json={"items": []},
            headers={"X-API-Key": setup["key"]},
        )
        assert r.status_code == 401

    async def test_nothing_is_validated_before_the_key(self, client, db, setup):
        r = await client.post(URL, json={"runs": "?"}, headers={"X-API-Key": "nope"})
        assert r.status_code == 401


class TestSpec:
    async def test_the_spec_for_a_bot_lists_the_run_report_only(self, client, setup):
        r = await client.get(
            "/api/v1/openapi.json", headers={"X-API-Key": setup["key"]}
        )
        assert r.status_code == 200
        spec = r.json()
        assert list(spec["paths"]) == [URL]
        assert set(spec["paths"][URL]) == {"post"}
        assert spec["servers"][0]["url"].startswith("http")
        # Only what the run report uses - nothing of the rest of the API.
        schemas = set(spec["components"]["schemas"])
        assert "RunReportBatch" in schemas and "RunReport" in schemas
        assert "EmployeeBatchCreate" not in schemas

    async def test_the_public_api_spec_lists_it_too(
        self, client, db, tenant, user, setup
    ):
        api_key = await public_api_service.create_api_key(
            db, tenant.id, user.id, "Sync"
        )
        r = await client.get(
            "/api/v1/openapi.json", headers={"X-API-Key": api_key["key"]}
        )
        assert URL in r.json()["paths"]
        assert "/api/v1/employees" in r.json()["paths"]
        schemas = set(r.json()["components"]["schemas"])
        assert "EmployeeBatchCreate" in schemas
        # Nothing of the routes outside /v1.
        assert "CoverageRead" not in schemas and "AgentRead" not in schemas

    def test_the_route_is_where_the_instruction_sends_the_bot(self):
        assert any(
            getattr(route, "path", None) == URL and "POST" in route.methods
            for route in app.routes
        )


@pytest.fixture
def limits_on():
    """The suite switches the public API limiter off; these turn it on."""
    previous = limiter.enabled
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.enabled = previous
    limiter.reset()


class TestRateLimit:
    def test_the_runs_have_a_limit_of_their_own(self):
        """Reports are free writes: a minute's limit and a day's."""
        assert settings.public_api_runs_rate_limit == "60/minute;5000/day"

    async def test_the_limit_counts_per_key(
        self, client, db, tenant, user, setup, limits_on, monkeypatch
    ):
        # A day's limit well under the minute's: the day bucket is what
        # stops the fourth report.
        monkeypatch.setattr(settings, "public_api_runs_rate_limit", "60/minute;3/day")
        body = [_run(setup["steps"][0])]
        for _ in range(3):
            assert (await _post(client, setup["key"], body)).status_code == 200
        assert (await _post(client, setup["key"], body)).status_code == 429
        other = await _agent(db, tenant, user, "drafting", name="Other")
        raw, _ = await agents_service.issue_run_key(db, tenant.id, other["id"], user.id)
        assert (await _post(client, raw, body)).status_code == 200
        total = sum(r.count for r in await _rows(db, setup))
        assert total == 4

    async def test_failed_keys_are_throttled_never_a_good_one(
        self, client, db, setup, limits_on, monkeypatch
    ):
        """Guessing keys runs into a per-address limit of failures, answered
        429 instead of 401 past it - on the spec as well. A key that
        authenticates always passes: an automation platform's shared
        address must not lock out every tenant's bots behind it."""
        monkeypatch.setattr(public_router, "RUN_KEY_FAILURES", parse("2/minute"))
        body = [_run(setup["steps"][0])]
        # Good keys do not count toward it.
        for _ in range(3):
            assert (await _post(client, setup["key"], body)).status_code == 200
        bad = "hrpr_" + "x" * 43
        assert (await _post(client, bad, body)).status_code == 401
        spec = await client.get("/api/v1/openapi.json", headers={"X-API-Key": bad})
        assert spec.status_code == 401
        refused = await _post(client, bad, body)
        assert refused.status_code == 429
        assert refused.json()["code"] == "too_many_failed_attempts"
        spec = await client.get("/api/v1/openapi.json", headers={"X-API-Key": bad})
        assert spec.status_code == 429
        # The same address, a key that authenticates: through.
        assert (await _post(client, setup["key"], body)).status_code == 200
        spec = await client.get(
            "/api/v1/openapi.json", headers={"X-API-Key": setup["key"]}
        )
        assert spec.status_code == 200
        assert sum(r.count for r in await _rows(db, setup)) == 4

    async def test_a_lost_counter_warns_once_without_a_traceback(
        self, client, setup, limits_on, monkeypatch, caplog
    ):
        """Redis away: failures go uncounted (nothing is refused) and the
        log says so once, not with a traceback per failed key."""

        class Down:
            def hit(self, *args):
                raise ConnectionError("redis is down")

            test = hit

        monkeypatch.setattr(limiter, "_limiter", Down())
        monkeypatch.setattr(public_router, "_counter_warned_at", None)
        bad = "hrpr_" + "x" * 43
        with caplog.at_level("WARNING", logger=public_router.logger.name):
            for _ in range(3):
                r = await _post(client, bad, [_run(setup["steps"][0])])
                assert r.status_code == 401
        warned = [r for r in caplog.records if r.name == public_router.logger.name]
        assert len(warned) == 1
        assert warned[0].exc_info is None

    @pytest.mark.parametrize(
        ("one", "two", "same"),
        [
            ("203.0.113.7", "203.0.113.7", True),
            ("203.0.113.7", "203.0.113.8", False),
            # One /64 is one client: a host picks any address inside it.
            ("2001:db8:1:2:aaaa::1", "2001:db8:1:2:ffff::9", True),
            ("2001:db8:1:2::1", "2001:db8:1:3::1", False),
            # A dual-stack proxy hands IPv4 clients over as ::ffff:a.b.c.d:
            # each is still its own client, not one shared ::/64.
            ("::ffff:203.0.113.7", "203.0.113.7", True),
            ("::ffff:203.0.113.7", "::ffff:203.0.113.8", False),
        ],
    )
    def test_the_failure_bucket_of_an_address(self, one, two, same):
        assert (
            public_router._address_bucket(one) == public_router._address_bucket(two)
        ) is same

    def test_the_failure_bucket_of_no_address(self):
        assert public_router._address_bucket(None) == "unknown"
        assert public_router._address_bucket("not-an-ip") == "not-an-ip"
        assert public_router._address_bucket("2001:db8::1") == "2001:db8::/64"

    def test_the_bucket_never_holds_the_key(self):
        """The limiter's counters live in Redis under the bucket name."""
        one, two = "hrpr_" + "a" * 43, "hrpr_" + "b" * 43
        first = _get_api_key_for_rate_limit(bare_request({"X-API-Key": one}))
        assert one not in first and one[5:20] not in first
        assert first != _get_api_key_for_rate_limit(bare_request({"X-API-Key": two}))
