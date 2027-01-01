"""Release-2.0 review M17: every dev/E2E surface uses the same tier gate.

``E2E_MODE`` alone was enough to open the recruitment seed routes, so a
deployed environment carrying a stray ``E2E_MODE=true`` exposed them. The
auth dev endpoints already checked the tier — the check now lives in
``app.core.dev_guard`` and both sides call it.
"""

from __future__ import annotations

import uuid

import pytest
from app.config import settings
from app.core.dev_guard import dev_endpoints_enabled, require_dev_endpoint
from app.main import app
from fastapi import HTTPException
from fastapi.routing import APIRoute
from httpx import AsyncClient

from tests.unit.test_section_gate import _headers

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("env", ["production", "staging", "PRODUCTION"])
async def test_seed_route_404s_on_a_deployed_tier(
    auth_client: AsyncClient, monkeypatch, env: str
) -> None:
    monkeypatch.setattr(settings, "e2e_mode", True)
    monkeypatch.setattr(settings, "sentry_environment", env)

    resp = await auth_client.post(
        "/api/recruitment/_test/seed-parsed-files",
        json={"files": [{"file_id": str(uuid.uuid4())}]},
    )
    assert resp.status_code == 404
    assert dev_endpoints_enabled() is False


async def test_seed_route_open_off_a_deployed_tier(
    auth_client: AsyncClient, monkeypatch
) -> None:
    """Sanity: the 404 above is the tier gate, not a missing route."""
    monkeypatch.setattr(settings, "e2e_mode", True)
    monkeypatch.setattr(settings, "sentry_environment", "development")

    resp = await auth_client.post(
        "/api/recruitment/_test/seed-parsed-files",
        json={"files": [{"file_id": str(uuid.uuid4())}]},
    )
    # The handler ran and skipped the unknown file id.
    assert resp.status_code == 200
    assert resp.json() == {"updated": 0}
    assert dev_endpoints_enabled() is True


@pytest.mark.parametrize(
    "prefix", ["/api/recruitment/_test/", "/api/public-check/_test/"]
)
async def test_every_seed_route_depends_on_the_dev_guard(prefix: str) -> None:
    """Over the app's routes, not one router's: a seed route that moves to a
    router without the guard is caught too."""
    routes = [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith(prefix)
    ]
    assert routes, f"no route under {prefix}"
    open_routes = [
        route.path
        for route in routes
        if require_dev_endpoint not in [d.call for d in route.dependant.dependencies]
    ]
    assert not open_routes


_BODY_ROUTES = [
    "/api/recruitment/_test/seed-parsed-files",
    "/api/recruitment/_test/seed-verdict",
]


@pytest.mark.parametrize("url", _BODY_ROUTES)
async def test_a_closed_seed_route_404s_whatever_the_body(
    auth_client: AsyncClient, monkeypatch, url: str
) -> None:
    """HRP-1421: the guard was called in the handler, after the body was
    validated, so an empty body answered 422 and gave the route away."""
    monkeypatch.setattr(settings, "e2e_mode", False)
    some_id = str(uuid.uuid4())
    valid = {
        "files": [{"file_id": some_id}],
        "candidate_vacancy_id": some_id,
        "ai_score": 0.5,
    }

    answers = [await auth_client.post(url)]
    answers += [await auth_client.post(url, json=body) for body in ([], {}, valid)]
    for resp in answers:
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"] == "Not found"


@pytest.mark.parametrize("url", _BODY_ROUTES)
async def test_broken_json_is_refused_before_the_guard(
    auth_client: AsyncClient, monkeypatch, url: str
) -> None:
    """FastAPI parses the JSON before it runs any dependency, on every route
    with a body - the one answer a closed seed route still differs by."""
    monkeypatch.setattr(settings, "e2e_mode", False)
    resp = await auth_client.post(
        url, content="{", headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422


@pytest.mark.parametrize("url", _BODY_ROUTES)
async def test_auth_and_the_section_answer_before_the_dev_guard(
    client: AsyncClient, db, tenant, monkeypatch, url: str
) -> None:
    monkeypatch.setattr(settings, "e2e_mode", False)
    assert (await client.post(url)).status_code == 401

    # The employee role never reaches hiring.
    resp = await client.post(url, headers=await _headers(db, tenant, "employee"))
    assert resp.status_code == 403
    assert "auth_insufficient_permissions" in resp.text


@pytest.mark.parametrize("url", _BODY_ROUTES)
async def test_an_open_seed_route_validates_the_body(
    auth_client: AsyncClient, monkeypatch, url: str
) -> None:
    monkeypatch.setattr(settings, "e2e_mode", True)
    monkeypatch.setattr(settings, "sentry_environment", "development")
    assert (await auth_client.post(url)).status_code == 422
    assert (await auth_client.post(url, json=[])).status_code == 422
    # The right shape reaches the handler, which asks for its fields.
    assert (await auth_client.post(url, json={})).status_code == 400


async def test_auth_dev_guard_shares_the_same_rule(monkeypatch) -> None:
    from app.modules.auth.router import _require_dev_endpoint

    monkeypatch.setattr(settings, "e2e_mode", True)
    monkeypatch.setattr(settings, "sentry_environment", "production")
    with pytest.raises(HTTPException) as exc:
        _require_dev_endpoint()
    assert exc.value.status_code == 404
