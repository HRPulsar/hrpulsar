"""Structural ratchets (HRP-1390): today's shape is pinned and may only shrink.

Every check reads the sources with ``ast`` and compares what it finds with an
explicit list in this file. Keys are ``<path>`` or ``<path>::<detail>``,
values are counts (line counts for functions). A check fails both ways:

(a) something new or grown -> fix the code; the message names the allowed way;
(b) a listed entry that went down -> lower or delete it here, so the list
    can only shrink.

This file syncs to the public repo, which ships without ``backend/ee``: it
scans ``backend/app`` only. Everything naming an ``ee/`` path lives in
``tests/unit/ee/test_architecture_guards_ee.py`` and reuses the scans below.

Known limits:

- imports are read from ``import`` statements: ``importlib.import_module(...)``
  and attribute access on an imported module (``tasks._helper``) are not seen;
- dispatch is found by attribute name, so a Celery signature built with
  ``.s()`` / ``.si()`` and sent some other way is not seen (none today);
- a route is a ``@<router>.<method>(...)`` decorator: ``router.add_api_route()``
  (a call, not a decorator; none today), a router whose variable name lacks
  ``router`` (none today), and ``@router.head`` / ``@router.options`` (no
  response body) are not seen;
- two functions with the same name in one scope share a pin (the longer one);
- the credential resolvers are found by their name - as a name, an
  attribute, or an import under another name: one reached through
  ``getattr(providers, "...")`` or a name built at run time is not seen
  (none today);
- for the same reason anything else spelt like one of them is counted too -
  ``self.resolve_credentials()`` of an unrelated class fails the check, and
  the message's advice about ``resolve_dispatch()`` does not apply to it
  (none today). Give that other thing another name: the pinned lists are not
  for it;
- the visibility parameter is found by its name in a ``def``: one called
  something else (``visible``), a lambda's, a class field (a dataclass or
  schema attribute with a default), and a caller that passes ``None`` itself
  are not seen.
"""

import ast
from collections import Counter
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import NamedTuple

import pytest

BACKEND = Path(__file__).resolve().parents[2]

# The one sanctioned place that talks to Celery directly.
TASK_ENQUEUE = "app/core/task_enqueue.py"
MAX_FUNCTION_LINES = 200
# A pinned function may get shorter without touching the list, but only by
# this much: past it the pin must come down, or the function could silently
# grow back to its old length.
FUNCTION_SHRINK_SLACK = 20
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "api_route"}
# Counted as attributes, so a call (``task.delay()``) and a reference handed
# on (``asyncio.to_thread(task.delay)``) are both seen.
DISPATCH_ATTRS = {"delay", "apply_async", "send_task"}
# What picks the credentials of a model call (HRP-1401), each name with the
# file that defines it: a rename there must not leave the ratchets counting
# nothing. Counted as names, attributes and imports under another name, so a
# call and a reference handed on are both seen.
CREDENTIAL_RESOLVERS = {
    "resolve_generation_target": "app/modules/ai/providers.py",
    "resolve_generation_target_sync": "app/modules/ai/providers.py",
}
# The runtime's step that passes a caller's own model on to a resolver.
CREDENTIAL_STEP = {"resolve_credentials": "app/modules/ai/runtime.py"}
TRACKED_NAMES = {**CREDENTIAL_RESOLVERS, **CREDENTIAL_STEP}
# The one module allowed to use the resolvers; the rest go through its
# runtime.py.
AI_MODULE = "app/modules/ai/"
# Whose rows the viewer may see. ``None`` means everyone's, so leaving the
# argument out must be an error, not a wider answer.
VISIBILITY_PARAMETER = "visible_employee_ids"


class Facts(NamedTuple):
    imports: list[tuple[str, str]]  # (path, full dotted path of what is imported)
    dispatches: Counter[str]  # path -> uses of a DISPATCH_ATTRS attribute
    bare_routes: dict[str, list[str]]  # path -> "GET /x handler", no response
    function_lines: dict[str, int]  # path::qualified.name -> lines
    name_uses: Counter[tuple[str, str]]  # (path, TRACKED_NAMES name) -> uses
    # path::qualified.name of a function whose VISIBILITY_PARAMETER ...
    visibility_taken: list[str]  # ... is there at all
    visibility_defaulted: list[str]  # ... has a default
    visibility_positional: Counter[str]  # ... can be passed by position


def _has_declared_response(
    route: ast.Call, handler: ast.FunctionDef | ast.AsyncFunctionDef
) -> bool:
    keywords = {kw.arg: kw.value for kw in route.keywords}
    if "response_model" in keywords or "response_class" in keywords:
        return True
    if "status_code" in keywords and "204" in ast.unparse(keywords["status_code"]):
        return True
    annotation = ast.unparse(handler.returns) if handler.returns else "None"
    # FastAPI builds the response model from a typed return annotation.
    return annotation not in ("None", "Any") and not annotation.startswith(
        ("dict", "list[dict")
    )


