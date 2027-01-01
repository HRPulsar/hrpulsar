"""Audit coverage scanner — every mutating recruitment service function
must be either in AUDITED or AUDIT_EXEMPT. Mirrors the billing coverage
scanner in ``tests/unit/ee/test_billing_coverage.py``, which reuses the
source-reading helpers below (the enterprise test may import core; this
file never imports ``ee``).
"""

import ast
import importlib
import importlib.util
from collections.abc import Collection, Iterable, Iterator, Mapping
from functools import cache
from pathlib import Path

import app
from app.modules.recruitment.audit_registry import AUDIT_EXEMPT, AUDITED

MUTATION_PATTERNS = {"db.add", "db.delete", "await db.commit", "setattr"}

BACKEND_ROOT = Path(app.__file__).resolve().parents[1]

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)

# FastAPI keeps the function its route decorator received, so a wrapper set
# on the module attribute afterwards never runs for a request. A route
# handler is therefore nothing a ``module:function`` key can bill or audit.
# The decorator counts only on a receiver named ``…router``: ``@cache.get(…)``
# on a service function does not make it a route.
ROUTE_DECORATORS = {
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    "trace",
    "websocket",
    "api_route",
}


# ---------------------------------------------------------------------------
# Source reading — shared with the billing coverage scanner. Nothing here
# imports the module it reads.
# ---------------------------------------------------------------------------


def source_path(module_path: str) -> Path:
    """The file behind a dotted module path."""
    base = BACKEND_ROOT.joinpath(*module_path.split("."))
    package_init = base / "__init__.py"
    return package_init if package_init.is_file() else base.with_suffix(".py")


