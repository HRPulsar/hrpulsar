"""HRP-1364: the key of the skill library - who issues and revokes it, what it
opens under ``/api/v1/skills`` and that it opens nothing else."""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.config import settings
from app.core.email_templates import frontend_url
from app.modules.ai_workforce import service as agents_service
from app.modules.auth.models import User, user_roles
from app.modules.bot_skills import service as skills_service
from app.modules.public_api import router as public_router
from app.modules.public_api import service
from app.modules.public_api.models import APIKey
from app.modules.public_api.router import limiter
from limits import parse
from sqlalchemy import delete, select

from tests.unit.test_bot_skills_router import _process, _said, _skill
from tests.unit.test_coverage_matching import _agent
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_coverage_tenant_isolation import _other_tenant
from tests.unit.test_work_containers import _user_with_role

seeded = _seeded

KEYS = "/api/settings/api-keys"
URL = "/api/v1/skills"
SPEC = "/api/v1/openapi.json"
INVALID = (401, "invalid_api_key")
NOT_FOUND = (404, "bot_skill_not_found")


@pytest.fixture
async def made(db, tenant, user) -> tuple[APIKey, str]:
    return await service.create_library_key(db, tenant.id, user.id, "Library")


@pytest.fixture
def key(made) -> dict[str, str]:
    return {"X-API-Key": made[1]}


@pytest.fixture
def limits_on():
    """The suite switches the public API limiter off; these turn it on."""
    previous = limiter.enabled
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.enabled = previous
    limiter.reset()


def _reads(skill_id) -> list[str]:
    base = f"{URL}/{skill_id}"
    return [
        base,
        f"{base}/skill.md",
        f"{base}/versions",
        f"{base}/versions/1",
        f"{base}/versions/1/skill.md",
    ]


async def _names(client, key, **params) -> list[str]:
    r = await client.get(URL, headers=key, params=params)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == len(r.json()["items"])
    return [item["name"] for item in r.json()["items"]]


class TestTheKeysPage:
    async def test_create_list_revoke(self, auth_client, client, db, tenant):
        r = await auth_client.post(KEYS, json={"name": "  Cursor  "})
        assert r.status_code == 201, r.text
        created = r.json()
        raw = created.pop("key")
        assert raw.startswith("hrps_") and len(raw) == 48
        assert set(created) == {
            "id",
            "name",
            "prefix",
            "scope",
            "is_active",
            "created_at",
            "last_used_at",
        }
        assert (created["name"], created["scope"]) == ("Cursor", "skills:read")
        # Exactly 10: the bcrypt lookup of ``hrp_`` keys goes by the first 8.
        assert created["prefix"] == raw[:10]
        row = await db.get(APIKey, uuid.UUID(created["id"]))
        assert row.key_hash == hashlib.sha256(raw.encode()).hexdigest()

        page = await auth_client.get(KEYS)
        assert page.status_code == 200
        assert page.json() == {
            "items": [created],
            "api_url": f"{frontend_url()}/api/v1",
            "mcp_url": public_router.mcp_url(),
            "visible_skills": 0,
        }
        assert raw not in page.text and row.key_hash not in page.text

        header = {"X-API-Key": raw}
        assert (await client.get(URL, headers=header)).status_code == 200
        for _ in range(2):  # again is no error
            r = await auth_client.post(f"{KEYS}/{created['id']}/revoke")
            assert r.status_code == 204
        assert _said(await client.get(URL, headers=header)) == INVALID
        [item] = (await auth_client.get(KEYS)).json()["items"]
        assert item["is_active"] is False and item["last_used_at"] is not None

    @pytest.mark.parametrize("name", ["", "   ", "x" * 256, None, "a\x00b"])
    async def test_the_name_is_checked(self, auth_client, db, tenant, name):
        assert (await auth_client.post(KEYS, json={"name": name})).status_code == 422
        assert not await service.list_keys(db, tenant.id)

    async def test_the_longest_name(self, auth_client):
        r = await auth_client.post(KEYS, json={"name": "x" * 255})
        assert r.status_code == 201

    async def test_a_key_of_another_tenant_or_of_nobody(self, auth_client, db):
        other = await _other_tenant(db)
        other_user, _ = await _user_with_role(db, other, "admin")
        foreign, raw = await service.create_library_key(
            db, other.id, other_user.id, "Theirs"
        )
        for key_id in (foreign.id, uuid.uuid4()):
            r = await auth_client.post(f"{KEYS}/{key_id}/revoke")
            assert _said(r) == (404, "api_key_not_found")
        assert await service.authenticate_library_key(db, raw) is not None
        assert (await auth_client.get(KEYS)).json()["items"] == []

    async def test_a_full_key_is_listed_and_revoked_here(
        self, auth_client, client, db, tenant, user
    ):
        full = await service.create_api_key(db, tenant.id, user.id, "Sync")
        [item] = (await auth_client.get(KEYS)).json()["items"]
        assert (item["id"], item["scope"]) == (str(full["id"]), "full")
        await service.create_library_key(db, tenant.id, user.id, "Library")
        old = (await auth_client.get("/api/api-keys")).json()
        assert [k["id"] for k in old] == [str(full["id"])]
        r = await auth_client.post(f"{KEYS}/{full['id']}/revoke")
        assert r.status_code == 204
        r = await client.get("/api/v1/divisions", headers={"X-API-Key": full["key"]})
        assert _said(r) == INVALID

    async def test_admin_only(self, client, db, tenant, made):
        for code in ("hr", "manager", "recruiter", "hiring_manager", "employee"):
            _, token = await _user_with_role(db, tenant, code)
            headers = {"Authorization": f"Bearer {token}"}
            for method, url, body in (
                ("GET", KEYS, None),
                ("POST", KEYS, {"name": "Mine"}),
                ("POST", f"{KEYS}/{made[0].id}/revoke", None),
            ):
                r = await client.request(method, url, headers=headers, json=body)
                assert _said(r) == (403, "auth_insufficient_permissions"), (code, url)
        # A key is no way in either.
        r = await client.get(KEYS, headers={"X-API-Key": made[1]})
        assert r.status_code == 401
        assert [k.id for k in await service.list_keys(db, tenant.id)] == [made[0].id]
        assert made[0].is_active

    async def test_visible_skills_counts_what_the_key_reads(
        self, auth_client, client, db, tenant, key
    ):
        await _skill(db, tenant, "closed")
        gone = await _skill(db, tenant, "gone", visibility="company")
        await skills_service.delete_skill(db, tenant.id, gone.id)
        assert (await auth_client.get(KEYS)).json()["visible_skills"] == 0
        assert await _names(client, key) == []
        await _skill(db, tenant, "open", visibility="company")
        await _skill(db, tenant, "open-2", visibility="company")
        assert (await auth_client.get(KEYS)).json()["visible_skills"] == 2


