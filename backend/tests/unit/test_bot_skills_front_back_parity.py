"""HRP-1361: the skill library's client asks the router's URLs and restates
its schemas field for field. Both are written by hand, and each side is
tested against its own mocks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest
from app.main import app
from app.modules.bot_skills import access, schemas

CLIENT = Path(__file__).resolve().parents[3] / "frontend/src/lib/api/bot-skills.ts"
METHODS = {
    "get": "GET",
    "fetchBlob": "GET",
    "post": "POST",
    "postForm": "POST",
    "put": "PUT",
    "delete": "DELETE",
}


@pytest.fixture(scope="module")
def source() -> str:
    if not CLIENT.exists():
        pytest.skip("frontend tree not present")
    return CLIENT.read_text()


def test_the_client_asks_every_route_and_no_other(source):
    asked = {
        (METHODS[method], "/api" + re.sub(r"\$\{\w+\}", "{}", path).split("?")[0])
        for method, path in re.findall(
            r"api\.(\w+)(?:<[^(]*>)?\(\s*[`\"]([^`\"]+)[`\"]", source
        )
    }
    served = {
        (method, re.sub(r"\{\w+\}", "{}", route.path))
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/bot-skills")
        for method in route.methods
    }
    assert asked == served


@pytest.mark.parametrize(
    ("interface", "schema"),
    [
        ("BotSkill", schemas.SkillRead),
        ("BotSkillList", schemas.SkillList),
        ("BotSkillUpload", schemas.SkillUploadRead),
        ("BotSkillVersion", schemas.SkillVersionRead),
        ("BotSkillVersionText", schemas.SkillVersionText),
        ("BotSkillAccess", schemas.SkillAccessRead),
        ("SkillAccessRule", schemas.SkillRuleRead),
    ],
)
def test_an_interface_has_the_fields_of_its_schema(source, interface, schema):
    def fields(name: str) -> set[str]:
        parent, body = re.search(
            rf"export interface {name}(?: extends (\w+))? \{{\n(.*?)\n\}}", source, re.S
        ).groups()
        own = set(re.findall(r"^  (\w+)\??:", body, re.M))
        return own | (fields(parent) if parent else set())

    assert fields(interface) == set(schema.model_fields)


@pytest.mark.parametrize(
    ("union", "literal"),
    [
        ("SkillSource", schemas.SkillSource),
        ("SkillVersionSource", schemas.VersionSource),
        ("SkillAccessLevel", access.Access),
        ("SkillRuleRoleCode", schemas.SkillRuleRoleCode),
    ],
)
def test_a_union_has_the_values_of_its_literal(source, union, literal):
    values = re.search(rf"export type {union} = ([^;]+);", source)[1]
    assert set(re.findall(r'"(\w+)"', values)) == set(get_args(literal))


def test_the_access_rules_are_the_skills_own_and_not_coverages(source):
    """Coverage's rule has no ``hr``."""
    assert re.findall(r"rules: (\w+)\[\]", source) == ["SkillAccessRule"] * 2
    assert "role_code: SkillRuleRoleCode | null;" in source
