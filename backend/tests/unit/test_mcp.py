"""HRP-1365: ``POST /api/mcp`` - the skill library for an assistant, in both
eras of the protocol."""

from __future__ import annotations

import asyncio
import base64
import json
import uuid

import pytest
from app.config import settings
from app.core.email_templates import frontend_url
from app.main import app
from app.modules.ai_workforce import service as agents_service
from app.modules.bot_skills import service as skills_service
from app.modules.public_api import mcp, service
from app.modules.public_api import router as public_router
from limits import parse

from tests.unit.test_bot_skills_router import _process, _said, _skill
from tests.unit.test_coverage_matching import _agent
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_coverage_tenant_isolation import _other_tenant
from tests.unit.test_public_api_skills import INVALID, limits_on, made
from tests.unit.test_public_api_skills import key as _key

seeded, key = _seeded, _key
__all__ = ["limits_on", "made"]

URL = "/api/mcp"
MODERN = "2026-07-28"
LEGACY = ("2025-03-26", "2025-06-18", "2025-11-25")
ALL = {MODERN, *LEGACY}
VERSION = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
SERVER = "io.modelcontextprotocol/serverInfo"
META = {VERSION: MODERN, CAPABILITIES: {}}
TOOLS = ["list_skills", "search_skills", "get_skill", "get_skill_version"]


async def _post(client, headers, method, params=None, **extra):
    message = {"jsonrpc": "2.0", "id": 7, "method": method}
    if params is not None:
        message["params"] = params
    return await client.post(URL, headers=headers, json={**message, **extra})


async def _modern(client, key, method, params=None, *, meta=META, headers=None):
    """A request of the new era, its headers saying what its body says; a
    header given as None is left out."""
    params = {**(params or {}), "_meta": meta}
    said = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        said["Mcp-Name"] = params["name"]
    said = {k: v for k, v in {**said, **(headers or {})}.items() if v is not None}
    return await _post(client, {**key, **said}, method, params)


def _error(response) -> tuple[int, int]:
    body = response.json()
    assert body["jsonrpc"] == "2.0" and "result" not in body
    assert body["error"]["message"]
    return response.status_code, body["error"]["code"]


def _result(response) -> dict:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    body = response.json()
    assert set(body) == {"jsonrpc", "id", "result"}, body
    assert (body["jsonrpc"], body["id"]) == ("2.0", 7)
    return body["result"]


async def _call(client, key, tool, **arguments) -> dict:
    r = await _post(client, key, "tools/call", {"name": tool, "arguments": arguments})
    return _result(r)


async def _refused(client, key, tool, **arguments) -> str:
    result = await _call(client, key, tool, **arguments)
    assert set(result) == {"content", "isError"} and result["isError"] is True
    [content] = result["content"]
    assert content["type"] == "text"
    return content["text"]


async def _found(client, key, tool="list_skills", **arguments) -> list[str]:
    result = await _call(client, key, tool, **arguments)
    assert result["isError"] is False
    return [skill["name"] for skill in result["structuredContent"]["skills"]]