class TestWhatOpensTheLibrary:
    async def test_only_a_living_library_key(
        self, client, db, tenant, user, seeded, made
    ):
        skill = await _skill(db, tenant, "open", visibility="company")
        full = await service.create_api_key(db, tenant.id, user.id, "Sync")
        bot = await _agent(db, tenant, user, "extraction", name="Alpha")
        run_key, _ = await agents_service.issue_run_key(
            db, tenant.id, bot["id"], user.id
        )
        revoked, revoked_raw = await service.create_library_key(
            db, tenant.id, user.id, "Old"
        )
        await service.revoke_key(db, tenant.id, revoked.id)
        refused = [
            {},
            {"X-API-Key": ""},
            *(
                {"X-API-Key": raw}
                for raw in (
                    "hrps_" + "x" * 43,
                    "nonsense",
                    revoked_raw,
                    run_key,
                    full["key"],
                )
            ),
        ]
        for url in (URL, *_reads(skill.id)):
            for headers in refused:
                r = await client.get(url, headers=headers)
                assert _said(r) == INVALID, (url, headers)
            r = await client.get(url, headers={"X-API-Key": made[1]})
            assert r.status_code == 200, (url, r.text)

    async def test_the_scope_is_asked_and_not_only_the_hash(
        self, db, tenant, user, made
    ):
        row, raw = made
        row.scope = "full"
        await db.commit()
        assert await service.authenticate_library_key(db, raw) is None
        full = await service.create_api_key(db, tenant.id, user.id, "Sync")
        assert await service.authenticate_api_key(db, full["key"]) is not None
        (await db.get(APIKey, full["id"])).scope = "skills:read"
        await db.commit()
        assert await service.authenticate_api_key(db, full["key"]) is None

    async def test_it_opens_nothing_else(self, client, key):
        item = {"title": "Lead"}
        some = str(uuid.uuid4())
        asked = [
            ("GET", "/employees", None),
            ("GET", "/divisions", None),
            ("GET", "/specializations", None),
            ("GET", "/grades", None),
            ("GET", "/dictionaries/grade", None),
            (
                "POST",
                "/employees:batch",
                {
                    "items": [
                        {
                            "email": "a@b.co",
                            "first_name": "A",
                            "last_name": "B",
                            "hire_date": "2026-01-01",
                        }
                    ]
                },
            ),
            ("PATCH", "/employees:batch", {"items": [{"id": some}]}),
            ("POST", "/divisions:batch", {"items": [{"name": "Ops"}]}),
            ("POST", "/specializations:batch", {"items": [item]}),
            ("POST", "/grades:batch", {"items": [item]}),
            (
                "POST",
                "/assessments:batch",
                {"employee_ids": [some], "type_code": "self"},
            ),
            ("POST", "/exams:batch", {"mass_exam_id": some}),
        ]
        for method, path, body in asked:
            r = await client.request(method, f"/api/v1{path}", headers=key, json=body)
            assert _said(r) == INVALID, (method, path)
        r = await client.post(
            "/api/v1/runs",
            headers=key,
            json={"runs": [{"step_id": some, "status": "done"}]},
        )
        assert _said(r) == (401, "invalid_run_key")

    async def test_there_is_no_way_to_delete(self, client, db, tenant, key):
        skill = await _skill(db, tenant, "open", visibility="company")
        for path in (f"{URL}/{skill.id}", f"{URL}/{skill.id}/versions/1"):
            for headers in (key, {}):
                assert (await client.delete(path, headers=headers)).status_code == 405
        assert await _names(client, key) == ["open"]

    async def test_the_specification_lists_what_the_key_opens(
        self, client, db, tenant, user, key
    ):
        spec = (await client.get(SPEC, headers=key)).json()
        assert set(spec["paths"]) == {
            URL,
            *(
                f"{URL}/{{skill_id}}{rest}"
                for rest in (
                    "",
                    "/skill.md",
                    "/versions",
                    "/versions/{version}",
                    "/versions/{version}/skill.md",
                )
            ),
        }
        assert {m for ops in spec["paths"].values() for m in ops} == {"get"}
        for path, ops in spec["paths"].items():
            [header] = [p for p in ops["get"]["parameters"] if p["in"] == "header"]
            assert header["name"].lower() == "x-api-key", path
            assert header["required"] is True, path
            assert header["schema"] == {"type": "string"}, path
        assert "the `/v1/skills` endpoints together" in spec["info"]["description"]
        assert "EmployeeBatchCreate" not in spec["components"]["schemas"]
        assert "batch" not in spec["info"]["description"].lower()

        full = await service.create_api_key(db, tenant.id, user.id, "Sync")
        spec = (await client.get(SPEC, headers={"X-API-Key": full["key"]})).json()
        assert {"/api/v1/employees", "/api/v1/runs", SPEC} <= set(spec["paths"])
        assert not [path for path in spec["paths"] if path.startswith(URL)]

        for bad in ("hrps_" + "x" * 43, "hrps_"):
            r = await client.get(SPEC, headers={"X-API-Key": bad})
            assert _said(r) == INVALID


