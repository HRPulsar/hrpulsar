"""The Coverage client's types must carry the fields and the values of the
backend's schemas.

``frontend/src/lib/api/work.ts`` restates ``app/modules/work/schemas.py``, and
four answers of two other modules, by hand, and each side is tested against
its own mocks: a field added to a schema and not to its interface fails
neither side. The client is read as text, the schemas are imported. The
pairs are named here, so a new interface, union, schema or Literal has to be
placed - paired, or listed with the reason it has no pair - and the check
grows with the code.

Beside the names it holds which fields may be absent (``?``): none of an
answer, since Pydantic serves every field of ``response_model``, null
included; of a body (``_BODIES``) only those the schema does not require.

What the test does not see. It compares the names of fields, not their
types: not the null either, a field typed ``string`` and served null passes.
It reads the declared types of work.ts only: two Literals are spelled inline
there (``_LITERAL_ONLY``) and compared with nothing, and so is what a call
of ``workApi`` spells inline - today the body and the answer of
``registerAgent`` and the answer of ``listAgents``, both of ai_workforce.
Of the backend's values it reads only a Literal work/schemas.py names itself, ``Name = Literal[...]``: one spelled
inline in a field, or imported from another module, is not seen at all and
is in no list here - ``CoverageGround.state`` and ``SkillRead.status``
(inline) and ``AgentCategory`` of ai_workforce, behind
``CoverageAgent.agent_category``, are the three today, each against an
inline union of work.ts. A value added to one of them fails nothing.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path
from typing import get_args

from app.modules.ai_workforce import schemas as ai_workforce
from app.modules.primitives import schemas as primitives
from app.modules.work import schemas
from pydantic import BaseModel

_CLIENT = (
    Path(__file__).resolve().parents[3] / "frontend" / "src" / "lib" / "api" / "work.ts"
)

# How an interface is held to its schema: field for field (but for
# ``_KNOWN_DRIFT``), or as a part of it - the client reads some fields of an
# answer another module serves to other screens too, so each of its fields
# must be a field of the schema, and the schema may have more.
_WHOLE = "whole"
_PART = "part"

# An interface or an object type of work.ts -> the schema it mirrors, and how.
_PAIRS: dict[str, tuple[type[BaseModel], str]] = {
    "AccessRule": (schemas.AccessRuleRead, _WHOLE),
    "AccessLogEntry": (schemas.AccessLogRead, _WHOLE),
    "ContainerOwner": (schemas.AccessOwnerRead, _WHOLE),
    "ContainerAccess": (schemas.ContainerAccessRead, _WHOLE),
    "StepPerson": (schemas.StepPersonRead, _WHOLE),
    "ProcessPerson": (schemas.ProcessPersonRead, _WHOLE),
    "WorkContainer": (schemas.ContainerRead, _WHOLE),
    "WorkStep": (schemas.StepRead, _WHOLE),
    "StepCapability": (schemas.StepCapability, _WHOLE),
    "StepPatch": (schemas.StepUpdate, _WHOLE),
    "DecompositionSession": (schemas.SessionRead, _WHOLE),
    "CoveragePerson": (schemas.CoveragePerson, _WHOLE),
    "CoverageGround": (schemas.CoverageGround, _WHOLE),
    "CoverageHuman": (schemas.CoverageHuman, _WHOLE),
    "CoverageAgent": (schemas.CoverageAgent, _WHOLE),
    "CoverageRuns": (schemas.CoverageRuns, _WHOLE),
    "CoverageFact": (schemas.CoverageFact, _WHOLE),
    "CoverageBot": (schemas.CoverageBot, _WHOLE),
    "CoverageStep": (schemas.CoverageStep, _WHOLE),
    "StepSkill": (schemas.SkillRead, _WHOLE),
    "CoverageHours": (schemas.CoverageHours, _WHOLE),
    "CoverageMoney": (schemas.CoverageMoney, _WHOLE),
    # A Record over the Quality union: its fields are the union's members.
    "CoverageQuality": (schemas.CoverageQuality, _WHOLE),
    "Coverage": (schemas.CoverageRead, _WHOLE),
    "GapHireNeed": (schemas.GapHireNeed, _WHOLE),
    "HireNeed": (schemas.HireNeedRead, _WHOLE),
    "HireNeedOrigin": (schemas.HireNeedOrigin, _WHOLE),
    "RunKeyIssued": (ai_workforce.RunKeyIssued, _WHOLE),
    "AgentPack": (ai_workforce.AgentPackRead, _PART),
    "RegisteredAgent": (ai_workforce.AgentRead, _PART),
    "Primitive": (primitives.PrimitiveRead, _PART),
    "ContainerList": (schemas.ContainerList, _WHOLE),
    "ApplyResult": (schemas.ApplyResult, _WHOLE),
    "CoverageShares": (schemas.CoverageShares, _WHOLE),
    # The bodies; of some the client sends a part of what the schema takes.
    "ContainerCreate": (schemas.ContainerCreate, _PART),
    "ContainerUpdate": (schemas.ContainerUpdate, _PART),
    "ContainerAccessUpdate": (schemas.ContainerAccessUpdate, _WHOLE),
    "StepCreate": (schemas.StepCreate, _PART),
    "StepOrder": (schemas.StepOrder, _WHOLE),
    "StepPrimitivesUpdate": (schemas.StepPrimitivesUpdate, _WHOLE),
    "ReclassifyRequest": (schemas.ReclassifyRequest, _WHOLE),
    "HireNeedCreate": (schemas.HireNeedCreate, _PART),
    "SessionCreate": (schemas.SessionCreate, _WHOLE),
    "SessionApply": (schemas.SessionApply, _WHOLE),
}

# The interfaces the client sends; every other one of ``_PAIRS`` is an answer.
_BODIES = {
    "ContainerCreate",
    "ContainerUpdate",
    "ContainerAccessUpdate",
    "StepCreate",
    "StepOrder",
    "StepPrimitivesUpdate",
    "ReclassifyRequest",
    "HireNeedCreate",
    "SessionCreate",
    "SessionApply",
}

# A PATCH body spelled ``Partial<Pick<...>>``: every field may be absent by
# its form, so there is no ``?`` to read.
_PARTIAL = {"StepPatch"}

# Fields of an answer the client may leave out all the same, and why.
_OPTIONAL_KEPT = {
    "AccessRule": {
        "label": (
            "the interface is the body of setAccess too, where a new rule has no label"
        )
    },
}

# Declared by work.ts with no schema behind it, and why.
_CLIENT_ONLY = {
    "DecompositionStep": (
        "a step of SessionRead.payload: a dict the worker builds from two "
        "answers of the model, untyped on the wire"
    ),
    "CoverageListSummary": (
        "ContainerRead.coverage_summary: a stored cache the schema leaves "
        "untyped on purpose"
    ),
}

# A schema of work/schemas.py the client has no type for at all, and why.
_MODEL = "an answer of the model, never on the wire"
_BOTS = "POST /api/v1/runs: the API of the bots, not of the client"
_NO_CLIENT_TYPE = {
    "AccessRuleRef": (
        "the request half of AccessRuleRead: the client sends its AccessRule, "
        "which is held to AccessRuleRead"
    ),
    "GapRead": "GET /work/containers/{id}/gaps, which the client does not call",
    "DecomposedStep": _MODEL,
    "DecompositionSchema": _MODEL,
    "Evidence": _MODEL,
    "StepClassification": _MODEL,
    "GeneratedSkillSchema": _MODEL,
    "RunReport": _BOTS,
    "RunReportBatch": _BOTS,
    "RunReportResult": _BOTS,
}

# Fields a schema serves and its interface does not declare, by interface:
# each of the three answers is served whole and the interface declares the
# part the pages read. That direction only - a field of the interface the
# schema lacks is never excused. The list only shrinks: an entry that is no
# longer such a field fails the test until it is removed.
_KNOWN_DRIFT = {
    # The bookkeeping of the run.
    "DecompositionSession": {
        "tenant_id",
        "user_id",
        "params",
        "prompt_version",
        "llm_model",
        "celery_task_id",
        "applied_result",
        "updated_at",
    },
    # The provenance of the generated SKILL.md.
    "StepSkill": {
        "prompt_version",
        "llm_model",
        "generated_by_id",
        "catalog_version",
        "created_at",
        "updated_at",
    },
    "HireNeed": {"tenant_id", "created_by_id"},
}

# A union of string literals of work.ts pairs with the Literal of
# work/schemas.py of the same name; this names the pairs whose names differ.
_UNION_RENAMED: dict[str, str] = {}

# A union of work.ts with no Literal of work/schemas.py, and why.
_UNION_ONLY: dict[str, str] = {}

# A Literal of work/schemas.py with no union of work.ts, and why: the
# client spells both inline, so the pair exists and is not compared.
_LITERAL_ONLY = {
    "AccessLogAction": "inline in the field AccessLogEntry.action",
    "HumanLabel": "inline in the field CoverageHuman.label",
}

_UNION_RE = re.compile(r'^(?:export )?type (\w+) =((?:\s*\|?\s*"\w+")+);', re.M)


def _unions(source: str) -> dict[str, list[str]]:
    """Each union of string literals the client declares: its members."""
    return {
        name: re.findall(r'"(\w+)"', members)
        for name, members in _UNION_RE.findall(source)
    }


def _literals() -> dict[str, tuple[str, ...]]:
    """Each ``Name = Literal[...]`` work/schemas.py declares itself - the
    ones it imports are other modules' - with its values."""
    names = re.findall(
        r"^(\w+) = Literal\[", Path(schemas.__file__).read_text("utf-8"), re.M
    )
    return {name: get_args(getattr(schemas, name)) for name in names}