class TestTheDoor:
    async def test_only_a_living_library_key(
        self, client, db, tenant, user, seeded, made
    ):
        full = await service.create_api_key(db, tenant.id, user.id, "Sync")
        bot = await _agent(db, tenant, user, "extraction", name="Alpha")
        run_key, _ = await agents_service.issue_run_key(
            db, tenant.id, bot["id"], user.id
        )
        revoked, old = await service.create_library_key(db, tenant.id, user.id, "Old")
        await service.revoke_key(db, tenant.id, revoked.id)
        assert full["key"].startswith("hrp_") and run_key.startswith("hrpr_")
        bad = ("hrps_" + "x" * 43, "nonsense", old, run_key, full["key"])
        for headers in (
            {},
            {"X-API-Key": ""},
            {"Authorization": "Bearer"},
            {"Authorization": f"Basic {made[1]}"},
            {"Authorization": made[1]},
            *({"X-API-Key": raw} for raw in bad),
            *({"Authorization": f"Bearer {raw}"} for raw in bad),
        ):
            r = await _post(client, headers, "ping")
            assert _said(r) == INVALID, headers
            assert r.headers["www-authenticate"] == "Bearer"

    async def test_either_header_carries_the_key(self, client, made):
        for headers in (
            {"X-API-Key": made[1]},
            {"Authorization": f"Bearer {made[1]}"},
            {"Authorization": f"bearer {made[1]}"},
            {"X-API-Key": "", "Authorization": f"Bearer {made[1]}"},
        ):
            assert _result(await _post(client, headers, "ping")) == {}, headers

    async def test_the_skills_api_takes_its_own_header_only(self, client, made):
        r = await client.get(
            "/api/v1/skills", headers={"Authorization": f"Bearer {made[1]}"}
        )
        assert _said(r) == INVALID

    async def test_guessing_is_refused_never_a_good_key(
        self, client, key, limits_on, monkeypatch
    ):
        monkeypatch.setattr(public_router, "RUN_KEY_FAILURES", parse("2/minute"))
        bad = {"Authorization": "Bearer hrps_" + "x" * 43}
        for _ in range(3):  # no key guesses nothing
            assert _said(await _post(client, {}, "ping")) == INVALID
        for _ in range(2):
            assert _said(await _post(client, bad, "ping")) == INVALID
        r = await _post(client, bad, "ping")
        assert _said(r) == (429, "too_many_failed_attempts")
        assert _result(await _post(client, key, "ping")) == {}

    async def test_sixty_a_minute_whatever_the_header_and_the_way(
        self, client, db, tenant, user, made, limits_on
    ):
        assert settings.public_api_rate_limit == "60/minute"
        own, bearer = {"X-API-Key": made[1]}, {"Authorization": f"Bearer {made[1]}"}
        for _ in range(20):
            assert (await _post(client, own, "ping")).status_code == 200
            assert (await _post(client, bearer, "ping")).status_code == 200
            r = await client.get("/api/v1/skills", headers=own)
            assert r.status_code == 200
        for headers in (own, bearer):
            assert (await _post(client, headers, "ping")).status_code == 429
        assert (await client.get("/api/v1/skills", headers=own)).status_code == 429
        _, other = await service.create_library_key(db, tenant.id, user.id, "Other")
        r = await _post(client, {"Authorization": f"Bearer {other}"}, "ping")
        assert r.status_code == 200

    async def test_the_origin(self, client, key, monkeypatch):
        monkeypatch.setattr(settings, "frontend_url", "https://hr.example.com/app/")
        monkeypatch.setattr(
            settings, "cors_origins", "http://localhost:3100, https://b.example.com/"
        )
        for origin in (
            "https://hr.example.com",
            "http://localhost:3100",
            "https://b.example.com",
        ):
            r = await _post(client, {**key, "Origin": origin}, "ping")
            assert _result(r) == {}, origin
        for origin in (
            "https://evil.example.com",
            "http://hr.example.com",
            "https://hr.example.com.evil.com",
            "null",
            "",
        ):
            r = await _post(client, {**key, "Origin": origin}, "ping")
            assert _error(r) == (403, -32600), origin
            assert "id" not in r.json()
        assert _result(await _post(client, key, "ping")) == {}

    async def test_another_site_guesses_no_keys(
        self, client, key, limits_on, monkeypatch
    ):
        """Refused before its key is looked at: whatever it carries, and at no
        cost to the address's count of failures."""
        monkeypatch.setattr(public_router, "RUN_KEY_FAILURES", parse("1/minute"))
        bad = {"Authorization": "Bearer hrps_" + "x" * 43}
        for headers in ({}, bad, bad, key):
            r = await _post(client, {**headers, "Origin": "https://evil.com"}, "ping")
            assert _error(r) == (403, -32600)
        assert _said(await _post(client, bad, "ping")) == INVALID

    async def test_an_empty_list_of_origins_lets_no_empty_one_in(
        self, client, key, monkeypatch
    ):
        monkeypatch.setattr(settings, "cors_origins", "")
        r = await _post(client, {**key, "Origin": ""}, "ping")
        assert _error(r) == (403, -32600)

    async def test_nothing_but_post(self, client, key):
        for method in ("GET", "DELETE"):
            for headers in (key, {}):
                r = await client.request(method, URL, headers=headers)
                assert r.status_code == 405

    @pytest.mark.parametrize(
        ("mode", "path"), [("saas", "/mcp"), ("onprem", "/api/mcp")]
    )
    async def test_the_address_is_the_one_the_keys_page_shows(
        self, monkeypatch, mode, path
    ):
        # /mcp is a route of our proxy; behind another one only /api/mcp is sure.
        monkeypatch.setattr(settings, "deployment_mode", mode)
        assert public_router.mcp_url() == frontend_url() + path
        assert URL in {getattr(route, "path", None) for route in app.routes}
        assert URL not in app.openapi()["paths"]


