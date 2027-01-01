"""What one run of the demo seed leaves behind (HRP-1392).

Two checks over one seeded tenant, both pinned to today's state:

(1) every column of every table the seed writes is filled in at least one of
    the tenant's rows, or is listed in ``UNFILLED`` with a reason; a table the
    tenant holds no row in is listed in ``NOT_SEEDED``;
(2) no GET route answers the tenant's admin with a 5xx; a route that does not
    answer 200 for every seeded row is listed in ``NOT_200`` with what it
    answers instead, and a route there is nothing to open with is listed in
    ``NOT_CRAWLED`` with a reason. The routes without a path parameter are
    then opened once more as the demo's employee persona, for "no 5xx" alone.

Every list fails both ways: a new entry has to be dealt with on the day of
the commit (seed the column, or list it), an entry that no longer holds has
to be deleted, so the lists can only shrink. There is no list of known 5xx:
today there is none.

The seed runs the way ``test_demo_seed.py`` runs it - ``clone_seed_into_demo_tenant``
on a tenant flagged ``is_demo``, in the suite's on-prem mode - once per test
module. The test schema is built from metadata, so the reference data the
seed reads is laid down by hand (``reference_data`` and the conftest
fixtures): a stand-in for what migrations ship, not a copy of it. Object
storage is off, which is what a community build has. This file syncs to the
public repo: enterprise tables and routes are told apart by the module that
declares them and left out here. ``tests/unit/ee/test_demo_seed_get_crawl_ee.py``
crawls the enterprise routes and seeds with storage on, where the interview
recording, its ``files`` row and the routes that serve it are checked.

Known limits:

- "filled" is "not NULL, and not a JSON ``null``": an empty string, ``[]``,
  ``{}`` and a column default all count, so a new column that cannot be NULL
  or has a default never goes red here;
- the tenant's rows are found by ``tenant_id`` or through a foreign key that
  leads to one (``persons``, the other way round, through the user that
  points at it), so a row written without a tenant is not seen and a table
  with no such path (``NO_TENANT_PATH``) is not checked;
- ``tenants`` holds the fixture's row, not the seed's, and is not checked; the
  admin the fixture creates counts towards ``users`` and ``user_roles``;
- the crawl opens a route once per seeded row of the table its parameters
  are read from; 4xx is an answer like any other, only pinned. The employee
  pass pins nothing, and no other role is looked at;
- ``/api/analytics/cpa-comparison`` (two CPAs, none seeded), the dev token
  helper and the public API under ``X-API-Key`` are called without what they
  require and stay pinned at 422, unexercised;
- only ``APIRoute`` GETs are crawled: no health probes, docs or WebSocket. A
  request that does not answer in ``REQUEST_TIMEOUT`` seconds stops the crawl.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import pytest
import pytest_asyncio
from app.core.security import create_access_token
from app.database import Base
from app.main import app
from app.modules.demo.seed import clone_seed_into_demo_tenant
from app.modules.demo.service import switch_demo_view
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import JSON, ColumnElement, Select, Table, Text, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit._demo_reference import reference_data

TABLES = Base.metadata.tables
# Seconds one request may take. The slowest takes about 2 on an idle machine.
REQUEST_TIMEOUT = 60

_NOT_SEEDED = "not seeded"
_NO_EVENT = (
    "records an event no seeded row has been through: archived, closed, "
    "cancelled, purged, revoked, deactivated, failed, re-run, edited, first login"
)
_STATE_ONLY = "the seed writes the state but not this column the product sets with it"
_RECORDING = (
    "written with the interview recording, which needs the enterprise asset "
    "and object storage: filled in the enterprise half"
)
_LEGACY = (
    "legacy single-value column, superseded by vacancy_specializations and "
    "vacancy_grades"
)

# Columns of a seeded table that are NULL in every row of the tenant.
UNFILLED: dict[str, str] = {
    **dict.fromkeys(
        (
            "ai_agents.contract_renewal_date",
            "ai_agents.description",
            "ai_agents.homepage_url",
            "ai_agents.monthly_cost",
            "ai_agents.seats_count",
            "ai_agents.security_review_date",
            "ai_agents.security_review_notes",
            "ai_agents.vendor",
            "ai_analysis_runs.candidate_file_id",
            "ai_analysis_runs.celery_task_id",
            "ai_analysis_runs.current_stage",
            "ai_analysis_runs.resume_snapshot_hash",
            "ai_analysis_runs.vacancy_profile_id",
            "ai_analysis_runs.vacancy_profile_version",
            "assessment_answers.comment",
            "assessment_participants.external_reviewer_id",
            "assessment_results.calibrated_score",
            "assessment_results.level_id",
            "assessments.approver_id",
            "assessments.cpa_id",
            "assessments.grade_id",
            "assessments.group_id",
            "assessments.passing_score",
            "assessments.recommendation_payload",
            "assessments.recommended_grade_id",
            "assessments.specialization_id",
            "candidate_vacancies.ai_analysis_completed_at",
            "candidate_vacancies.ranking_score",
            "competence_groups.parent_id",
            "competence_mapping_states.confidence",
            "competence_mapping_states.prompt_version",
            "competence_mapping_states.rationale",
            "competences.competence_type_id",
            "competences.draft_owner_id",
            "consent_requests.requested_by",
            "consent_requests.signed_ip",
            "consent_requests.signed_user_agent",
            "dictionary_items.i18n_key",
            "exam_answers.text_answer",
            "exam_pass_marks.grade_id",
            "exam_pass_marks.min_score_points",
            "exam_pass_marks.specialization_id",
            "exam_questions.description",
            "exam_questions.image_file_id",
            "grade_specializations.requirements",
            "interview_segments.confidence",
            "interviews.av_scanned_at",
            "interviews.created_by",
            "interviews.round_id",
            "interviews.timezone",
            "interviews.transcript_file_id",
            "interviews.video_file_id",
            "materials.comment",
            "pdp_item_materials.file_id",
            "pdps.on_review_items_snapshot",
            "persons.middle_name",
            "persons.phone",
            "question_sets.assessment_round_id",
            "question_sets.coverage_note",
            "question_sets.llm_model",
            "question_sets.llm_provider",
            "question_sets.reservation_id",
            "question_sets.round_id",
            "question_sets.source_round_ids",
            "questions.follow_ups",
            "questions.resume_anchor_jsonb",
            "questions.source_blind_spot_id",
            "recruitment_assessment_competence_scores.comment",
            "recruitment_assessments.evaluator_display_name",
            "recruitment_assessments.evaluator_invite_id",
            "recruitment_assessments.final_notes",
            "talent_candidates.assessment_id",
            "talent_candidates.pdp_id",
            "talent_card_competences.match_percent",
            "users.avatar_file_id",
            "users.language",
            "vacancies.library_refs",
            "vacancies.talent_card_id",
            "vacancy_profiles.coverage_note",
            "vacancy_stages.vacancy_id",
            "work_experiences.description",
            "work_experiences.role",
            "work_experiences.title",
            "work_step_primitives.confidence",
            "work_step_primitives.quote",
            "work_step_runs.ref_hash",
            "work_steps.accountable_employee_id",
            "work_steps.classification_comment",
            "work_steps.code_name",
            "work_steps.executor_employee_id",
            "work_steps.gap_label",
            "work_steps.hourly_rate",
            "work_steps.manual_mode",
            "work_steps.manual_pack_code",
            "work_steps.notes",
            "work_steps.reversibility",
            "work_steps.review_human_share",
        ),
        _NOT_SEEDED,
    ),
    **dict.fromkeys(
        (
            "ai_agent_keys.revoked_at",
            "ai_agents.deactivated_at",
            "ai_analysis_runs.archived_at",
            "ai_analysis_runs.cancelled_at",
            "ai_analysis_runs.cancelled_by_id",
            "ai_analysis_runs.error_message",
            "ai_analysis_runs.replaced_by_id",
            "ai_analysis_runs.supersedes_id",
            "candidates.archived_at",
            "interviews.analysis_error",
            "interviews.purged_at",
            "interviews.transcription_error",
            "question_sets.archived_at",
            "questions.covered_at",
            "questions.covered_by",
            "questions.covered_method",
            "questions.edited_at",
            "recruitment_assessment_rounds.archived_at",
            "recruitment_assessment_rounds.archived_reason",
            "recruitment_assessment_scales.archived_at",
            "users.first_login_at",
            "vacancies.archived_at",
            "vacancies.archived_by",
            "vacancies.close_reason",
            "vacancies.close_resolution",
            "vacancies.closed_at",
            "work_steps.reclassified_at",
        ),
        _NO_EVENT,
    ),
    **dict.fromkeys(
        (
            # The seeded bot reports 30 days of runs under this key.
            "ai_agent_keys.last_used_at",
            # The seed has a completed and a cancelled card.
            "talent_cards.closed_at",
        ),
        _STATE_ONLY,
    ),
    **dict.fromkeys(
        (
            "interviews.audio_file_id",
            "interviews.file_mime",
            "interviews.file_s3_key",
            "interviews.file_size_bytes",
        ),
        _RECORDING,
    ),
    **dict.fromkeys(
        (
            "vacancies.grade_id",
            "vacancies.specialization_id",
        ),
        _LEGACY,
    ),
}

# Tables the tenant holds no row in after the seed.
NOT_SEEDED = frozenset(
    {
        "agent_workflows",
        "ai_agent_pack_primitives",
        "ai_agent_packs",
        "ai_agent_primitives",
        "ai_usage_assignment_competences",
        "ai_usage_assignments",
        "ai_workforce_audit_log",
        "answer_options",
        "answer_scale_levels",
        "answer_scales",
        "api_keys",
        "assessment_calibrated_totals",
        "assessment_groups",
        "assessment_invites",
        "bot_skill_access_rules",
        "bot_skill_versions",
        "bot_skills",
        "candidate_files",
        "candidate_questions",
        "company_activity_fields",
        "compensations",
        "competence_generation_sessions",
        "competence_tree_audit_log",
        "consolidated_reports",
        "course_competences",
        "courses",
        "cpa_criteria",
        "cpa_participants",
        "cpas",
        "dictionary_item_tenant_overrides",
        "education",
        "email_logs",
        "employee_events",
        "external_reviewers",
        # One row with storage on: the enterprise half checks it.
        "files",
        "gdpr_erasure_log",
        "gdpr_export_requests",
        "gdpr_pending_blob_deletes",
        "human_assessments",
        "import_jobs",
        "interview_interviewers",
        "invitations",
        "llm_provider_configs",
        "material_specialization_overrides",
        "notification_preferences",
        "pdp_comments",
        "previous_employments",
        "public_checks",
        "question_set_jobs",
        "recruitment_assessment_indicator_scores",
        "recruitment_assessment_round_evaluators",
        "recruitment_audit_log",
        "recruitment_report_shares",
        "recruitment_retention_configs",
        "roles",
        "scale_configs",
        "skill_levels",
        "specialization_divisions",
        "tenant_ai_settings",
        "tenant_section_access",
        "tenant_section_access_log",
        "tenant_section_settings",
        "transcription_provider_configs",
        "upload_sessions",
        "vacancy_attachments",
        "vacancy_profile_sessions",
        "work_container_access_log",
        "work_container_access_rules",
        "work_decomposition_sessions",
        "work_experience_competences",
        "work_hire_needs",
        "work_step_executors",
        "work_step_skills",
    }
)

# Tables with no ``tenant_id`` and no foreign key leading to a tenant's row.
NO_TENANT_PATH = frozenset(
    {
        "ai_model_catalog",
        "assessment_statuses",
        "assessment_types",
        "notification_templates",
        "primitives",
        "public_assessment_ip_blocks",
        "public_check_emails",
        "public_check_events",
        "signup_requests",
    }
)

_CV, _INTERVIEW, _AI = (
    TABLES[name] for name in ("candidate_vacancies", "interviews", "ai_assessments")
)

# Where the values a route needs come from, read from the tenant's rows:
# ``table.column`` (several, of one table, for several values) or a ready
# ``select`` where they have to be joined. Keyed by the path parameter, or by
# the whole route where the same name means another table or the route takes
# several values. The first columns fill the path; any further one goes into
# the query string under its name.
SOURCES: dict[str, str | tuple[str, ...] | Select] = {
    "agent_id": "ai_agents.id",
    "assessment_id": "assessments.id",
    "/api/v1/assessments/{assessment_id}": "recruitment_assessments.id",
    "assignment_id": "ai_usage_assignments.id",
    "candidate_id": "candidates.id",
    "candidate_vacancy_id": "candidate_vacancies.id",
    "card_id": "talent_cards.id",
    "competence_id": "competences.id",
    "container_id": "work_containers.id",
    "cpa_id": "cpas.id",
    "cv_id": "candidate_vacancies.id",
    "division_id": "divisions.id",
    "employee_id": "employees.id",
    "exam_id": "exams.id",
    "export_id": "consolidated_reports.id",
    "file_id": "files.id",
    "group_id": "assessment_groups.id",
    "/api/competence-groups/{group_id}/usage": "competence_groups.id",
    "indicator_id": "indicators.id",
    "interview_id": "interviews.id",
    "invitation_id": "invitations.id",
    "invite_id": "assessment_invites.id",
    "item_id": "dictionary_items.id",
    "item_type": "dictionary_items.type",
    "job_id": "import_jobs.id",
    "mass_exam_id": "mass_exams.id",
    "material_id": "materials.id",
    "pdp_id": "pdps.id",
    "/api/pdp/{pdp_id}/versions/{version_id}": (
        "pdp_versions.pdp_id",
        "pdp_versions.id",
    ),
    "position_id": "positions.id",
    "report_id": "consolidated_reports.id",
    "resume_id": "candidate_files.id",
    "round_id": "recruitment_assessment_rounds.id",
    # The scale the seeded assessments run on: the origin default.
    "scale_id": "assessments.scale_id",
    "/api/v1/assessment-scales/{scale_id}": "recruitment_assessment_scales.id",
    "/api/competence-generation/sessions/{session_id}": (
        "competence_generation_sessions.id"
    ),
    "/api/work/decomposition/sessions/{session_id}": "work_decomposition_sessions.id",
    "skill_id": "bot_skills.id",
    **dict.fromkeys(
        (
            "/api/bot-skills/{skill_id}/versions/{version}",
            "/api/bot-skills/{skill_id}/versions/{version}/skill.md",
            "/api/v1/skills/{skill_id}/versions/{version}",
            "/api/v1/skills/{skill_id}/versions/{version}/skill.md",
        ),
        ("bot_skill_versions.skill_id", "bot_skill_versions.version"),
    ),
    "slug": "tenants.slug",
    # A specialization is a dictionary item; the ones with a grade ladder.
    "spec_id": "grade_specializations.specialization_id",
    "specialization_id": "grade_specializations.specialization_id",
    "/api/specializations/{spec_id}/matrix": (
        "grade_specializations.specialization_id",
        "grade_specializations.grade_id",
    ),
    "step_id": "work_steps.id",
    "/api/talent-market/{card_id}/candidates/{employee_id}/breakdown": (
        "talent_candidates.card_id",
        "talent_candidates.employee_id",
    ),
    "/api/auth/invitations/{token}": "invitations.token",
    "/api/recruitment/consent/{token}": "consent_requests.token",
    "/api/reports/share/{token}": "recruitment_report_shares.token",
    "/api/review/{token}": "external_reviewers.token",
    "/api/v1/public/assessments/{token}": "assessment_invites.token",
    "/api/v1/public/assessments/{token}/resume-preview": "assessment_invites.token",
    "vacancy_id": "vacancies.id",
    # A cell of the matrix: the candidacy and the competence the AI scored.
    "/api/recruitment/vacancies/{vacancy_id}/assessment-matrix/cells/"
    "{candidate_vacancy_id}/{competence_id}": (
        select(_CV.c.vacancy_id, _CV.c.id, _AI.c.competence_id)
        .select_from(_CV)
        .join(_INTERVIEW, _INTERVIEW.c.candidate_vacancy_id == _CV.c.id)
        .join(_AI, _AI.c.interview_id == _INTERVIEW.c.id)
    ),
    # One candidate of the vacancy at a time.
    "/api/recruitment/vacancies/{vacancy_id}/comparison": select(
        _CV.c.vacancy_id, _CV.c.candidate_id.label("candidate_ids")
    ),
    "workflow_id": "agent_workflows.id",
}

# Required query parameters a constant will do for.
QUERY: dict[str, dict[str, str]] = {
    "/api/competence-generation/context-options": {"scope": "whole_base"},
    "/api/recruitment/search": {"q": "Elena"},
}

# GET routes the crawl does not call.
NOT_CRAWLED: dict[str, str] = {
    "/api/public-check/checks/{token}": "its token is kept only as a hash",
    "/api/public-check/mine/{token}": "its token is kept only as a hash",
    "/api/public-check/mine/{token}/checks/{check_id}": (
        "its token is kept only as a hash"
    ),
    "/api/tasks/{task_id}": "a Celery task id, not a row",
}

# GET routes that do not answer 200 for every seeded row: the statuses seen,
# ``()`` when the tenant has no row to open the route with.
NOT_200: dict[str, tuple[int, ...]] = {
    "/api/ai-workforce/assignments/{assignment_id}": (),
    "/api/ai-workforce/workflows/{workflow_id}": (),
    "/api/assessment-groups/{group_id}": (),
    "/api/assessment-groups/{group_id}/analytics": (),
    "/api/auth/dev/invitations/{invitation_id}/token": (),
    "/api/auth/invitations/{token}": (),
    "/api/bot-skills/{skill_id}": (),
    "/api/bot-skills/{skill_id}/access": (),
    "/api/bot-skills/{skill_id}/people": (),
    "/api/bot-skills/{skill_id}/skill.md": (),
    "/api/bot-skills/{skill_id}/versions": (),
    "/api/bot-skills/{skill_id}/versions/{version}": (),
    "/api/bot-skills/{skill_id}/versions/{version}/skill.md": (),
    "/api/competence-generation/sessions/{session_id}": (),
    "/api/cpa/{cpa_id}": (),
    "/api/cpa/{cpa_id}/analytics": (),
    "/api/files/{file_id}": (),
    "/api/import/jobs/{job_id}": (),
    "/api/recruitment/_test/assessment-invites/{invite_id}/token": (),
    "/api/recruitment/reports/{export_id}": (),
    "/api/recruitment/reports/{export_id}/preview": (),
    "/api/recruitment/reports/{report_id}/shares": (),
    "/api/recruitment/resumes/{resume_id}/download": (),
    "/api/reports/share/{token}": (),
    "/api/review/{token}": (),
    "/api/v1/dev/manager-assessment-invites/{invite_id}/token": (),
    "/api/v1/public/assessments/{token}": (),
    "/api/v1/public/assessments/{token}/resume-preview": (),
    "/api/work/decomposition/sessions/{session_id}": (),
    # Two CPAs to compare, and the seed has none.
    "/api/analytics/cpa-comparison": (422,),
    # A dev-only helper that takes the email of a pending sign-up.
    "/api/auth/dev/signup-verify-token": (422,),
    # The public API reads an ``X-API-Key`` header, not the admin's session.
    "/api/v1/dictionaries/{item_type}": (422,),
    "/api/v1/divisions": (422,),
    "/api/v1/employees": (422,),
    "/api/v1/grades": (422,),
    "/api/v1/openapi.json": (422,),
    "/api/v1/specializations": (422,),
    # The same, and the header is optional in the schema: our own 401.
    "/api/v1/skills": (401,),
    "/api/v1/skills/{skill_id}": (),
    "/api/v1/skills/{skill_id}/skill.md": (),
    "/api/v1/skills/{skill_id}/versions": (),
    "/api/v1/skills/{skill_id}/versions/{version}": (),
    "/api/v1/skills/{skill_id}/versions/{version}/skill.md": (),
    # The caller's own card and loop: the fixture's admin is not an employee.
    # The employee pass opens both.
    "/api/analytics/my-loop": (404,),
    "/api/employees/me": (404,),
    # An exam opens to the employee who sits it; a review needs it finished.
    "/api/exams/{exam_id}/questions": (403,),
    "/api/exams/{exam_id}/review": (200, 409),
    # No interview has a file with storage off: the enterprise half opens these.
    "/api/recruitment/interviews/{interview_id}/file/signed-url": (404,),
    "/api/recruitment/interviews/{interview_id}/media-download-url": (404,),
    "/api/recruitment/interviews/{interview_id}/media-url": (404,),
    # No seeded step has a bot instruction: ``work_step_skills`` is not seeded.
    "/api/work/containers/{container_id}/agent-bundle": (404,),
    "/api/work/steps/{step_id}/skill": (404,),
    "/api/work/steps/{step_id}/skill/download": (404,),
}

_seeded: dict[str, dict[str, Any]] = {}


@pytest.fixture
def demo_upload() -> Callable[[bytes, str, str], str | None]:
    """What ``app.core.s3.upload_file`` answers while the seed runs: ``None``,
    a build without object storage. The enterprise half overrides it."""
    return lambda data, path, content_type: None


@pytest_asyncio.fixture
async def seeded_demo(
    request: pytest.FixtureRequest,
    db: AsyncSession,
    tenant,
    user,
    skill_levels,
    origin_grades,
    assessment_statuses,
    assessment_types,
    default_answer_scale,
    notification_templates,
    demo_upload,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """The seeded tenant of the requesting module: its ``tenant_id`` and the
    admin's ``headers``.

    Function-scoped because ``db`` is; the clone itself runs once per module,
    for the first test that asks, and the rest reuse the tenant it committed.
    """
    module = request.module.__name__
    if module not in _seeded:
        await reference_data(db)
        monkeypatch.setattr("app.core.s3.upload_file", demo_upload)
        tenant.is_demo = True
        await db.commit()
        result = await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
        await db.commit()
        assert result["skipped"] is False
        token = create_access_token(str(user.id), str(tenant.id))
        _seeded[module] = {
            "tenant_id": tenant.id,
            "headers": {"Authorization": f"Bearer {token}"},
        }
    return _seeded[module]


@pytest_asyncio.fixture
async def seeded_fill(db: AsyncSession, seeded_demo) -> dict[str, tuple[int, set[str]]]:
    """The column fill of the seeded tenant, taken once. The crawls of this
    module ask for it too, so it is always taken before the first request
    could add a row."""
    if "fill" not in seeded_demo:
        seeded_demo["fill"] = await column_fill(db, seeded_demo["tenant_id"])
    return seeded_demo["fill"]


def is_enterprise(module: str) -> bool:
    return module == "ee" or module.startswith("ee.")


def core_tables() -> list[Table]:
    enterprise = {
        mapper.local_table.name
        for mapper in Base.registry.mappers
        if is_enterprise(mapper.class_.__module__)
    }
    return sorted(
        (t for t in TABLES.values() if t.name not in enterprise),
        key=lambda t: t.name,
    )


def tenant_rows(
    table: Table, tenant_id: uuid.UUID, _path: tuple[str, ...] = ()
) -> ColumnElement[bool] | None:
    """The condition that picks the tenant's rows of ``table``; ``None`` when
    nothing ties the table to a tenant."""
    if table.name == "tenants":
        return table.c.id == tenant_id
    if table.name == "persons":
        # Owned the other way round: the tenant's user points at the person.
        users = TABLES["users"]
        return table.c.id.in_(
            select(users.c.person_id).where(users.c.tenant_id == tenant_id)
        )
    if "tenant_id" in table.c:
        return table.c.tenant_id == tenant_id
    via = []
    for fk in sorted(table.foreign_keys, key=lambda fk: fk.parent.name):
        parent = fk.column.table
        if parent.name in (*_path, table.name):
            continue
        owned = tenant_rows(parent, tenant_id, (*_path, table.name))
        if owned is not None:
            via.append(fk.parent.in_(select(fk.column).where(owned)))
    return or_(*via) if via else None


async def column_fill(
    db: AsyncSession, tenant_id: uuid.UUID, only: tuple[str, ...] = ()
) -> dict[str, tuple[int, set[str]]]:
    """table -> how many rows the tenant holds, and the columns that are NULL
    in every one of them. Every core table, or ``only`` the named ones."""
    fill = {}
    for table in core_tables():
        mine = tenant_rows(table, tenant_id)
        if mine is None or table.name == "tenants" or (only and table.name not in only):
            continue
        filled = [
            # ``Model(payload=None)`` stores a JSON null, which is not NULL.
            func.count(func.nullif(c.cast(Text), "null"))
            if isinstance(c.type, JSON)
            else func.count(c)
            for c in table.c
        ]
        rows, *counts = (
            await db.execute(select(func.count(), *filled).where(mine))
        ).one()
        fill[table.name] = (
            rows,
            {c.name for c, n in zip(table.c, counts, strict=True) if not n},
        )
    return fill


def drift(found: set[str], listed, name: str, fix: str) -> str:
    return (
        f"\nnot in {name} ({fix}): {sorted(found - set(listed))}"
        f"\nin {name} but no longer so (delete the entry): "
        f"{sorted(set(listed) - found)}"
    )


def test_tables_outside_any_tenant_are_listed():
    found = {t.name for t in core_tables() if tenant_rows(t, uuid.uuid4()) is None}
    assert found == NO_TENANT_PATH, drift(
        found,
        NO_TENANT_PATH,
        "NO_TENANT_PATH",
        "give the table a tenant_id or a foreign key to a tenant's row, or "
        "list it - the seed check cannot see it",
    )


async def test_every_column_of_a_seeded_table_is_filled_or_listed(seeded_fill):
    empty_tables = {table for table, (rows, _) in seeded_fill.items() if not rows}
    empty_columns = {
        f"{table}.{column}"
        for table, (rows, columns) in seeded_fill.items()
        if rows
        for column in columns
    }
    assert (empty_tables, empty_columns) == (NOT_SEEDED, set(UNFILLED)), drift(
        empty_tables,
        NOT_SEEDED,
        "NOT_SEEDED",
        "seed the table in app/modules/demo/, or list it",
    ) + drift(
        empty_columns,
        UNFILLED,
        "UNFILLED",
        "fill the column in app/modules/demo/, or list it with a reason",
    )


def get_routes(*, enterprise: bool) -> list[APIRoute]:
    """The app's GET routes, core or enterprise by the handler's module. One
    per path: the enterprise suite registers its routers a second time."""
    routes: dict[str, APIRoute] = {}
    for route in app.routes:
        if (
            isinstance(route, APIRoute)
            and "GET" in route.methods
            and is_enterprise(route.endpoint.__module__) == enterprise
        ):
            routes.setdefault(route.path, route)
    return [routes[path] for path in sorted(routes)]


def _select(source: str | tuple[str, ...] | Select) -> Select:
    if isinstance(source, Select):
        return source
    specs = (source,) if isinstance(source, str) else source
    return select(
        *(TABLES[table].c[column] for table, column in (s.split(".") for s in specs))
    )


async def crawl(
    client: AsyncClient,
    db: AsyncSession,
    tenant_id: uuid.UUID,
    routes: list[APIRoute],
    headers_for: Callable[[str], dict[str, str]],
    *,
    sources: dict[str, str | tuple[str, ...] | Select],
    query: dict[str, dict[str, str]],
    not_crawled: dict[str, str],
    not_200: dict[str, tuple[int, ...]] | None,
) -> list[str]:
    """GET every route once per seeded row; what is wrong, one line each.

    ``headers_for`` takes the route's path. ``not_200=None`` leaves the
    statuses unpinned: only a 5xx is a problem then.
    """
    problems = [
        f"in NOT_CRAWLED but no longer a GET route (delete the entry): {path}"
        for path in sorted(set(not_crawled) - {route.path for route in routes})
    ]
    seen: dict[str, tuple[int, ...]] = {}
    read = set()
    for route in routes:
        if route.path in not_crawled:
            continue
        params = list(route.param_convertors)
        key = route.path
        if key not in sources and len(params) == 1:
            key = params[0]
        names: list[str] = []
        if key in sources:
            read.add(key)
            try:
                picked = _select(sources[key])
            except KeyError as gone:
                problems.append(
                    f"SOURCES[{key!r}] names {gone}, which the schema no longer has"
                )
                continue
            columns = list(picked.selected_columns)
            # The table of the first value; a labelled one carries it inside.
            table = getattr(columns[0], "element", columns[0]).table
            mine = tenant_rows(table, tenant_id)
            if mine is None or len(columns) < len(params):
                problems.append(
                    f"SOURCES[{key!r}] cannot open {route.path}: it reads "
                    f"{len(columns)} value(s) for {len(params)} path parameter(s) "
                    f"from {table.name}, "
                    + (
                        "a table with no path to a tenant"
                        if mine is None
                        else "too few"
                    )
                )
                continue
            names = [column.key for column in columns[len(params) :]]
            rows = [
                tuple(row)
                for row in await db.execute(picked.where(mine).distinct())
                if None not in row
            ]
        elif params:
            problems.append(
                f"no seeded row to open {route.path} with: name the table.column "
                "of its path parameter in SOURCES, or list the route in "
                "NOT_CRAWLED with a reason"
            )
            continue
        else:
            rows = [()]
        if route.path in query:
            read.add(route.path)
        statuses = set()
        for row in rows:
            url = route.path_format.format(**dict(zip(params, row, strict=False)))
            asked = {
                **query.get(route.path, {}),
                **dict(zip(names, row[len(params) :], strict=True)),
            }
            limit = asyncio.timeout(REQUEST_TIMEOUT)
            try:
                async with limit:
                    response = await client.get(
                        url, params=asked, headers=headers_for(route.path)
                    )
            except Exception as exc:
                if limit.expired():
                    # The session may be mid-statement: nothing after this
                    # request can be trusted, so the crawl stops here.
                    return [
                        *problems,
                        f"no answer in {REQUEST_TIMEOUT} s: GET {url} - if the "
                        "route streams without end, list it in NOT_CRAWLED",
                    ]
                # The test transport re-raises what the app did not handle;
                # a browser gets a 500.
                status, said = 500, repr(exc)
            else:
                status = response.status_code
                said = response.text[:300] if status >= 500 else ""
            # One session serves every request: a failed one must not leave
            # the next an aborted transaction.
            await db.rollback()
            statuses.add(status)
            if status >= 500:
                problems.append(f"{status} on the seeded tenant: GET {url} - {said}")
        seen[route.path] = tuple(sorted(statuses))
    problems += [
        f"in SOURCES or QUERY but no crawled route reads it (delete the entry): {key}"
        for key in sorted({*sources, *query} - read)
    ]
    if not_200 is None:
        return problems
    answered = {path: statuses for path, statuses in seen.items() if statuses != (200,)}
    problems += [
        f"not in NOT_200 (make it answer 200 for every seeded row, or list "
        f"what it answers): {path!r}: {statuses}"
        for path, statuses in answered.items()
        if not_200.get(path) != statuses
    ]
    problems += [
        f"in NOT_200 but no longer so (delete or correct the entry): "
        f"{path!r}: {statuses}, now {seen.get(path, 'not crawled')}"
        for path, statuses in not_200.items()
        if answered.get(path) != statuses
    ]
    return problems


@pytest.mark.usefixtures("seeded_fill")
async def test_no_get_route_answers_5xx_on_the_seeded_tenant(
    client: AsyncClient, db: AsyncSession, seeded_demo
):
    problems = await crawl(
        client,
        db,
        seeded_demo["tenant_id"],
        get_routes(enterprise=False),
        lambda path: seeded_demo["headers"],
        sources=SOURCES,
        query=QUERY,
        not_crawled=NOT_CRAWLED,
        not_200=NOT_200,
    )
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.usefixtures("seeded_fill")
async def test_no_get_route_answers_5xx_to_the_employee_persona(
    client: AsyncClient, db: AsyncSession, seeded_demo
):
    """The demo's "view as employee" screens: every route without a path
    parameter, as the persona the product itself switches to. Only "no 5xx":
    what an employee is refused is not pinned."""
    switched = await switch_demo_view(
        db, tenant_id=seeded_demo["tenant_id"], persona="employee"
    )
    headers = {"Authorization": f"Bearer {switched['access_token']}"}
    who = await client.get("/api/auth/me", headers=headers)
    card = await client.get("/api/employees/me", headers=headers)
    assert card.status_code == 200 and "employee" in who.json()["roles"], (
        "the pass proves nothing unless it runs as a seeded employee who holds "
        f"the role the seed grants: {who.text} {card.text[:200]}"
    )
    problems = await crawl(
        client,
        db,
        seeded_demo["tenant_id"],
        [route for route in get_routes(enterprise=False) if not route.param_convertors],
        lambda path: headers,
        sources={},
        query=QUERY,
        not_crawled={},
        not_200=None,
    )
    assert not problems, "\n" + "\n".join(problems)
