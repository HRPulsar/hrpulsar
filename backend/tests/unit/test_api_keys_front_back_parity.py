"""HRP-1364: the client of the keys page asks the router's URLs and restates
its schemas field for field. Both are written by hand, and each side is
tested against its own mocks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest
from app.main import app
from app.modules.public_api import schemas

CLIENT = Path(__file__).resolve().parents[3] / "frontend/src/lib/api/api-keys.ts"


@pytest.fixture(scope="module")
def source() -> str:
    if not CLIENT.exists():
        pytest.skip("frontend tree not present")
    return CLIENT.read_text()


def test_the_client_asks_every_route_and_no_other(source):
    asked = {
        (method.upper(), "/api" + re.sub(r"\$\{\w+\}", "{}", path))
        for method, path in re.findall(r"api\.(\w+)<\w+>\([`\"]([^`\"]+)[`\"]", source)
    }
    served = {
        (method, re.sub(r"\{\w+\}", "{}", route.path))
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/settings/api-keys")
        for method in route.methods
    }
    assert asked == served


@pytest.mark.parametrize(
    ("interface", "schema"),
    [
        ("ApiKey", schemas.KeyRead),
        ("ApiKeyCreated", schemas.KeyCreated),
        ("ApiKeyList", schemas.KeyList),
    ],
)
def test_an_interface_has_the_fields_of_its_schema(source, interface, schema):
    def fields(name: str) -> set[str]:
        parent, body = re.search(
            rf"export interface {name}(?: extends (\w+))? \{{\n(.*?)\n\}}", source, re.S
        ).groups()
        own = set(re.findall(r"^  (\w+):", body, re.M))
        return own | (fields(parent) if parent else set())

    assert fields(interface) == set(schema.model_fields)


def test_the_scopes_are_the_schemas(source):
    values = re.search(r"export type ApiKeyScope = ([^;]+);", source)[1]
    assert set(re.findall(r'"([\w:]+)"', values)) == set(
        get_args(schemas.KeyRead.model_fields["scope"].annotation)
    )