class TestTheLifeOfAKey:
    async def test_the_creator_lost_the_role(self, client, db, user, key):
        await db.execute(delete(user_roles).where(user_roles.c.user_id == user.id))
        await db.commit()
        assert await _names(client, key) == []

    async def test_the_creators_account_is_deleted(self, client, db, tenant, key):
        # A trigger lets only a sandbox's users be deleted.
        tenant.is_demo = True
        admin, _ = await _user_with_role(db, tenant, "admin")
        _, raw = await service.create_library_key(db, tenant.id, admin.id, "Theirs")
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()
        assert _said(await client.get(URL, headers={"X-API-Key": raw})) == INVALID
        assert await _names(client, key) == []

    async def test_a_demo_sandbox_has_one_until_it_is_purged(
        self, auth_client, client, db, tenant
    ):
        tenant.is_demo = True
        await db.commit()
        created = (await auth_client.post(KEYS, json={"name": "Try"})).json()
        header = {"X-API-Key": created["key"]}
        assert await _names(client, header) == []
        await db.delete(tenant)  # what the purge does
        await db.commit()
        assert _said(await client.get(URL, headers=header)) == INVALID

    async def test_last_used_is_written_once_per_window(self, client, db, made, key):
        row, _ = made
        seen = []
        for ago in (None, timedelta(minutes=1), timedelta(minutes=6)):
            if ago is not None:
                row.last_used_at = datetime.now(UTC) - ago
                await db.commit()
            before = row.last_used_at
            assert await _names(client, key) == []
            await db.refresh(row)
            seen.append(row.last_used_at != before)
        assert seen == [True, False, True]

    async def test_neither_the_value_nor_the_hash_is_logged(
        self, auth_client, client, caplog
    ):
        with caplog.at_level(logging.DEBUG, logger="app"):
            raw = (await auth_client.post(KEYS, json={"name": "K"})).json()["key"]
            await client.get(URL, headers={"X-API-Key": raw})
            await client.get(URL, headers={"X-API-Key": raw + "x"})
        assert raw not in caplog.text
        assert hashlib.sha256(raw.encode()).hexdigest() not in caplog.text