def _fields(source: str, name: str) -> dict[str, bool]:
    """Whether each field of a type may be absent (``?``).

    Top-level fields of an interface or of ``type X = Base & {...}``, the
    base's included; the names of ``Partial<Pick<Base, "a" | "b">>``; the
    members of the union under ``Record<Union, ...>``. Anything a type has
    besides fails here rather than being left out of the comparison."""
    unreadable = f"cannot read the fields of {name} in work.ts"
    alias = rf"^(?:export )?type {name} = "
    record = re.search(alias + r"Record<(\w+), [^>]+>;", source, re.M)
    if record:
        unions = _unions(source)
        assert record[1] in unions, f"{unreadable}: {record[1]} is not a union"
        return dict.fromkeys(unions[record[1]], False)
    picked = re.search(
        alias + r"Partial<\s*Pick<\s*\w+,([^>]*)>\s*>([^\n]*)", source, re.M
    )
    if picked:
        assert picked[2] == ";", (
            f"{unreadable}: it is more than a Partial<Pick<...>> - {picked[2]!r}"
        )
        return dict.fromkeys(re.findall(r'"(\w+)"', picked[1]), True)
    block = re.search(
        rf"^(?:export )?(?:interface {name}(?: extends (\w+))? \{{"
        rf"|type {name} = (?:(\w+) & )?\{{)\n(.*?)^\}}([^\n]*)",
        source,
        re.M | re.S,
    )
    assert block, unreadable
    assert block[4] in ("", ";"), (
        f"{unreadable}: it goes on after its fields - {block[4]!r}"
    )
    base = block[1] or block[2]
    own = {
        field: mark == "?"
        for field, mark in re.findall(r"^  (\w+)(\??):", block[3], re.M)
    }
    return (_fields(source, base) if base else {}) | own