def _visibility_parameter(args: ast.arguments) -> tuple[bool, bool] | None:
    """(has a default, can be passed by position) of VISIBILITY_PARAMETER.

    None when the function does not take it."""
    positional = [a.arg for a in (*args.posonlyargs, *args.args)]
    if VISIBILITY_PARAMETER in positional:
        # Defaults belong to the last parameters.
        from_end = len(positional) - positional.index(VISIBILITY_PARAMETER)
        return from_end <= len(args.defaults), True
    named = {
        a.arg: default
        for a, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    }
    if VISIBILITY_PARAMETER not in named:
        return None
    return named[VISIBILITY_PARAMETER] is not None, False


def _is_route(decorator: ast.expr) -> bool:
    if not (
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in HTTP_METHODS
    ):
        return False
    base = ast.unparse(decorator.func.value)
    return "router" in base or base == "app"


@cache
def scan(base: str) -> Facts:
    """One pass over every module under ``backend/<base>``.

    Only the facts are cached - the syntax trees are dropped file by file.
    Relative imports are resolved. ``from a.b import c`` is the target
    ``a.b.c``; ``import a.b`` is ``a.b``.
    """
    facts = Facts([], Counter(), {}, {}, Counter(), [], [], Counter())

    def visit(node: ast.AST, path: str, package: list[str], scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(child, ast.Import):
                facts.imports.extend((path, alias.name) for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                # ``from m import <name> as other``: what ``other`` is used for
                # is not seen, so the import itself is the use. Imported under
                # its own name, its uses are seen and the import adds nothing.
                for alias in child.names:
                    renamed = alias.asname not in (None, alias.name)
                    if renamed and alias.name in TRACKED_NAMES:
                        facts.name_uses[path, alias.name] += 1
                up = package[: len(package) - child.level + 1] if child.level else []
                module = ".".join([*up, *([child.module] if child.module else [])])
                facts.imports.extend(
                    (path, f"{module}.{alias.name}") for alias in child.names
                )
            elif isinstance(child, ast.Attribute):
                if child.attr in DISPATCH_ATTRS:
                    facts.dispatches[path] += 1
                if child.attr in TRACKED_NAMES:
                    facts.name_uses[path, child.attr] += 1
            elif isinstance(child, ast.Name):
                if child.id in TRACKED_NAMES:
                    facts.name_uses[path, child.id] += 1
            elif isinstance(child, ast.ClassDef):
                inner = f"{scope}{child.name}."
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = f"{scope}{child.name}."
                key = f"{path}::{scope}{child.name}"
                lines = (child.end_lineno or child.lineno) - child.lineno + 1
                facts.function_lines[key] = max(lines, facts.function_lines.get(key, 0))
                if visibility := _visibility_parameter(child.args):
                    defaulted, positional = visibility
                    facts.visibility_taken.append(key)
                    if defaulted:
                        facts.visibility_defaulted.append(key)
                    if positional:
                        facts.visibility_positional[key] += 1
                for dec in child.decorator_list:
                    if _is_route(dec) and not _has_declared_response(dec, child):
                        url = ast.unparse(dec.args[0]).strip("'\"") if dec.args else "?"
                        facts.bare_routes.setdefault(path, []).append(
                            f"{dec.func.attr.upper()} {url} {child.name}"
                        )
            visit(child, path, package, inner)

    for py in sorted((BACKEND / base).rglob("*.py")):
        path = py.relative_to(BACKEND).as_posix()
        tree = ast.parse(py.read_text(encoding="utf-8"))
        visit(tree, path, path.split("/")[:-1], "")
    return facts


def _under(target: str, package: str) -> bool:
    return f"{target}.".startswith(f"{package}.")


def owner(dotted: str) -> str | None:
    """Boundary a dotted path belongs to; None for third-party code."""
    parts = dotted.split(".")
    if parts[0] == "ee":
        return "ee"
    if parts[0] != "app":
        return None
    if parts[1:2] == ["modules"] and len(parts) > 2:
        return f"modules/{parts[2]}"
    return "core" if parts[1:2] == ["core"] else "app"


def core_imports_of_modules(base: str) -> Counter[str]:
    """Names ``app/core`` imports from ``app.modules``."""
    return Counter(
        f"{path}::{target}"
        for path, target in scan(base).imports
        if path.startswith("app/core/") and _under(target, "app.modules")
    )


def private_imports(base: str) -> Counter[str]:
    """``_private`` names (or modules) imported across a boundary.

    Boundaries: each ``app/modules/<name>``, ``app/core``, ``ee`` and the
    rest of ``app``.
    """
    return Counter(
        f"{path}::{target}"
        for path, target in scan(base).imports
        if owner(target)
        not in (None, owner(path.removesuffix(".py").replace("/", ".")))
        and any(part.startswith("_") for part in target.split("."))
    )


def direct_dispatches(base: str) -> Counter[str]:
    """Uses of ``.delay`` / ``.apply_async`` / ``.send_task`` per file.

    ``enqueue_task`` itself is the one place allowed to have them.
    """
    return Counter(
        {p: n for p, n in scan(base).dispatches.items() if p != TASK_ENQUEUE}
    )


def routes_without_response_model(base: str) -> dict[str, list[str]]:
    """Per file, the routes whose response shape is declared nowhere."""
    return scan(base).bare_routes


def long_functions(base: str) -> dict[str, int]:
    """``path::qualified.name`` -> lines, for functions over the limit."""
    return {
        key: lines
        for key, lines in scan(base).function_lines.items()
        if lines > MAX_FUNCTION_LINES
    }


def demo_imports(base: str) -> Counter[str]:
    """Names imported from ``app.modules.demo`` outside it, bar ``demo.utils``."""
    return Counter(
        f"{path}::{target}"
        for path, target in scan(base).imports
        if not path.startswith("app/modules/demo/")
        and _under(target, "app.modules.demo")
        and not _under(target, "app.modules.demo.utils")
    )


def _uses_outside_ai(base: str, names: Mapping[str, str]) -> Counter[str]:
    found: Counter[str] = Counter()
    for (path, name), uses in scan(base).name_uses.items():
        if name in names and not path.startswith(AI_MODULE):
            found[path] += uses
    return found


def credential_resolver_uses(base: str) -> Counter[str]:
    """Uses of the credential resolvers per file, outside ``app/modules/ai``."""
    return _uses_outside_ai(base, CREDENTIAL_RESOLVERS)


def credential_step_uses(base: str) -> Counter[str]:
    """Uses of ``resolve_credentials`` per file, outside ``app/modules/ai``."""
    return _uses_outside_ai(base, CREDENTIAL_STEP)


def assert_defined(names: Mapping[str, str], *, name: str) -> None:
    """Fail when a counted name is gone from the file said to define it.

    The ratchets count uses by name: after a rename every pinned entry
    reads as stale, and once the entries are deleted as the message asks,
    the check counts nothing and stays green.
    """
    defined = scan("app").function_lines
    gone = sorted(
        f"{home}::{function}"
        for function, home in names.items()
        if f"{home}::{function}" not in defined
    )
    assert not gone, (
        f"{name} names functions that are not defined there any more: {gone}. "
        "Uses are counted by name, so the ratchet would count nothing: give "
        f"{name} the new name and file before touching the pinned list."
    )


def assert_ratchet(
    actual: Mapping[str, int],
    pinned: Mapping[str, int],
    *,
    name: str,
    what: str,
    instead: str,
    slack: int = 0,
    found: Mapping[str, list[str]] | None = None,
) -> None:
    """Fail on anything above its pin, and on a pin that is no longer met.

    ``name`` is the list to edit, ``what`` the thing counted, ``instead`` the
    allowed way; ``found`` names the items behind each count, to print for
    the keys that grew. An entry whose file is gone is stale too - except in
    a tree without ``backend/ee`` (the public repo), where a file may simply
    not be shipped: there the entry is skipped, the monorepo run still
    catches it.
    """
    grown = {k: n for k, n in actual.items() if n > pinned.get(k, 0)}
    listing = f" Found there: { {k: found[k] for k in grown} }." if found else ""
    assert not grown, (
        f"New or grown {what}: {grown} (pinned in {name}: "
        f"{ {k: pinned.get(k, 0) for k in grown} }).{listing} {instead} "
        f"Do not add to {name}: it may only shrink."
    )
    monorepo = (BACKEND / "ee").is_dir()
    stale = {
        k: actual.get(k, 0)
        for k, n in pinned.items()
        if actual.get(k, 0) < n - slack
        and (monorepo or (BACKEND / k.partition("::")[0]).exists())
    }
    assert not stale, (
        f"{name} is stale - {what} went down. Lower these entries to the "
        f"numbers shown (delete the ones at 0): {stale}"
    )


# ---------------------------------------------------------------------------
# Pinned state
# ---------------------------------------------------------------------------

# Imports per ``<core file>::<full dotted imported name>``. Most of it is the
# domain seeder living in app/core/seed and the access helpers reading models.
CORE_IMPORTS_MODULES: dict[str, int] = {
    "app/core/access_scope.py::app.modules.auth.dependencies.get_current_user": 1,
    "app/core/access_scope.py::app.modules.auth.models.Role": 1,
    "app/core/access_scope.py::app.modules.auth.models.User": 1,
    "app/core/access_scope.py::app.modules.auth.models.user_roles": 1,
    "app/core/access_scope.py::app.modules.company.models.Division": 1,
    "app/core/access_scope.py::app.modules.company.models.Tenant": 1,
    "app/core/access_scope.py::app.modules.employee.models.Employee": 1,
    "app/core/celery_app.py::app.modules.recruitment.audit_registry.register_audit_hooks": 1,
    "app/core/event_notifications.py::app.modules.notification.service.send_notification": 1,
    "app/core/sections.py::app.modules.auth.dependencies.get_current_user": 1,
    "app/core/sections.py::app.modules.auth.dependencies.resolve_user_from_access_token": 1,
    "app/core/sections.py::app.modules.auth.models.User": 1,
    "app/core/sections.py::app.modules.company.service.get_section_overrides": 1,
    "app/core/sections.py::app.modules.work.access.section_level": 1,
    "app/core/seed/assessments.py::app.modules.assessment.models.Assessment": 1,
    "app/core/seed/assessments.py::app.modules.assessment.models.AssessmentAnswer": 1,
    "app/core/seed/assessments.py::app.modules.assessment.models.AssessmentCompetence": 1,
    "app/core/seed/assessments.py::app.modules.assessment.models.AssessmentParticipant": 1,
    "app/core/seed/assessments.py::app.modules.assessment.models.AssessmentResult": 1,
    "app/core/seed/assessments.py::app.modules.competence.models.Indicator": 1,
    "app/core/seed/catalog.py::app.modules.company.models.SpecializationDivision": 1,
    "app/core/seed/catalog.py::app.modules.dictionary.models.DictionaryItem": 1,
    "app/core/seed/catalog.py::app.modules.position.models.Position": 1,
    "app/core/seed/competences.py::app.modules.competence.models.Competence": 1,
    "app/core/seed/competences.py::app.modules.competence.models.CompetenceGroup": 1,
    "app/core/seed/competences.py::app.modules.competence.models.Indicator": 1,
    "app/core/seed/competences.py::app.modules.competence.models.Material": 1,
    "app/core/seed/context.py::app.modules.assessment.models.AnswerOption": 1,
    "app/core/seed/context.py::app.modules.assessment.models.AnswerScale": 1,
    "app/core/seed/context.py::app.modules.assessment.models.Assessment": 1,
    "app/core/seed/context.py::app.modules.assessment.models.AssessmentStatus": 1,
    "app/core/seed/context.py::app.modules.assessment.models.AssessmentType": 1,
    "app/core/seed/context.py::app.modules.auth.models.Role": 1,
    "app/core/seed/context.py::app.modules.auth.models.User": 1,
    "app/core/seed/context.py::app.modules.company.models.Division": 1,
    "app/core/seed/context.py::app.modules.competence.models.Competence": 1,
    "app/core/seed/context.py::app.modules.competence.models.SkillLevel": 1,
    "app/core/seed/context.py::app.modules.dictionary.models.DictionaryItem": 1,
    "app/core/seed/context.py::app.modules.employee.models.Employee": 1,
    "app/core/seed/context.py::app.modules.position.models.Position": 1,
    "app/core/seed/exams.py::app.modules.exam.models.Exam": 1,
    "app/core/seed/exams.py::app.modules.exam.models.ExamAnswer": 1,
    "app/core/seed/exams.py::app.modules.exam.models.ExamPassMark": 1,
    "app/core/seed/exams.py::app.modules.exam.models.ExamQuestion": 1,
    "app/core/seed/exams.py::app.modules.exam.models.MassExam": 1,
    "app/core/seed/exams.py::app.modules.exam.models.QuestionOption": 1,
    "app/core/seed/org.py::app.modules.auth.models.User": 1,
    "app/core/seed/org.py::app.modules.auth.models.user_roles": 1,
    "app/core/seed/org.py::app.modules.company.models.Division": 1,
    "app/core/seed/org.py::app.modules.employee.models.Compensation": 1,
    "app/core/seed/org.py::app.modules.employee.models.Course": 1,
    "app/core/seed/org.py::app.modules.employee.models.Education": 1,
    "app/core/seed/org.py::app.modules.employee.models.Employee": 1,
    "app/core/seed/org.py::app.modules.employee.models.EmployeeEvent": 1,
    "app/core/seed/org.py::app.modules.employee.models.PreviousEmployment": 1,
    "app/core/seed/org.py::app.modules.employee.models.WorkExperience": 1,
    "app/core/seed/pdps.py::app.modules.assessment.models.PDP": 1,
    "app/core/seed/pdps.py::app.modules.assessment.models.PDPComment": 1,
    "app/core/seed/pdps.py::app.modules.assessment.models.PDPItem": 1,
    "app/core/seed/pdps.py::app.modules.assessment.models.PDPItemMaterial": 1,
    "app/core/seed/populate.py::app.modules.auth.models.User": 1,
    "app/core/seed/ref_data.py::app.modules.assessment.models.AnswerOption": 1,
    "app/core/seed/ref_data.py::app.modules.assessment.models.AnswerScale": 1,
    "app/core/seed/ref_data.py::app.modules.assessment.models.AssessmentStatus": 1,
    "app/core/seed/ref_data.py::app.modules.assessment.models.AssessmentType": 1,
    "app/core/seed/ref_data.py::app.modules.auth.models.Role": 1,
    "app/core/seed/ref_data.py::app.modules.competence.models.SkillLevel": 1,
    "app/core/seed/ref_data.py::app.modules.dictionary.models.DictionaryItem": 1,
    "app/core/seed/talent.py::app.modules.talent_market.models.TalentCandidate": 1,
    "app/core/seed/talent.py::app.modules.talent_market.models.TalentCard": 1,
    "app/core/seed/talent.py::app.modules.talent_market.models.TalentCardCompetence": 1,
    "app/core/seed/talent.py::app.modules.talent_market.models.TalentCardRequirement": 1,
    "app/core/seed/talent.py::app.modules.talent_market.models.TalentCardSpecialization": 1,
    "app/core/task_router.py::app.modules.auth.dependencies.get_current_user": 1,
    "app/core/task_router.py::app.modules.auth.models.User": 1,
    "app/core/tasks.py::app.modules.demo.utils.is_demo_tenant_sync": 1,
    "app/core/tasks.py::app.modules.notification.models.EmailLog": 1,
}

# Imports per ``<file>::<full dotted private name>``.
PRIVATE_IMPORTS: dict[str, int] = {
    "app/modules/ai/service.py::app.modules.position.service._position_to_read": 1,
    "app/modules/ai/tasks.py::app.modules.position.service._position_to_read": 1,
    "app/modules/auth/service.py::app.modules.company.service._auto_downgrade_to_employee": 1,
    "app/modules/auth/service.py::app.modules.company.service._compute_pending_downgrades": 1,
    "app/modules/demo/seed.py::app.modules.assessment.pdp_service._attach_default_materials": 1,
    "app/modules/demo/seed.py::app.modules.assessment.pdp_service._create_version_snapshot": 1,
    "app/modules/demo/seed.py::app.modules.recruitment.manager_assessment_service._snapshot_vacancy_scale": 1,
    "app/modules/employee/tasks.py::app.core.tasks._tenant_is_demo_sync": 1,
    "app/modules/notification/service.py::app.core.email_templates._render": 1,
    "app/modules/position/service.py::app.modules.employee.service._resolve_emp_avatars_bulk": 1,
    "app/modules/recruitment/onboarding_service.py::app.modules.demo.seed._build_seed_assessment_rows": 1,
    "app/modules/recruitment/share_service.py::app.core.email_templates._render": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed._build_seed_assessment_rows": 1,
    "app/modules/recruitment/vacancy_service.py::app.modules.talent_market.card_service._compute_candidates_breakdown": 1,
    "app/modules/recruitment/vacancy_service.py::app.modules.talent_market.matching._auto_populate_candidates": 1,
    "app/modules/specialization/service.py::app.modules.employee.service._resolve_emp_avatars_bulk": 1,
    "app/modules/talent_market/card_service.py::app.modules.company.service._get_division": 1,
}

# Uses per file: a call, or a reference handed on. Recruitment tracks progress
# in its own rows; the rest are system sends with no user to notify.
DIRECT_DISPATCH: dict[str, int] = {
    "app/core/email.py": 1,
    "app/modules/data_import/tasks.py": 2,
    "app/modules/employee/tasks.py": 1,
    "app/modules/recruitment/candidate_service.py": 1,
    "app/modules/recruitment/gdpr_service.py": 1,
    "app/modules/recruitment/interview_service.py": 3,
    "app/modules/recruitment/question_service.py": 1,
    "app/modules/recruitment/report_service.py": 1,
    "app/modules/recruitment/resume_analysis_service.py": 2,
    "app/modules/recruitment/routers/assessments.py": 1,
    "app/modules/recruitment/vacancy_service.py": 1,
}

# Routes per file. Existing ones are migrated only when a task touches them:
# adding response_model to a route silently drops every undeclared field.
ROUTES_WITHOUT_RESPONSE_MODEL: dict[str, int] = {
    "app/core/load_test_routes.py": 2,
    "app/core/task_router.py": 1,
    "app/modules/ai/router.py": 4,
    "app/modules/ai_competence_generation/router.py": 1,
    "app/modules/analytics/router.py": 13,
    "app/modules/assessment/router.py": 8,
    "app/modules/auth/router.py": 6,
    "app/modules/company/router.py": 1,
    "app/modules/competence/router.py": 4,
    "app/modules/employee/router.py": 1,
    "app/modules/exam/router.py": 5,
    "app/modules/notification/router.py": 7,
    "app/modules/position/router.py": 1,
    "app/modules/public_api/router.py": 15,
    "app/modules/public_check/e2e_seed.py": 4,
    "app/modules/recruitment/manager_assessment_router.py": 32,
    "app/modules/recruitment/routers/assessments.py": 10,
    "app/modules/recruitment/routers/candidates.py": 8,
    "app/modules/recruitment/routers/consents.py": 2,
    "app/modules/recruitment/routers/e2e_seed.py": 4,
    "app/modules/recruitment/routers/interviews.py": 9,
    "app/modules/recruitment/routers/onboarding.py": 2,
    "app/modules/recruitment/routers/reports.py": 2,
    "app/modules/recruitment/routers/vacancies.py": 8,
    "app/modules/recruitment/settings_router.py": 3,
    "app/modules/specialization/router.py": 1,
    "app/modules/storage/router.py": 2,
    "app/modules/talent_market/router.py": 1,
    "app/modules/work/router.py": 2,
}

# Lines per ``<file>::<qualified name>``, from the ``def`` line to the last
# line of the body.
LONG_FUNCTIONS: dict[str, int] = {
    "app/core/seed/competences.py::seed_competences": 285,
    "app/modules/ai_competence_generation/service.py::list_context_options": 215,
    "app/modules/analytics/hr_metrics.py::hr_metrics": 254,
    "app/modules/analytics/service.py::my_loop": 382,
    "app/modules/assessment/group_analytics.py::get_group_analytics": 278,
    "app/modules/assessment/service.py::_recompute_assessment_results": 218,
    "app/modules/assessment/service.py::get_detailed_results": 418,
    "app/modules/competence/ai_materials.py::generate_materials": 204,
    "app/modules/data_import/tasks.py::run_import_task": 321,
    "app/modules/demo/seed.py::_seed_assessments_and_pdps": 560,
    "app/modules/demo/seed.py::_seed_competences": 225,
    "app/modules/demo/seed.py::clone_seed_into_demo_tenant": 331,
    "app/modules/demo/seed_data.py::candidates": 394,
    "app/modules/demo/seed_data_competences.py::_build_materials": 323,
    "app/modules/demo/seed_work.py::_seed_work": 248,
    "app/modules/employee/issues.py::collect_issue_facts": 291,
    "app/modules/employee/service.py::list_employees": 271,
    "app/modules/recruitment/assessment_service.py::_assessment_matrix_and_scale": 506,
    "app/modules/recruitment/assessment_service.py::_load_manager_cell_scores": 205,
    "app/modules/recruitment/gdpr_service.py::gdpr_erase": 321,
    "app/modules/recruitment/interview_service.py::complete_interview_upload": 221,
    "app/modules/recruitment/question_service.py::generate_question_set": 204,
    "app/modules/recruitment/report_service.py::compare_candidates": 229,
    "app/modules/recruitment/search_service.py::_search": 259,
    "app/modules/recruitment/tasks/analysis.py::_finalize_full_analysis_run": 254,
    "app/modules/recruitment/tasks/analysis.py::analyze_interview_task": 635,
    "app/modules/recruitment/tasks/analysis.py::analyze_resume_only_task": 411,
    "app/modules/recruitment/tasks/analysis.py::transcribe_interview_task": 325,
    "app/modules/recruitment/tasks/reporting.py::generate_report_task": 1095,
    "app/modules/recruitment/vacancy_profile_service.py::generate_profile_now": 247,
    "app/modules/talent_market/candidate_service.py::get_candidate_breakdown": 255,
    "app/modules/talent_market/candidate_service.py::list_candidate_pool": 218,
    "app/modules/talent_market/common.py::_dispatch_lifecycle_emails": 298,
    "app/modules/talent_market/matching.py::_last_passed_percents": 217,
    "app/modules/work/coverage.py::compute": 228,
}

# Imports per ``<file>::<full dotted imported name>``.
DEMO_IMPORTS: dict[str, int] = {
    # Router mount, the same wiring every module gets.
    "app/main.py::app.modules.demo.router.router": 1,
    "app/modules/auth/dependencies.py::app.modules.demo.activity.touch_demo_tenant_activity": 1,
    # Product code replaying demo fixtures.
    "app/modules/recruitment/onboarding_service.py::app.modules.demo.seed._build_seed_assessment_rows": 1,
    "app/modules/recruitment/tasks/analysis.py::app.modules.demo.seed_data.load_transcript": 1,
    "app/modules/recruitment/tasks/analysis.py::app.modules.demo.seed_data.parse_transcript_segments": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed._build_seed_assessment_rows": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed_data.DEMO_FIRST_SCREEN_CANDIDATE_EMAIL": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed_data.ELENA_INTERVIEW_ANALYSIS": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed_data.TOMAS_INTERVIEW_ANALYSIS": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed_i18n.localize": 1,
    "app/modules/recruitment/tasks/demo_analysis.py::app.modules.demo.seed_i18n.translate": 1,
    "app/modules/work/service.py::app.modules.demo.seed_data_competences.COMPETENCES": 1,
    "app/modules/work/service.py::app.modules.demo.seed_data_work.preset_breakdown": 1,
    "app/modules/work/service.py::app.modules.demo.seed_i18n.localize": 1,
}

# Uses per file: a call, or a reference handed on. What HRP-1401 left: the
# recruitment paths that ask for credentials with no model (whether they get
# the catalog check is an open decision) and the settings page's read of
# whether a model takes a temperature.
CREDENTIAL_RESOLVER_USES: dict[str, int] = {
    "app/modules/ai_settings/service.py": 1,
    "app/modules/recruitment/question_service.py": 2,
    "app/modules/recruitment/tasks/generation.py": 1,
    "app/modules/recruitment/tasks/parsing.py": 1,
    "app/modules/recruitment/vacancy_profile_service.py": 1,
}

# Uses per file. The step takes the model its caller resolved earlier and
# checks nothing about it: these three calls have work of their own between
# the model and the call (HRP-1401); a new action takes all of it at once.
CREDENTIAL_STEP_USES: dict[str, int] = {
    "app/modules/ai_competence_generation/tasks.py": 1,
    "app/modules/work/tasks.py": 2,
}


# Functions that still take ``visible_employee_ids`` by position. A default is
# not pinned anywhere: it is forbidden outright.
POSITIONAL_VISIBILITY: dict[str, int] = {
    "app/modules/analytics/hr_metrics.py::hr_metrics": 1,
    "app/modules/analytics/service.py::_assessee_scope": 1,
    "app/modules/analytics/service.py::_employee_scope": 1,
    "app/modules/analytics/service.py::assessment_stats": 1,
    "app/modules/analytics/service.py::compensation_benchmark": 1,
    "app/modules/analytics/service.py::compensation_stats": 1,
    "app/modules/analytics/service.py::dev_loop": 1,
    "app/modules/analytics/service.py::export_assessments_xlsx": 1,
    "app/modules/analytics/service.py::pdp_stats": 1,
    "app/modules/employee/issues.py::_cohort_filter": 1,
    "app/modules/employee/service.py::apply_directory_scope": 1,
    "app/modules/employee/service.py::is_row_in_read_scope": 1,
}


def test_core_does_not_grow_imports_of_modules():
    assert_ratchet(
        core_imports_of_modules("app"),
        CORE_IMPORTS_MODULES,
        name="CORE_IMPORTS_MODULES",
        what="app/core -> app.modules imports",
        instead=(
            "app/core must not depend on a feature module: keep the code in "
            "the module, or pass the dependency in from the caller."
        ),
    )


def test_no_new_private_imports_across_boundaries():
    assert_ratchet(
        private_imports("app"),
        PRIVATE_IMPORTS,
        name="PRIVATE_IMPORTS",
        what="imports of _private names across a module boundary",
        instead=(
            "Give the name a public spelling in its home module (or move the "
            "shared helper to app/core) and import that."
        ),
    )


def test_no_new_direct_celery_dispatch():
    assert_ratchet(
        direct_dispatches("app"),
        DIRECT_DISPATCH,
        name="DIRECT_DISPATCH",
        what="direct uses of .delay / .apply_async / .send_task",
        instead=(
            "Schedule tasks with enqueue_task() from app/core/task_enqueue.py "
            "so the task carries tenant/user headers and reports task.updated."
        ),
    )


def test_routes_without_response_model_do_not_grow():
    routes = routes_without_response_model("app")
    assert_ratchet(
        {path: len(found) for path, found in routes.items()},
        ROUTES_WITHOUT_RESPONSE_MODEL,
        name="ROUTES_WITHOUT_RESPONSE_MODEL",
        what="routes without a declared response shape",
        instead=(
            "Give the new route a response_model= (or a typed return "
            "annotation), so its response shape is declared."
        ),
        found=routes,
    )


def test_long_functions_do_not_grow():
    assert_ratchet(
        long_functions("app"),
        LONG_FUNCTIONS,
        name="LONG_FUNCTIONS",
        what=f"functions longer than {MAX_FUNCTION_LINES} lines",
        instead=(
            "Split the new logic into its own function. A renamed or moved "
            "function keeps its pin: move the entry, do not raise it."
        ),
        slack=FUNCTION_SHRINK_SLACK,
    )


def test_credentials_are_resolved_only_inside_the_ai_module():
    assert_defined(CREDENTIAL_RESOLVERS, name="CREDENTIAL_RESOLVERS")
    assert_ratchet(
        credential_resolver_uses("app"),
        CREDENTIAL_RESOLVER_USES,
        name="CREDENTIAL_RESOLVER_USES",
        what="uses of resolve_generation_target(_sync) outside app/modules/ai",
        instead=(
            "Take the model and the credentials together from "
            "app.modules.ai.runtime: resolve_dispatch(), resolve_dispatch_sync(), "
            "or resolve_credentials() for a model resolved earlier."
        ),
    )


def test_credentials_for_a_model_resolved_earlier_are_asked_where_pinned():
    assert_defined(CREDENTIAL_STEP, name="CREDENTIAL_STEP")
    assert_ratchet(
        credential_step_uses("app"),
        CREDENTIAL_STEP_USES,
        name="CREDENTIAL_STEP_USES",
        what="uses of resolve_credentials outside app/modules/ai",
        instead=(
            "resolve_credentials() trusts the model it is handed. Take the model "
            "and the credentials together from resolve_dispatch() or "
            "resolve_dispatch_sync() in app.modules.ai.runtime."
        ),
    )


def test_demo_is_imported_only_through_utils():
    assert_ratchet(
        demo_imports("app"),
        DEMO_IMPORTS,
        name="DEMO_IMPORTS",
        what="imports of app.modules.demo internals from outside the module",
        instead="Outside app/modules/demo only app.modules.demo.utils is allowed.",
    )


def assert_visibility_is_explicit(facts: Facts, pinned: Mapping[str, int]) -> None:
    assert not facts.visibility_defaulted, (
        f"{VISIBILITY_PARAMETER} has a default in {facts.visibility_defaulted}. "
        "None means the viewer sees everyone, so a caller that forgets the "
        "argument would leak rows: make it required, with no exceptions."
    )
    assert_ratchet(
        facts.visibility_positional,
        pinned,
        name="POSITIONAL_VISIBILITY",
        what=f"functions that take {VISIBILITY_PARAMETER} by position",
        instead=(
            f"Put {VISIBILITY_PARAMETER} after a bare * in the signature, so "
            "every caller names it."
        ),
    )
    # Once nothing is pinned, a rename would leave both checks above empty.
    assert facts.visibility_taken, (
        f"No function takes {VISIBILITY_PARAMETER} any more: if it was renamed, "
        "give VISIBILITY_PARAMETER the new name, or this check passes on anything."
    )


def test_visible_employee_ids_is_required_and_keyword_only():
    assert_visibility_is_explicit(scan("app"), POSITIONAL_VISIBILITY)


_PIN = {"app/m.py::f": 1}


@pytest.mark.parametrize(
    ("source", "pinned", "error"),
    [
        ("def f(db, *, visible_employee_ids: set | None): ...", {}, None),
        ("def f(db, *, visible_employee_ids, limit=5): ...", {}, None),
        ("def f(db, *, visible_employee_ids=None): ...", {}, "has a default"),
        ("def f(db, visible_employee_ids=None): ...", {}, "has a default"),
        ("def f(db, visible_employee_ids=None): ...", _PIN, "has a default"),
        ("def f(visible_employee_ids=None, /, a=1): ...", _PIN, "has a default"),
        ("def f(db, visible_employee_ids, limit=5): ...", _PIN, None),
        ("async def f(db, visible_employee_ids): ...", {}, "New or grown"),
        ("class C:\n  def f(self, visible_employee_ids): ...", {}, "New or grown"),
        ("def f(db, *, visible_employee_ids): ...", _PIN, "is stale"),
        ("def g(db): ...", _PIN, "is stale"),
        ("def f(db, *, visible_ids=None): ...", {}, "No function takes"),
    ],
)
def test_visibility_check_reads_every_signature(
    source, pinned, error, tmp_path, monkeypatch
):
    (tmp_path / "app").mkdir()
    (tmp_path / "app/m.py").write_text(source, encoding="utf-8")
    monkeypatch.setitem(globals(), "BACKEND", tmp_path)
    facts = scan.__wrapped__("app")  # Past the cache: this is another tree.
    if error is None:
        assert_visibility_is_explicit(facts, pinned)
    else:
        with pytest.raises(AssertionError, match=error):
            assert_visibility_is_explicit(facts, pinned)