class TestWhatAKeyReads:
    async def test_the_card_the_versions_and_the_files(
        self, client, db, tenant, user, key
    ):
        process, step = await _process(db, tenant)
        skill = await _skill(
            db,
            tenant,
            "pull",
            bodies=("One", "Two"),
            visibility="company",
            owner_id=user.id,
            process_id=process.id,
            step_id=step.id,
        )
        card = (await client.get(f"{URL}/{skill.id}", headers=key)).json()
        version_at = card.pop("current_version_at")
        assert card == {
            "id": str(skill.id),
            "name": "pull",
            "title": "Pull",
            "source": "upload",
            "process_id": str(process.id),
            "process_title": "Release",
            "step_id": str(step.id),
            "step_title": "Fetch requests",
            "step_position": 3,
            "current_version": 2,
        }
        listed = (await client.get(URL, headers=key)).json()
        assert listed == {
            "items": [{**card, "current_version_at": version_at}],
            "total": 1,
        }
        versions = (await client.get(f"{URL}/{skill.id}/versions", headers=key)).json()
        assert [v["version"] for v in versions] == [2, 1]
        # No author: that is a name of an employee.
        assert set(versions[0]) == {"version", "created_at", "source"}
        first = await client.get(f"{URL}/{skill.id}/versions/1", headers=key)
        assert first.json() == {**versions[1], "body": "One"}
        for path, text in (("skill.md", "Two"), ("versions/1/skill.md", "One")):
            r = await client.get(f"{URL}/{skill.id}/{path}", headers=key)
            assert (r.status_code, r.text) == (200, text)
            assert r.headers["content-type"] == "text/markdown; charset=utf-8"
            assert r.headers["content-disposition"] == 'attachment; filename="SKILL.md"'
        for path in ("versions/3", "versions/3/skill.md"):
            r = await client.get(f"{URL}/{skill.id}/{path}", headers=key)
            assert _said(r) == NOT_FOUND

    async def test_the_text_is_the_one_download_gives(
        self, client, auth_client, db, tenant, key, monkeypatch
    ):
        process, step = await _process(db, tenant)
        skill = await _skill(db, tenant, "pull", visibility="company", step_id=step.id)

        async def handed_out(db, tenant_id, step_id, body):
            return f"{body}+{tenant_id}+{step_id}"

        monkeypatch.setattr(skills_service, "handed_out", handed_out)
        for path in ("skill.md", "versions/1/skill.md"):
            theirs = await client.get(f"{URL}/{skill.id}/{path}", headers=key)
            ours = await auth_client.get(f"/api/bot-skills/{skill.id}/{path}")
            assert theirs.text == ours.text == f"Do it.+{tenant.id}+{step.id}"
        r = await client.get(f"{URL}/{skill.id}/versions/1", headers=key)
        assert r.json()["body"] == ours.text

    async def test_a_restricted_a_deleted_and_a_foreign_skill(
        self, client, db, tenant, user, key
    ):
        other = await _other_tenant(db)
        hidden = [
            # The key's creator owns it: the key is not its creator.
            await _skill(db, tenant, "restricted", owner_id=user.id),
            await _skill(db, tenant, "deleted", visibility="company"),
            await _skill(db, other, "foreign", visibility="company"),
        ]
        await skills_service.delete_skill(db, tenant.id, hidden[1].id)
        await _skill(db, tenant, "open", visibility="company")
        assert await _names(client, key) == ["open"]
        for skill_id in (*(skill.id for skill in hidden), uuid.uuid4()):
            for url in _reads(skill_id):
                assert _said(await client.get(url, headers=key)) == NOT_FOUND, url

    async def test_a_process_not_open_to_the_company_stays_unnamed(
        self, client, db, tenant, user, key
    ):
        process, step = await _process(
            db, tenant, visibility="restricted", owner_id=user.id
        )
        skill = await _skill(
            db,
            tenant,
            "pull",
            visibility="company",
            process_id=process.id,
            step_id=step.id,
        )
        r = await client.get(URL, headers=key)
        card = (await client.get(f"{URL}/{skill.id}", headers=key)).json()
        assert r.json()["items"] == [card]
        fields = [f for f in card if f.startswith(("process_", "step_"))]
        assert len(fields) == 5 and {card[f] for f in fields} == {None}
        finds = ({"q": "release"}, {"q": "fetch"}, {"process_id": str(process.id)})
        for params in finds:
            assert await _names(client, key, **params) == []
        process.visibility = "company"
        await db.commit()
        for params in finds:
            assert await _names(client, key, **params) == ["pull"]

    async def test_a_title_taken_from_the_step_outlives_the_closed_process(
        self, client, db, tenant, user, key
    ):
        """Coverage names a skill after its step; the skill is open by its own
        access, and closing the process does not close it."""
        process, step = await _process(
            db, tenant, visibility="restricted", owner_id=user.id
        )
        await _skill(
            db,
            tenant,
            "pull",
            visibility="company",
            process_id=process.id,
            step_id=step.id,
            title=step.title,
        )
        r = await client.get(URL, headers=key, params={"q": step.title})
        [card] = r.json()["items"]
        assert (card["title"], card["step_title"]) == (step.title, None)

    async def test_filters_and_pages(self, client, db, tenant, key):
        for name, source in (("a", "upload"), ("b", "coverage"), ("c_d", "upload")):
            await _skill(db, tenant, name, visibility="company", source=source)
        assert await _names(client, key, source="coverage") == ["b"]
        assert await _names(client, key, q="_") == ["c_d"]
        whole = await _names(client, key)
        assert sorted(whole) == ["a", "b", "c_d"]
        pages = [
            (await client.get(URL, headers=key, params={"skip": n, "limit": 1})).json()
            for n in range(4)
        ]
        assert [p["total"] for p in pages] == [3] * 4
        assert [i["name"] for p in pages for i in p["items"]] == whole
        assert await _names(client, key, q="a\nb") == []
        r = await client.get(URL, headers=key, params={"skip": 2**31 - 1})
        assert (r.status_code, r.json()) == (200, {"items": [], "total": 3})
        for params in (
            {"limit": 101},
            {"limit": 0},
            {"skip": -1},
            {"skip": 2**31},
            {"skip": 10**20},
            {"source": "x"},
            {"q": "a\x00"},
        ):
            r = await client.get(URL, headers=key, params=params)
            assert r.status_code == 422, params