def module_path_of(path: Path) -> str:
    """The dotted module path of a file under the backend root."""
    parts = path.relative_to(BACKEND_ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def discover_modules(package: str) -> list[str]:
    """Every module under ``package``, whatever its file is called.

    HRP-1384: both scans used to pick their modules by file name — a
    hand-written list here, ``service.py`` / ``*_service.py`` in billing —
    so a function moved into any other file dropped out of coverage with
    every test green.
    """
    root = source_path(package).parent
    return sorted(module_path_of(path) for path in root.rglob("*.py"))


@cache
def _parse(path: Path) -> tuple[str, ast.Module]:
    source = path.read_text(encoding="utf-8")
    return source, ast.parse(source)


def _walk_outside(tree: ast.AST, inside: tuple[type, ...]) -> Iterator[ast.AST]:
    """``ast.walk`` that yields ``inside`` nodes without descending into them."""
    todo = [tree]
    while todo:
        for child in ast.iter_child_nodes(todo.pop()):
            yield child
            if not isinstance(child, inside):
                todo.append(child)


@cache
def _module_level_nodes(
    module_path: str,
) -> tuple[ast.FunctionDef | ast.AsyncFunctionDef, ...]:
    _, tree = _parse(source_path(module_path))
    return tuple(
        node
        for node in _walk_outside(tree, (*_FUNCTIONS, ast.ClassDef))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


@cache
def module_level_defs(
    module_path: str,
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Functions that become attributes of the module.

    A ``module:function`` key can name nothing else: the wrapper is set on
    ``getattr(module, name)``, which reaches neither a method nor a closure.
    """
    return {node.name: node for node in _module_level_nodes(module_path)}


def _is_route_handler(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in ROUTE_DECORATORS
        and isinstance(decorator.func.value, ast.Name)
        and decorator.func.value.id.endswith("router")
        for decorator in node.decorator_list
    )


@cache
def service_functions(module_path: str) -> dict[str, str]:
    """``name -> source`` of every function a coverage scan asks about.

    Public, async, module-level, and not a route handler — picked by what
    the file contains, not by what the file is called.
    """
    source, _ = _parse(source_path(module_path))
    return {
        name: ast.get_source_segment(source, node) or ""
        for name, node in module_level_defs(module_path).items()
        if isinstance(node, ast.AsyncFunctionDef)
        and not name.startswith("_")
        and not _is_route_handler(node)
    }


@cache
def unaddressable_functions(module_path: str) -> tuple[tuple[str, int, str], ...]:
    """``(name, line, source)`` of public async functions no key can name.

    Methods and closures. The scans read module-level functions only, and
    a mutating function hidden in a class or inside another function can be
    neither declared nor wrapped — so each scan also asks that none of
    these mutates under a public name.
    """
    source, tree = _parse(source_path(module_path))
    reachable = {id(node) for node in _module_level_nodes(module_path)}
    return tuple(
        (node.name, node.lineno, ast.get_source_segment(source, node) or "")
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and not node.name.startswith("_")
        and id(node) not in reachable
        and not _is_route_handler(node)
    )


def keys_outside_their_module(keys: Iterable[str]) -> list[str]:
    """Keys whose function is not a module-level ``def`` in the file the key names."""
    return sorted(
        key
        for key in keys
        if key.rpartition(":")[2] not in module_level_defs(key.rpartition(":")[0])
    )


def wrapped_names(*registries: Mapping[str, Iterable[tuple]]) -> dict[str, set[str]]:
    """``module -> wrapped function names`` across AUDITED-shaped registries."""
    result: dict[str, set[str]] = {}
    for registry in registries:
        for module_path, entries in registry.items():
            result.setdefault(module_path, set()).update(e[0] for e in entries)
    return result


def _split_modules(tree: ast.Module) -> tuple[str, ...]:
    """The modules a delegating namespace forwards to (``_SPLIT_MODULES``)."""
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(
                isinstance(target, ast.Name) and target.id == "_SPLIT_MODULES"
                for target in targets
            ):
                return tuple(ast.literal_eval(node.value))
    return ()


def _with_facades(
    roots: Iterable[Path], wrapped: Mapping[str, Collection[str]]
) -> dict[str, set[str]]:
    """``wrapped`` plus the delegating namespaces found under ``roots``.

    A module with ``__getattr__`` and ``_SPLIT_MODULES`` (``recruitment.service``,
    ``talent_market.service``) hands out the functions of its split modules.
    It holds no key of its own, yet a name taken from it while a module
    loads is the same bare original.

    Limit: a facade is recognised by that pair alone. A namespace that
    delegates in any other way is not seen here.
    """
    result = {module_path: set(names) for module_path, names in wrapped.items()}
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            split = _split_modules(_parse(path)[1])
            module_path = module_path_of(path)
            if split and "__getattr__" in module_level_defs(module_path):
                result.setdefault(module_path, set()).update(
                    name for module in split for name in wrapped.get(module, ())
                )
    return result


def _package(path: Path) -> str:
    module_path = module_path_of(path)
    return module_path if path.name == "__init__.py" else module_path.rpartition(".")[0]


def _import_time_nodes(tree: ast.Module) -> Iterator[ast.AST]:
    """Everything evaluated while the module loads.

    The code outside function bodies plus, for every function defined
    there, its decorators, argument defaults and annotations (FastAPI reads
    a route's annotations when the decorator runs).
    """
    for node in _walk_outside(tree, _FUNCTIONS):
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for part in (*node.decorator_list, node.args, node.returns):
                if part is not None:
                    yield part
                    yield from _walk_outside(part, (ast.Lambda,))


def _import_time_imports(path: Path) -> Iterator[tuple[ast.ImportFrom, str]]:
    """A file's import-time ``from … import …`` statements and the module each reads."""
    for node in _walk_outside(_parse(path)[1], _FUNCTIONS):
        if isinstance(node, ast.ImportFrom):
            yield (
                node,
                importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), _package(path)
                ),
            )


def by_name_imports(
    roots: Iterable[Path], wrapped: Mapping[str, Collection[str]]
) -> list[str]:
    """Import-time ``from <module> import <wrapped function>`` statements.

    Such a name is bound when the importing module loads. Loaded before the
    wrappers are registered, it keeps the bare original for good, and calls
    through it are neither billed nor audited. ``import *`` binds the same
    names; a delegating namespace hands out the same originals. An import
    inside a function body resolves at call time, so it is left alone.
    """
    roots = list(roots)
    wrapped = _with_facades(roots, wrapped)
    hits: list[str] = []
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            for node, origin in _import_time_imports(path):
                names = sorted(
                    alias.name
                    for alias in node.names
                    if alias.name in wrapped.get(origin, ())
                    or (alias.name == "*" and wrapped.get(origin))
                )
                if names:
                    hits.append(
                        f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} "
                        f"from {origin} import {', '.join(names)}"
                    )
    return sorted(hits)


def _module_aliases(path: Path) -> dict[str, str]:
    """``local name -> dotted path`` for a file's import-time imports.

    Only names bound by an import statement: an alias rebound to another
    name (``svc = service``) is not followed.
    """
    aliases: dict[str, str] = {}
    for node in _walk_outside(_parse(path)[1], _FUNCTIONS):
        if isinstance(node, ast.Import):
            for alias in node.names:
                # ``import a.b`` binds ``a``; ``import a.b as c`` binds ``c`` to ``a.b``.
                top = alias.name.partition(".")[0]
                aliases[alias.asname or top] = alias.name if alias.asname else top
    for node, origin in _import_time_imports(path):
        for alias in node.names:
            aliases[alias.asname or alias.name] = f"{origin}.{alias.name}"
    return aliases


def import_time_references(
    roots: Iterable[Path], wrapped: Mapping[str, Collection[str]]
) -> list[str]:
    """Import-time ``module.function`` references to a wrapped function.

    A module-level alias or table, a decorator argument, an argument
    default or annotation (``Depends(service.create_x)``) is evaluated
    while the module loads — before the wrappers are registered — and
    keeps the bare original exactly as a by-name import does.

    Limits, these still slip through: an alias rebound to another name
    (``svc = service``, then ``svc.f``), ``getattr(module, "name")`` and
    ``importlib.import_module("…")`` by string, the default of a
    module-level lambda (``lambda f=service.create_x: …``), and an
    annotation written as a string.
    """
    roots = list(roots)
    wrapped = _with_facades(roots, wrapped)
    hits: set[str] = set()
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            aliases = _module_aliases(path)
            for node in _import_time_nodes(_parse(path)[1]):
                parts: list[str] = []
                value = node
                while isinstance(value, ast.Attribute):
                    parts.append(value.attr)
                    value = value.value
                if not parts or not isinstance(value, ast.Name):
                    continue
                if value.id not in aliases:
                    continue
                *module_parts, name = [aliases[value.id], *reversed(parts)]
                module_path = ".".join(module_parts)
                if name in wrapped.get(module_path, ()):
                    hits.add(
                        f"{path.relative_to(BACKEND_ROOT)}:{node.lineno} "
                        f"{module_path}.{name}"
                    )
    return sorted(hits)


# ---------------------------------------------------------------------------
# Audit scan
# ---------------------------------------------------------------------------

SERVICE_MODULES = discover_modules("app.modules.recruitment")

# The hand-written list the scan read before auto-discovery (HRP-1384) —
# kept as a floor, so a discovery that finds nothing cannot pass by
# scanning nothing.
LEGACY_SERVICE_MODULES = [
    "app.modules.recruitment.service",
    # project-review #7 split of the former god-service:
    "app.modules.recruitment.common",
    "app.modules.recruitment.vacancy_service",
    "app.modules.recruitment.vacancy_profile_service",
    "app.modules.recruitment.candidate_service",
    "app.modules.recruitment.assessment_service",
    "app.modules.recruitment.interview_service",
    "app.modules.recruitment.consent_service",
    "app.modules.recruitment.report_service",
    "app.modules.recruitment.settings_service",
    "app.modules.recruitment.gdpr_service",
    "app.modules.recruitment.audit_service",
    "app.modules.recruitment.onboarding_service",
    "app.modules.recruitment.share_service",
    # HRP-204: resume-only / top-up / bulk AI analysis.
    "app.modules.recruitment.resume_analysis_service",
]


def _audited_keys() -> set[str]:
    result: set[str] = set()
    for module_path, entries in AUDITED.items():
        for func_name, _ in entries:
            result.add(f"{module_path}:{func_name}")
    return result


def _is_read_only(func_name: str, func_source: str) -> bool:
    if func_name.startswith(("list_", "get_", "search_")):
        return True
    return all(pattern not in func_source for pattern in MUTATION_PATTERNS)


class TestAuditCoverage:
    def test_discovery_covers_the_legacy_list(self):
        """Auto-discovery must never scan less than the hand-written list."""
        missing = sorted(set(LEGACY_SERVICE_MODULES) - set(SERVICE_MODULES))
        assert missing == [], (
            "Recruitment modules dropped out of the audit scan: " + ", ".join(missing)
        )

    def test_all_mutating_functions_declared(self):
        audited = _audited_keys()
        missing: list[str] = []

        for module_path in SERVICE_MODULES:
            for func_name, func_source in service_functions(module_path).items():
                key = f"{module_path}:{func_name}"
                if key in audited or key in AUDIT_EXEMPT:
                    continue
                if _is_read_only(func_name, func_source):
                    continue
                missing.append(key)

        assert missing == [], (
            "Mutating recruitment functions without audit declaration:\n"
            + "\n".join(f"  - {m}" for m in sorted(missing))
            + "\n\nAdd to AUDITED or AUDIT_EXEMPT in audit_registry.py."
        )

    def test_no_mutating_function_beyond_a_key(self):
        """HRP-1384: a method or a closure cannot be declared or wrapped.

        The scan above reads module-level functions only, so a public
        async method or closure that mutates would pass it unseen.
        """
        hits = sorted(
            f"{module_path}:{name} (line {line})"
            for module_path in SERVICE_MODULES
            for name, line, source in unaddressable_functions(module_path)
            if not _is_read_only(name, source)
        )
        assert hits == [], (
            "Mutating public async methods or closures no audit key can name:\n"
            + "\n".join(f"  - {hit}" for hit in hits)
            + "\n\nMake it a module-level function and declare it in AUDITED "
            "or AUDIT_EXEMPT, or give it a private name."
        )

    def test_keys_name_the_defining_file(self):
        """HRP-1384: the audit wrapper is set on the module the key names.

        Move a function to another file, leave a re-export behind, and the
        key still resolves — but the wrapper now sits on the re-export, so
        every call through the new module goes unaudited.
        """
        strays = keys_outside_their_module(_audited_keys() | AUDIT_EXEMPT)
        assert strays == [], (
            "Audit keys that do not name the file defining the function:\n"
            + "\n".join(f"  - {key}" for key in strays)
            + "\n\nMove the key with the function, in the same commit, and "
            "leave no re-export behind."
        )

    def test_audited_functions_not_imported_by_name(self):
        """HRP-1384: a by-name import can keep the unwrapped original."""
        hits = by_name_imports([BACKEND_ROOT / "app"], wrapped_names(AUDITED))
        assert hits == [], (
            "Audited functions imported by name at import time:\n"
            + "\n".join(f"  - {hit}" for hit in hits)
            + "\n\nImport the module and call `module.function(...)`, or "
            "import inside the function that calls it."
        )

    def test_audited_functions_not_referenced_at_import_time(self):
        """HRP-1384: ``alias = module.function`` at import time keeps the original too."""
        hits = import_time_references([BACKEND_ROOT / "app"], wrapped_names(AUDITED))
        assert hits == [], (
            "Audited functions referenced while a module loads:\n"
            + "\n".join(f"  - {hit}" for hit in hits)
            + "\n\nA module-level alias or table, a decorator argument and an "
            "argument default or annotation are evaluated before the wrappers "
            "are registered. Refer to the function inside a function body."
        )

    def test_audited_functions_exist(self):
        for module_path, entries in AUDITED.items():
            module = importlib.import_module(module_path)
            for func_name, _ in entries:
                assert hasattr(module, func_name), (
                    f"AUDITED references {module_path}.{func_name} but it does not exist"
                )

    def test_exempt_functions_exist(self):
        for key in AUDIT_EXEMPT:
            module_path, func_name = key.rsplit(":", 1)
            module = importlib.import_module(module_path)
            assert getattr(module, func_name, None) is not None, (
                f"AUDIT_EXEMPT references {key} but it does not exist"
            )

    def test_no_overlap(self):
        audited = _audited_keys()
        overlap = audited & AUDIT_EXEMPT
        assert overlap == set(), (
            f"Functions in both AUDITED and AUDIT_EXEMPT: {overlap}"
        )