def _file(schema: type[BaseModel]) -> str:
    """``work/schemas.py`` for a class of ``app.modules.work.schemas``."""
    return schema.__module__.removeprefix("app.modules.").replace(".", "/") + ".py"


def test_every_type_of_the_client_and_every_schema_is_placed():
    source = _CLIENT.read_text("utf-8")
    declared = set(re.findall(r"^(?:export )?(?:interface|type) (\w+)", source, re.M))
    shaped = declared - set(_unions(source))
    served = {
        name
        for name, cls in vars(schemas).items()
        if inspect.isclass(cls)
        and issubclass(cls, BaseModel)
        and cls.__module__ == schemas.__name__
    }
    assert "WorkStep" in shaped, "did the client move?"
    assert "StepRead" in served, "did the schemas move?"
    paired = {
        cls.__name__ for cls, _ in _PAIRS.values() if cls.__module__ == schemas.__name__
    }
    listed = set(_NO_CLIENT_TYPE)
    in_client = set(_PAIRS) | set(_CLIENT_ONLY)
    in_schemas = paired | listed
    problems = (
        [
            f"work.ts declares {name}: pair it in _PAIRS or list it in _CLIENT_ONLY"
            for name in sorted(shaped - in_client)
        ]
        + [
            f"{name} is gone from work.ts: remove it from _PAIRS / _CLIENT_ONLY"
            for name in sorted(in_client - shaped)
        ]
        + [
            f"work/schemas.py declares {name}: pair it in _PAIRS "
            "or list it in _NO_CLIENT_TYPE"
            for name in sorted(served - in_schemas)
        ]
        + [
            f"{name} is gone from work/schemas.py: "
            "remove it from _PAIRS / _NO_CLIENT_TYPE"
            for name in sorted(in_schemas - served)
        ]
        + [
            f"{name} is both paired in _PAIRS and listed in _CLIENT_ONLY"
            for name in sorted(set(_PAIRS) & set(_CLIENT_ONLY))
        ]
        + [
            f"{name} is both paired in _PAIRS and listed as having no pair"
            for name in sorted(paired & listed)
        ]
    )
    assert problems == [], "\n" + "\n".join(problems)