class TestLimits:
    async def test_sixty_a_minute_per_key_over_all_the_endpoints(
        self, client, db, tenant, user, key, limits_on
    ):
        assert settings.public_api_rate_limit == "60/minute"
        skill = await _skill(db, tenant, "open", visibility="company")
        urls = (URL, *_reads(skill.id))
        for n in range(60):
            r = await client.get(urls[n % len(urls)], headers=key)
            assert r.status_code == 200, n
        for url in urls:
            assert (await client.get(url, headers=key)).status_code == 429
        _, raw = await service.create_library_key(db, tenant.id, user.id, "Other")
        assert (await client.get(URL, headers={"X-API-Key": raw})).status_code == 200

    async def test_guessing_is_refused_never_a_good_key(
        self, client, key, limits_on, monkeypatch
    ):
        monkeypatch.setattr(public_router, "RUN_KEY_FAILURES", parse("2/minute"))
        bad = {"X-API-Key": "hrps_" + "x" * 43}
        # A call without a key guesses nothing and is not counted.
        for _ in range(3):
            assert _said(await client.get(URL)) == INVALID
        assert _said(await client.get(URL, headers=bad)) == INVALID
        assert _said(await client.get(SPEC, headers=bad)) == INVALID
        for url in (URL, SPEC):
            r = await client.get(url, headers=bad)
            assert _said(r) == (429, "too_many_failed_attempts")
            assert (await client.get(url, headers=key)).status_code == 200


async def test_the_table_takes_the_hash_not_the_value(db, tenant, made):
    row, raw = made
    stored = (
        await db.execute(select(APIKey.__table__).where(APIKey.id == row.id))
    ).one()
    assert raw not in [str(value) for value in stored]
