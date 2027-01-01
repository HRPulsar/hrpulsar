"""A constant the frontend restates must equal the backend's.

A page checks an input against its own limit before it sends it, and the
API checks the same input against the backend's: when the two drift, the
page refuses what the API takes, or sends what comes back as a 422 or a
413 (HRP-924; the public check pins its limits next to its routes, in
``test_public_check_client_route_parity.py``). The same goes for a list of
codes both sides spell out. The frontend is read as text, the backend's
value is imported.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from types import ModuleType
from typing import get_args

import pytest
from app.config import Settings
from app.core import access_scope, upload_validation
from app.modules.assessment import pdp_service
from app.modules.assessment import service as assessment_service
from app.modules.employee import alerts, issues
from app.modules.recruitment import (
    candidate_service,
    interview_service,
    search_service,
    vacancy_service,
)
from app.modules.work import coverage, models, schemas
from app.modules.work import service as work_service
from pydantic import TypeAdapter

_SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _of(module: ModuleType, name: str) -> tuple[object, str]:
    """A constant of the backend, and where it is kept."""
    where = module.__name__.removeprefix("app.").removeprefix("modules.")
    return getattr(module, name), f"{where}.{name}"


def _megabytes(setting: str) -> tuple[object, str]:
    """A size the backend reads from a setting, at the setting's default:
    the frontend is built once, before a deployment sets anything, and the
    default does not depend on the ``.env`` the tests run under. The limit
    of it: this is the setting, not what the service enforces - a service
    that moves to another setting keeps this test green."""
    megabytes = Settings.model_fields[setting].default
    return megabytes * 1024 * 1024, f"config.{setting} (MB, the default)"


def _bound(annotated: object, name: str, side: str) -> tuple[object, str]:
    """``minimum`` or ``maximum`` of an ``Annotated[..., Field(ge=, le=)]``."""
    return TypeAdapter(annotated).json_schema()[side], f"{name} ({side})"


# (frontend file, its constant, the backend's value and where it is kept)
_CONSTANTS = [
    ("lib/api/work.ts", "TENTATIVE_BELOW", _of(coverage, "TENTATIVE_BELOW")),
    ("lib/api/work.ts", "HOURS_PER_RUN_MIN", _of(models, "HOURS_PER_RUN_MIN")),
    ("lib/api/work.ts", "HOURS_PER_RUN_MAX", _of(models, "HOURS_PER_RUN_MAX")),
    (
        "lib/api/work.ts",
        "RUNS_PER_YEAR_MIN",
        _bound(schemas.RunsPerYear, "work.schemas.RunsPerYear", "minimum"),
    ),
    ("lib/api/work.ts", "RUNS_PER_YEAR_MAX", _of(models, "RUNS_PER_YEAR_MAX")),
    ("lib/api/work.ts", "PHASE_MAX", _of(schemas, "PHASE_MAX")),
    ("lib/api/work.ts", "CODE_NAME_MAX", _of(schemas, "CODE_NAME_MAX")),
    ("lib/api/work.ts", "CANDIDATE_MODES", _of(coverage, "CANDIDATE_MODES")),
    ("lib/api/work.ts", "RUN_STATUSES", _of(models, "RUN_STATUSES")),
    (
        "lib/api/work.ts",
        "RULE_ROLE_CODES",
        (get_args(schemas.RuleRoleCode), "work.schemas.RuleRoleCode"),
    ),
    (
        "lib/api/work.ts",
        "DECOMPOSITION_ACTION",
        _of(work_service, "BILLING_ACTION_START"),
    ),
    ("lib/api/work.ts", "SKILL_ACTION", _of(work_service, "BILLING_ACTION_SKILL")),
    (
        "components/coverage/hours-fields.tsx",
        "STEP_RATE_MIN",
        _bound(schemas.StepHourlyRate, "work.schemas.StepHourlyRate", "minimum"),
    ),
    (
        "components/coverage/hours-fields.tsx",
        "STEP_RATE_MAX",
        _bound(schemas.StepHourlyRate, "work.schemas.StepHourlyRate", "maximum"),
    ),
    # The passing score a result is read against when none is stored, and
    # the one the criteria of an assessment are saved with when none is
    # given: two constants on the backend, one on the frontend.
    ("lib/employee-issues.ts", "DEFAULT_PASSING_SCORE", _of(issues, "DEFAULT_PASSING")),
    (
        "lib/employee-issues.ts",
        "DEFAULT_PASSING_SCORE",
        _of(assessment_service, "DEFAULT_PASSING_SCORE"),
    ),
    # What ``GET /employees?issue=`` accepts: both kinds of code.
    (
        "lib/employee-issues.ts",
        "FILTERABLE_ISSUE_CODES",
        (
            issues.ISSUE_CODES + alerts.FILTERABLE_ALERT_CODES,
            "employee.issues.ISSUE_CODES + employee.alerts.FILTERABLE_ALERT_CODES",
        ),
    ),
    (
        "lib/pdp-status.ts",
        "MAX_ACTIVE_PDPS_PER_EMPLOYEE",
        _of(pdp_service, "MAX_ACTIVE_PDPS_PER_EMPLOYEE"),
    ),
    (
        "lib/pdp-status.ts",
        "PDP_GRADE_LOCKED_STATUSES",
        _of(pdp_service, "PDP_GRADE_LOCKED_STATUSES"),
    ),
    ("lib/pdp-filters.ts", "STUCK_REVIEW_DAYS", _of(issues, "STUCK_REVIEW_DAYS")),
    (
        "lib/user-role-label.ts",
        "ADMIN_LEVEL_ROLE_CODES",
        _of(access_scope, "ADMIN_ROLE_CODES"),
    ),
    (
        "lib/recruitment-types.ts",
        "BULK_UPLOAD_MAX_FILES",
        _of(candidate_service, "MAX_BULK_RESUME_FILES"),
    ),
    (
        "lib/recruitment-types.ts",
        "BULK_UPLOAD_MAX_FILE_BYTES",
        _megabytes("recruitment_max_resume_mb"),
    ),
    (
        "lib/recruitment-types.ts",
        "BULK_UPLOAD_MAX_TOTAL_BYTES",
        _megabytes("recruitment_max_bulk_total_mb"),
    ),
    (
        "lib/recruitment-types.ts",
        "BULK_UPLOAD_ALLOWED_MIME",
        _of(candidate_service, "ALLOWED_RESUME_MIMES"),
    ),
    (
        "lib/interview-upload.ts",
        "MEDIA_MAX_BYTES",
        _of(interview_service, "_MEDIA_MAX_BYTES"),
    ),
    (
        "lib/interview-upload.ts",
        "TRANSCRIPT_MAX_BYTES",
        _of(interview_service, "_TRANSCRIPT_MAX_BYTES"),
    ),
    (
        "components/recruitment/vacancy-attachments.tsx",
        "MAX_FILES",
        _of(vacancy_service, "MAX_ATTACHMENTS_PER_VACANCY"),
    ),
    (
        "components/recruitment/vacancy-attachments.tsx",
        "MIME_ALLOW",
        _of(upload_validation, "ALLOWED_UPLOAD_MIMES"),
    ),
    (
        "components/recruitment/recruitment-search.tsx",
        "MIN_QUERY_LENGTH",
        _of(search_service, "MIN_QUERY_LENGTH"),
    ),
    (
        "components/recruitment/recruitment-search.tsx",
        "MAX_QUERY_LENGTH",
        _of(search_service, "MAX_QUERY_LENGTH"),
    ),
]


_STRING = r'"[^"]*"'
_NUMBER = r"\d[\d_]*(?:\.\d+)?"
_LIST = rf"(?:new Set(?:<\w+>)?\()?\[(?: ?{_STRING} ?,?)* ?\]\)?(?: as const)?"


def _frontend_value(path: str, name: str) -> object:
    """``const NAME = ...;`` of a frontend file: a string, the strings of a
    list (of a ``new Set([...])``, of ``[...] as const``), or a number -
    ``10 * 1024 * 1024`` is a product of numbers. Any other value fails
    with its text: a constant that is not read is not compared."""
    found = re.search(
        rf"^(?:export )?const {name}(?::[^=]+)?\s*=\s*(.+?);$",
        (_SRC / path).read_text("utf-8"),
        re.M | re.S,
    )
    assert found, f"{name} is gone from {path}"
    text = " ".join(found[1].split())
    if re.fullmatch(_STRING, text):
        return text[1:-1]
    if re.fullmatch(_LIST, text):
        return sorted(re.findall(r'"([^"]*)"', text))
    if re.fullmatch(rf"{_NUMBER}(?: ?\* ?{_NUMBER})*", text):
        return math.prod(float(n.replace("_", "")) for n in text.split("*"))
    raise AssertionError(f"cannot read the value of {name} in {path}: {text!r}")


@pytest.mark.parametrize(
    ("path", "name", "backend"),
    _CONSTANTS,
    ids=[f"{name}={origin}" for _, name, (_, origin) in _CONSTANTS],
)
def test_a_frontend_constant_equals_the_backend_value(path, name, backend):
    expected, origin = backend
    if isinstance(expected, tuple | set | frozenset):
        # The members only: the order of a list is each side's own.
        expected = sorted(expected)
    value = _frontend_value(path, name)
    assert value == expected, (
        f"{path}: {name} = {value!r}, while {origin} = {expected!r}"
    )