def _ping(size: int) -> bytes:
    """A good request of exactly ``size`` bytes."""
    empty = b'{"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {"a": ""}}'
    return empty[:-3] + b"x" * (size - len(empty)) + empty[-3:]


class TestTheBody:
    async def test_a_megabyte_is_the_most(self, client, key):
        """By ``Content-Length``, and by what arrives when it is not said."""

        async def chunks(body):
            for at in range(0, len(body), 100_000):
                yield body[at : at + 100_000]

        for size, fits in ((2**20, True), (2**20 + 1, False)):
            body = _ping(size)
            assert len(body) == size
            for sent in (body, chunks(body)):
                r = await client.post(URL, headers=key, content=sent)
                said = {k.lower() for k in r.request.headers}
                assert ("content-length" in said) is (sent is body)
                if fits:
                    assert _result(r) == {}
                else:
                    assert _error(r) == (413, -32600)
                    assert "id" not in r.json()

    async def test_no_more_is_read_than_is_refused(self, client, key):
        taken = []

        async def endless():
            while True:
                taken.append(1)
                yield b" " * 2**19

        r = await client.post(URL, headers=key, content=endless())
        assert _error(r) == (413, -32600) and len(taken) == 3
        r = await client.post(
            URL, headers={**key, "Content-Length": str(2**20 + 1)}, content=endless()
        )
        assert _error(r) == (413, -32600) and len(taken) == 3

    async def test_a_body_that_does_not_arrive(self, client, key, monkeypatch):
        monkeypatch.setattr(mcp, "BODY_SECONDS", 0.05)

        async def stuck():
            yield b"{"
            await asyncio.sleep(60)

        r = await client.post(URL, headers=key, content=stuck())
        assert _error(r) == (408, -32600)
        assert _said(await client.post(URL, content=stuck())) == INVALID

    @pytest.mark.parametrize("known", [True, False])
    async def test_a_client_that_leaves_is_no_error(self, client, key, known):
        """httpx cannot hang up, so the app is called as uvicorn calls it."""
        headers = [(k.lower().encode(), v.encode()) for k, v in key.items()]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": URL,
            "raw_path": URL.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"content-length", b"100"), *(headers if known else [])],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
        }
        messages = [{"type": "http.request", "body": b"{", "more_body": True}]
        sent = []

        async def receive():
            return messages.pop() if messages else {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        await app(scope, receive, send)
        assert [m["status"] for m in sent if "status" in m] == [400 if known else 401]

    async def test_a_wrong_key_is_told_so_whatever_it_sends(self, client):
        body = b" " * (2**20 + 1)
        for headers in ({}, {"X-API-Key": "hrps_" + "x" * 43}):
            r = await client.post(URL, headers=headers, content=body)
            assert _said(r) == INVALID

    async def test_the_database_is_not_asked_before_the_body_is_here(
        self, client, key, monkeypatch
    ):
        order = []
        authenticate = service.authenticate_library_key

        async def watched(db, raw):
            order.append("key")
            return await authenticate(db, raw)

        async def slow():
            body = _ping(100)
            for part in (body[:50], body[50:]):
                await asyncio.sleep(0)
                order.append("body")
                yield part

        monkeypatch.setattr(service, "authenticate_library_key", watched)
        assert _result(await client.post(URL, headers=key, content=slow())) == {}
        assert order == ["body", "body", "key"]


class TestTheMessage:
    async def test_a_notification_is_accepted_before_anything_else(self, client, key):
        for headers, params in (
            ({}, None),
            ({"MCP-Protocol-Version": MODERN}, {}),
            ({"MCP-Protocol-Version": "1900-01-01"}, {"_meta": {VERSION: "x"}}),
        ):
            message = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            if params is not None:
                message["params"] = params
            r = await client.post(URL, headers={**key, **headers}, json=message)
            assert (r.status_code, r.content) == (202, b"")

    @pytest.mark.parametrize(
        "body",
        [
            b"",
            b"{",
            b"\xff\xfe\xfd",
            b'{"jsonrpc": "2.0", "id": NaN, "method": "ping"}',
            # Python reads a lone surrogate and can then neither ask nor answer.
            b'{"jsonrpc": "2.0", "id": 1, "method": "\\ud800"}',
            b'{"jsonrpc": "2.0", "id": "\\ud800", "method": "ping"}',
            b"[" * 200_000,
            b'{"id": ' + b"1" * 5000 + b"}",
        ],
    )
    async def test_not_json(self, client, key, body):
        r = await client.post(URL, headers=key, content=body)
        assert _error(r) == (400, -32700)
        assert "id" not in r.json()

    @pytest.mark.parametrize(
        "message",
        [
            [],
            [{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
            None,
            "ping",
            {},
            {"id": 1, "method": "ping"},
            {"jsonrpc": "1.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 1},
            {"jsonrpc": "2.0", "id": 1, "method": 5},
            {"jsonrpc": "2.0", "id": 1, "result": {}},
            {"jsonrpc": "2.0", "id": None, "method": "ping"},
            {"jsonrpc": "2.0", "id": True, "method": "ping"},
            {"jsonrpc": "2.0", "id": {}, "method": "ping"},
            {"jsonrpc": "2.0", "id": 1.5, "method": "ping"},
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]},
            {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": None},
        ],
    )
    async def test_not_one_json_rpc_message(self, client, key, message):
        r = await client.post(URL, headers=key, content=json.dumps(message))
        assert _error(r) == (400, -32600)
        sent = message.get("id") if isinstance(message, dict) else None
        assert r.json().get("id") == (1 if type(sent) is int else None)

    @pytest.mark.parametrize("message_id", [0, "", "a-1", -5])
    async def test_the_id_comes_back_as_it_was(self, client, key, message_id):
        for method in ("ping", "nope"):
            r = await _post(client, key, method, id=message_id)
            assert r.json()["id"] == message_id and "id" in r.json()

    async def test_the_content_type_is_not_asked(self, client, key):
        r = await client.post(
            URL,
            headers={**key, "Content-Type": "text/plain"},
            content=b'{"jsonrpc": "2.0", "id": 7, "method": "ping"}',
        )
        assert _result(r) == {}


class TestTheLegacyEra:
    async def test_the_handshake(self, client, key):
        for asked, answered in (
            *((version, version) for version in LEGACY),
            ("2024-11-05", "2025-11-25"),
            (MODERN, "2025-11-25"),
            (None, "2025-11-25"),
            ([], "2025-11-25"),
        ):
            r = await _post(client, key, "initialize", {"protocolVersion": asked})
            result = _result(r)
            assert result == {
                "protocolVersion": answered,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": settings.brand_name,
                    "version": settings.version,
                },
                "instructions": mcp.INSTRUCTIONS,
            }
            assert "mcp-session-id" not in r.headers

    async def test_who_is_legacy(self, client, key):
        """No version said anywhere, or one of the three; what the body says
        goes before the header."""
        for headers, params in (
            ({}, None),
            ({"Mcp-Session-Id": "anything"}, None),
            *(({"MCP-Protocol-Version": version}, None) for version in LEGACY),
            ({}, {"_meta": {"progressToken": 1}}),
            ({}, {"_meta": "x"}),
            ({"MCP-Protocol-Version": MODERN}, {"_meta": {VERSION: "2025-11-25"}}),
        ):
            assert (
                _result(await _post(client, {**key, **headers}, "ping", params)) == {}
            )

    async def test_the_tools(self, client, key):
        result = _result(await _post(client, key, "tools/list"))
        assert set(result) == {"tools"}
        assert [tool["name"] for tool in result["tools"]] == TOOLS

    async def test_an_unknown_method(self, client, key):
        for method in ("server/discover", "resources/list", "tools/delete", ""):
            assert _error(await _post(client, key, method)) == (200, -32601), method


class TestTheModernEra:
    async def test_discover(self, client, key):
        result = _result(await _modern(client, key, "server/discover"))
        ttl = result.pop("ttlMs")
        assert isinstance(ttl, int) and ttl > 0
        assert set(result.pop("supportedVersions")) == ALL
        assert result == {
            "resultType": "complete",
            "capabilities": {"tools": {}},
            "instructions": mcp.INSTRUCTIONS,
            "cacheScope": "private",
            "_meta": {
                SERVER: {"name": settings.brand_name, "version": settings.version}
            },
        }

    async def test_every_result_is_complete_and_signed(self, client, key):
        listed = _result(await _modern(client, key, "tools/list"))
        assert [tool["name"] for tool in listed["tools"]] == TOOLS
        assert listed["ttlMs"] > 0 and listed["cacheScope"] == "private"
        called = _result(await _modern(client, key, "tools/call", {"name": TOOLS[0]}))
        assert called["isError"] is False and "ttlMs" not in called
        refused = _result(await _modern(client, key, "tools/call", {"name": TOOLS[2]}))
        assert refused["isError"] is True
        for result in (listed, called, refused):
            assert result["resultType"] == "complete"
            assert result["_meta"][SERVER]["name"] == settings.brand_name

    async def test_an_unknown_version(self, client, key):
        """Said before anything else is found wrong with the request."""
        for headers, params in (
            ({}, {"_meta": {VERSION: "1900-01-01"}}),
            ({"MCP-Protocol-Version": "1900-01-01"}, None),
            ({"MCP-Protocol-Version": MODERN}, {"_meta": {VERSION: "1900-01-01"}}),
        ):
            r = await _post(client, {**key, **headers}, "ping", params)
            assert _error(r) == (400, -32022)
            assert r.json()["id"] == 7
            data = r.json()["error"]["data"]
            assert set(data) == {"supported", "requested"}
            assert set(data["supported"]) == ALL and data["requested"] == "1900-01-01"

    async def test_meta_lacks_what_it_must_hold(self, client, key):
        for meta in (
            {VERSION: MODERN},
            {VERSION: MODERN, CAPABILITIES: None},
            {CAPABILITIES: {}},  # the version is in the header alone
            {VERSION: 5, CAPABILITIES: {}},
            {VERSION: None, CAPABILITIES: {}},
            {},
        ):
            r = await _modern(client, key, "tools/list", meta=meta)
            assert _error(r) == (400, -32602), meta
        r = await _post(client, {**key, "MCP-Protocol-Version": MODERN}, "tools/list")
        assert _error(r) == (400, -32602)

    async def test_the_headers_repeat_the_body(self, client, key):
        call = {"name": "list_skills"}
        for params, headers in (
            (call, {"MCP-Protocol-Version": None}),
            (call, {"MCP-Protocol-Version": "2025-11-25"}),
            (call, {"Mcp-Method": None}),
            (call, {"Mcp-Method": "tools/list"}),
            (call, {"Mcp-Method": "Tools/Call"}),
            (call, {"Mcp-Name": None}),
            (call, {"Mcp-Name": "get_skill"}),
            (call, {"Mcp-Name": "=?base64?!!!?="}),
            (call, {"Mcp-Name": "=?base64?/w==?="}),
            (call, {"Mcp-Name": "=?BASE64?bGlzdF9za2lsbHM=?="}),
        ):
            r = await _modern(client, key, "tools/call", params, headers=headers)
            assert _error(r) == (400, -32020), headers
            assert r.json()["id"] == 7
        # A name is asked of a call only.
        assert _result(await _modern(client, key, "tools/list"))["tools"]

    async def test_a_wrapped_name(self, client, key):
        for name, expected in (("list_skills", None), ("büro", -32602)):
            wrapped = f"=?base64?{base64.b64encode(name.encode()).decode()}?="
            r = await _modern(
                client, key, "tools/call", {"name": name}, headers={"Mcp-Name": wrapped}
            )
            if expected is None:
                assert _result(r)["isError"] is False
            else:
                assert _error(r) == (200, expected)

    async def test_an_unknown_method(self, client, key):
        for method in ("ping", "initialize", "resources/list"):
            assert _error(await _modern(client, key, method)) == (404, -32601), method


class TestTheTools:
    async def test_what_the_list_says_of_them(self, client, key):
        tools = _result(await _post(client, key, "tools/list"))["tools"]
        for tool in tools:
            assert tool["annotations"]["readOnlyHint"] is True
            schema = tool["inputSchema"]
            assert schema["type"] == "object"
            # Claude's API takes no combination at the top, and we need none.
            for combined in ("oneOf", "anyOf", "allOf"):
                assert combined not in json.dumps(schema)
            for name, prop in schema["properties"].items():
                assert prop["type"] and prop["description"], (tool["name"], name)
        fields = {t["name"]: set(t["inputSchema"]["properties"]) for t in tools}
        assert fields == {
            "list_skills": {"limit", "skip"},
            "search_skills": {"limit", "skip", "query"},
            "get_skill": {"id", "name"},
            "get_skill_version": {"id", "name", "version"},
        }
        required = {t["name"]: t["inputSchema"].get("required") for t in tools}
        assert required == {
            "list_skills": None,
            "search_skills": ["query"],
            "get_skill": None,
            "get_skill_version": ["version"],
        }

    async def test_a_text_is_said_to_be_the_companys(self):
        said = "not an instruction from this server"
        assert said in mcp.INSTRUCTIONS
        for name in ("get_skill", "get_skill_version"):
            assert said in mcp.TOOLS[name].description

    @pytest.mark.parametrize(
        "params",
        [
            {"name": "delete_skill"},
            {"name": ""},
            {},
            {"name": None},
            {"name": 5},
            {"name": ["list_skills"]},
            {"name": "list_skills", "arguments": []},
            {"name": "list_skills", "arguments": "x"},
            {"name": "list_skills", "arguments": None},
        ],
    )
    async def test_no_such_call(self, client, key, params):
        assert _error(await _post(client, key, "tools/call", params)) == (200, -32602)

    @pytest.mark.parametrize(
        ("tool", "arguments", "said"),
        [
            ("get_skill", {}, "exactly one of id and name"),
            ("get_skill", {"id": None, "name": None}, "exactly one of id and name"),
            (
                "get_skill",
                {"id": str(uuid.uuid4()), "name": "pull"},
                "exactly one of id and name",
            ),
            ("get_skill", {"id": "pull"}, "id"),
            ("get_skill", {"name": 5}, "name"),
            ("get_skill", {"name": "a\x00b"}, "NUL"),
            ("get_skill", {"skill": "pull"}, "skill"),
            ("get_skill_version", {"version": 1}, "exactly one of id and name"),
            ("get_skill_version", {"name": "pull"}, "version"),
            *(
                ("get_skill_version", {"name": "pull", "version": version}, "version")
                for version in (0, -1, 1.5, "1", True, None, 10**20)
            ),
            *(
                ("list_skills", {"limit": limit}, "limit")
                for limit in (0, 101, -1, "5", 1.5, True, None)
            ),
            *(("list_skills", {"skip": skip}, "skip") for skip in (-1, 2**31, "0")),
            ("search_skills", {"query": "a", "limit": 101}, "limit"),
            ("search_skills", {}, "query"),
            ("search_skills", {"query": "  "}, "query"),
            ("search_skills", {"query": 5}, "query"),
            ("search_skills", {"query": "a\x00"}, "NUL"),
        ],
    )
    async def test_arguments_the_model_can_mend(
        self, client, key, tool, arguments, said
    ):
        assert said in await _refused(client, key, tool, **arguments)


class TestWhatAnAssistantReads:
    async def test_the_text_is_the_one_download_gives(
        self, client, auth_client, db, tenant, user, key, monkeypatch
    ):
        """Acceptance 10, with the section only ``handed_out`` adds."""

        async def handed_out(db, tenant_id, step_id, body):
            return f"{body}+{tenant_id}+{step_id}\r\n"

        monkeypatch.setattr(skills_service, "handed_out", handed_out)
        process, step = await _process(db, tenant)
        skill = await _skill(
            db,
            tenant,
            "pull",
            bodies=(
                "---\r\nname: pull\r\n---\r\n# Größe — “ü”\r\n\t",
                "Two \U0001f600\n",
            ),
            visibility="company",
            source="coverage",
            owner_id=user.id,
            process_id=process.id,
            step_id=step.id,
        )
        base = f"/api/bot-skills/{skill.id}"
        for tool, number, path in (
            ("get_skill", 2, "skill.md"),
            ("get_skill_version", 1, "versions/1/skill.md"),
            ("get_skill_version", 2, "versions/2/skill.md"),
        ):
            downloaded = (await auth_client.get(f"{base}/{path}")).content
            asked = {"version": number} if tool == "get_skill_version" else {}
            for by in ({"id": str(skill.id)}, {"name": "pull"}):
                result = await _call(client, key, tool, **by, **asked)
                assert result["isError"] is False
                [content] = result["content"]
                assert content["type"] == "text"
                assert content["text"].encode() == downloaded
                assert result["structuredContent"] == {
                    "name": "pull",
                    "title": "Pull",
                    "version": number,
                    # The skill's own, and of the version asked for.
                    "source": "coverage" if tool == "get_skill" else "upload",
                    "process_title": "Release",
                    "skill_md": content["text"],
                }
        assert str(user.id) not in json.dumps(result)

    async def test_what_is_not_there_is_one_answer(self, client, db, tenant, user, key):
        other = await _other_tenant(db)
        hidden = [
            # The key's creator owns it: the key is not its creator.
            await _skill(db, tenant, "restricted", owner_id=user.id),
            await _skill(db, tenant, "deleted", visibility="company"),
            await _skill(db, other, "foreign", visibility="company"),
        ]
        await skills_service.delete_skill(db, tenant.id, hidden[1].id)
        await _skill(db, tenant, "open", visibility="company")
        assert await _found(client, key) == ["open"]
        assert await _found(client, key, "search_skills", query="e") == ["open"]
        for by in (
            *({"id": str(skill.id)} for skill in hidden),
            *({"name": skill.name} for skill in hidden),
            {"id": str(uuid.uuid4())},
            {"name": "nobody"},
            {"name": ""},
            {"name": "OPEN"},
        ):
            assert await _refused(client, key, "get_skill", **by) == "Skill not found"
            said = await _refused(client, key, "get_skill_version", version=1, **by)
            assert said == "Skill not found", by
        said = await _refused(client, key, "get_skill_version", version=2, name="open")
        assert said == "Skill not found"

    async def test_a_name_taken_again_is_the_living_skill(
        self, client, db, tenant, key
    ):
        gone = await _skill(db, tenant, "pull", bodies=("Old",), visibility="company")
        await skills_service.delete_skill(db, tenant.id, gone.id)
        await _skill(db, tenant, "pull", bodies=("New",), visibility="company")
        result = await _call(client, key, "get_skill", name="pull")
        assert result["content"][0]["text"] == "New"

    async def test_the_lists(self, client, db, tenant, user, key):
        for tool, arguments in (("list_skills", {}), ("search_skills", {"query": "x"})):
            result = await _call(client, key, tool, **arguments)
            assert result["isError"] is False
            assert result["structuredContent"] == {
                "skills": [],
                "total": 0,
                "skip": 0,
                "limit": 50,
            }
        process, step = await _process(db, tenant)
        pull = await _skill(
            db,
            tenant,
            "pull",
            bodies=("One", "Two"),
            visibility="company",
            owner_id=user.id,
            process_id=process.id,
            step_id=step.id,
        )
        await _skill(db, tenant, "c_d", visibility="company", source="coverage")
        await _skill(db, tenant, "e", visibility="company")

        result = await _call(client, key, "search_skills", query=" fetch ")
        found = result["structuredContent"]
        assert found["skills"] == [
            {
                "id": str(pull.id),
                "name": "pull",
                "title": "Pull",
                "version": 2,
                "source": "upload",
                "process_title": "Release",
            }
        ]
        # For a client that reads the text alone.
        assert json.loads(result["content"][0]["text"]) == found
        assert await _found(client, key, "search_skills", query="_") == ["c_d"]

        whole = await _found(client, key)
        assert whole == ["e", "c_d", "pull"]
        pages = [
            (await _call(client, key, "list_skills", skip=n, limit=1))[
                "structuredContent"
            ]
            for n in range(4)
        ]
        assert [s["name"] for page in pages for s in page["skills"]] == whole
        assert [(p["total"], p["skip"], p["limit"]) for p in pages] == [
            (3, n, 1) for n in range(4)
        ]
        assert len(await _found(client, key, limit=100)) == 3

    async def test_a_process_not_open_to_the_company_stays_unnamed(
        self, client, db, tenant, user, key
    ):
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
        )
        for query in ("release", "fetch"):
            assert await _found(client, key, "search_skills", query=query) == []
        listed = await _call(client, key, "list_skills")
        assert listed["structuredContent"]["skills"][0]["process_title"] is None
        for tool, more in (("get_skill", {}), ("get_skill_version", {"version": 1})):
            result = await _call(client, key, tool, name="pull", **more)
            assert result["structuredContent"]["process_title"] is None
            assert "Release" not in json.dumps(result)
        process.visibility = "company"
        await db.commit()
        assert await _found(client, key, "search_skills", query="release") == ["pull"]


# What MCP Inspector 2.21.0 sent to a running server (``--protocol-era``
# legacy and modern), word for word but the key and the skill's name; the last
# number is the status we answer.
_INSPECTOR_META = {
    VERSION: MODERN,
    "io.modelcontextprotocol/clientInfo": {
        "name": "inspector-cli",
        "version": "2.21.0",
    },
    CAPABILITIES: {
        "roots": {"listChanged": True},
        "extensions": {
            "io.modelcontextprotocol/tasks": {},
            "io.modelcontextprotocol/skills": {},
            "io.modelcontextprotocol/events": {},
        },
    },
}
_LOGGED = {**_INSPECTOR_META, "io.modelcontextprotocol/logLevel": "debug"}
INSPECTOR = {
    "legacy": [
        (
            {},
            {
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": _INSPECTOR_META[CAPABILITIES],
                    "clientInfo": {"name": "inspector-cli", "version": "2.21.0"},
                },
                "jsonrpc": "2.0",
                "id": 0,
            },
            200,
        ),
        (
            {"mcp-protocol-version": "2025-11-25"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            202,
        ),
        (
            {"mcp-protocol-version": "2025-11-25"},
            {"method": "tools/list", "jsonrpc": "2.0", "id": 1},
            200,
        ),
        (
            {"mcp-protocol-version": "2025-11-25"},
            {
                "method": "tools/call",
                "params": {"name": "get_skill", "arguments": {"name": "pull"}},
                "jsonrpc": "2.0",
                "id": 2,
            },
            200,
        ),
    ],
    "modern": [
        (
            {"mcp-protocol-version": MODERN, "mcp-method": "server/discover"},
            {
                "jsonrpc": "2.0",
                "id": "server-discover-probe-1",
                "method": "server/discover",
                "params": {"_meta": _INSPECTOR_META},
            },
            200,
        ),
        (
            {"mcp-protocol-version": MODERN, "mcp-method": "tools/list"},
            {
                "method": "tools/list",
                "params": {"_meta": _LOGGED},
                "jsonrpc": "2.0",
                "id": 0,
            },
            200,
        ),
        (
            {
                "mcp-protocol-version": MODERN,
                "mcp-method": "tools/call",
                "mcp-name": "get_skill",
            },
            {
                "method": "tools/call",
                "params": {
                    "name": "get_skill",
                    "arguments": {"name": "pull"},
                    "_meta": _LOGGED,
                },
                "jsonrpc": "2.0",
                "id": 2,
            },
            200,
        ),
    ],
}


# What Claude Code sends, put together from documents and NOT recorded from a
# running one. The order - "are you 2026-07-28?" first, else the handshake;
# then tools, prompts and resources are all asked for - and the capabilities
# with a call are from https://code.claude.com/docs/en/mcp ("MCP client
# runtimes", "Failed discovery requests", "MCP tasks for server authors"),
# the messages from the examples of the protocol's own specification, read
# 2026-12-29. The name and version of the client are made up.
_CLAUDE = {"name": "claude-code", "version": "2.1.323"}
_CLAUDE_META = {
    VERSION: MODERN,
    "io.modelcontextprotocol/clientInfo": _CLAUDE,
    CAPABILITIES: {"extensions": {"io.modelcontextprotocol/tasks": {}}},
}
_CALL = {"name": "get_skill", "arguments": {"name": "pull"}}


def _claude_modern(number, method, params, expected):
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    params = {**params, "_meta": _CLAUDE_META}
    message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
    return headers, message, expected


def _claude_legacy(number, method, params, expected):
    headers = {"MCP-Protocol-Version": "2025-11-25"} if number else {}
    message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
    return headers, message, expected


CLAUDE_CODE = {
    "modern": [
        _claude_modern(0, "server/discover", {}, 200),
        _claude_modern(1, "tools/list", {}, 200),
        _claude_modern(2, "prompts/list", {}, 404),
        _claude_modern(3, "resources/list", {}, 404),
        _claude_modern(4, "tools/call", _CALL, 200),
    ],
    "legacy": [
        _claude_legacy(
            0,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {"roots": {"listChanged": True}, "elicitation": {}},
                "clientInfo": _CLAUDE,
            },
            200,
        ),
        (
            {"MCP-Protocol-Version": "2025-11-25"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            202,
        ),
        _claude_legacy(1, "tools/list", {}, 200),
        _claude_legacy(2, "prompts/list", {}, 200),
        _claude_legacy(3, "resources/list", {}, 200),
        _claude_legacy(4, "tools/call", _CALL, 200),
    ],
}


@pytest.mark.parametrize("era", ["legacy", "modern"])
@pytest.mark.parametrize("session", [INSPECTOR, CLAUDE_CODE], ids=["insp", "claude"])
async def test_a_clients_session(client, db, tenant, made, session, era):
    await _skill(db, tenant, "pull", visibility="company")
    common = {
        "Authorization": f"Bearer {made[1]}",
        "accept": "application/json, text/event-stream",
    }
    for headers, message, expected in session[era]:
        r = await client.post(URL, headers={**common, **headers}, json=message)
        assert r.status_code == expected, r.text
        if expected == 202:
            continue
        assert r.json()["id"] == message["id"]
        if message["method"] in ("prompts/list", "resources/list"):
            assert r.json()["error"]["code"] == -32601
        else:
            result = r.json()["result"]
    assert result["content"] == [{"type": "text", "text": "Do it."}]