def test_the_fields_of_the_client_are_the_fields_of_the_schemas():
    source = _CLIENT.read_text("utf-8")
    whole = {name for name, (_, how) in _PAIRS.items() if how == _WHOLE}
    assert set(_KNOWN_DRIFT) <= whole, "_KNOWN_DRIFT names a type not held whole"
    problems = []
    for interface, (schema, how) in _PAIRS.items():
        assert how in (_WHOLE, _PART), f"{interface}: {how!r} is not a way to hold it"
        client = set(_fields(source, interface))
        backend = set(schema.model_fields)
        there = f"{schema.__name__} of {_file(schema)}"
        problems += [
            f"{interface}.{field} is in work.ts, {there} does not have it"
            for field in sorted(client - backend)
        ]
        if how == _PART:
            continue
        known = _KNOWN_DRIFT.get(interface, set())
        problems += [
            f"{schema.__name__}.{field} is in {_file(schema)}, "
            f"{interface} of work.ts does not declare it"
            for field in sorted(backend - client - known)
        ]
        problems += [
            f"{interface}.{field} is not a field only {there} has: "
            "remove it from _KNOWN_DRIFT"
            for field in sorted(known - (backend - client))
        ]
    assert problems == [], "\n" + "\n".join(problems)


def test_a_field_may_be_absent_only_where_the_schema_lets_it():
    source = _CLIENT.read_text("utf-8")
    named = _BODIES | _PARTIAL | set(_OPTIONAL_KEPT)
    assert named <= set(_PAIRS), f"not in _PAIRS: {sorted(named - set(_PAIRS))}"
    problems = []
    for interface, (schema, _) in _PAIRS.items():
        if interface in _PARTIAL:
            continue
        fields = _fields(source, interface)
        optional = {field for field, absent in fields.items() if absent}
        there = f"{schema.__name__} of {_file(schema)}"
        if interface in _BODIES:
            required = {
                name
                for name, field in schema.model_fields.items()
                if field.is_required()
            }
            problems += [
                f"{interface}.{field} may be absent in work.ts, {there} requires it"
                for field in sorted(required - (set(fields) - optional))
            ]
            continue
        kept = set(_OPTIONAL_KEPT.get(interface, {}))
        problems += [
            f"{interface}.{field} is optional in work.ts, {there} always serves "
            "it: drop the '?' (null is a value, not an absence)"
            for field in sorted(optional - kept)
        ]
        problems += [
            f"{interface}.{field} is not optional in work.ts: "
            "remove it from _OPTIONAL_KEPT"
            for field in sorted(kept - optional)
        ]
    assert problems == [], "\n" + "\n".join(problems)


def test_the_unions_of_the_client_have_the_values_of_the_literals():
    unions = _unions(_CLIENT.read_text("utf-8"))
    literals = _literals()
    assert "StepState" in unions, "did the client move?"
    assert "StepState" in literals, "did the schemas move?"
    pairs = {
        name: _UNION_RENAMED.get(name, name)
        for name in unions
        if name not in _UNION_ONLY
    }
    unpaired = set(literals) - set(pairs.values())
    problems = (
        [
            f"{name} is not a union of work.ts: "
            "remove it from _UNION_RENAMED / _UNION_ONLY"
            for name in sorted((set(_UNION_RENAMED) | set(_UNION_ONLY)) - set(unions))
        ]
        + [
            f"{name} is in both _UNION_RENAMED and _UNION_ONLY"
            for name in sorted(set(_UNION_RENAMED) & set(_UNION_ONLY))
        ]
        + [
            f"work/schemas.py declares the Literal {name} and no union of work.ts "
            "pairs with it: name the pair in _UNION_RENAMED, take the union out "
            "of _UNION_ONLY or list the Literal in _LITERAL_ONLY"
            for name in sorted(unpaired - set(_LITERAL_ONLY))
        ]
        + [
            f"{name} is not a Literal of work/schemas.py without a union: "
            "remove it from _LITERAL_ONLY"
            for name in sorted(set(_LITERAL_ONLY) - unpaired)
        ]
    )
    for union, literal in pairs.items():
        if literal not in literals:
            problems.append(
                f"work.ts declares the union {union} and work/schemas.py has no "
                f"Literal {literal}: name the pair in _UNION_RENAMED "
                "or list the union in _UNION_ONLY"
            )
            continue
        client, backend = set(unions[union]), set(literals[literal])
        problems += [
            f'{union} of work.ts has "{value}", {literal} of work/schemas.py does not'
            for value in sorted(client - backend)
        ]
        problems += [
            f'{literal} of work/schemas.py has "{value}", {union} of work.ts does not'
            for value in sorted(backend - client)
        ]
    assert problems == [], "\n" + "\n".join(problems)
