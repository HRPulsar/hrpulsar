import uuid
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access_scope import ADMIN_ROLE_CODES, authored_only, require_section_reads
from app.core.errors import AppError
from app.core.sections import require_section
from app.database import get_db
from app.modules.assessment import group_analytics, pdp_service, service
from app.modules.assessment.schemas import (
    AnswerRecord,
    AnswerScaleCreate,
    AnswerScaleDeleteResult,
    AnswerScaleDetailRead,
    AnswerScaleUpdate,
    AssessmentCreate,
    AssessmentDetail,
    AssessmentGroupDetail,
    AssessmentGroupUpdate,
    AssessmentList,
    AssessmentRead,
    AssessmentResultRead,
    AssessmentUpdate,
    BulkStatusChange,
    BulkStatusChangeResult,
    CalibrateRequest,
    CalibrateTotalsRequest,
    CompetenceCriteriaItem,
    CPAAnalytics,
    CPACreate,
    CPACriteriaCreate,
    CPACriteriaRead,
    CPADetail,
    CPAParticipantAdd,
    CPAParticipantRead,
    CPARead,
    CriteriaUpdate,
    DetailedResultsResponse,
    ExternalAnswerSubmit,
    ExternalAssessmentInfo,
    ExternalReviewerCreate,
    ExternalReviewerRead,
    GradeOption,
    GroupAnalyticsResponse,
    GroupedAssessmentList,
    MassAssessmentCreate,
    ParticipantAdd,
    ParticipantRead,
    PDPCommentCreate,
    PDPCommentRead,
    PDPCreate,
    PDPDetail,
    PDPItemCreate,
    PDPItemPassUpdate,
    PDPItemRead,
    PDPItemReorder,
    PDPItemUpdate,
    PDPMaterialCreate,
    PDPMaterialRead,
    PDPMaterialUpdate,
    PDPRead,
    PDPUpdate,
    PDPVersionDetail,
    PDPVersionRead,
    ScaleAssign,
    SpecializationOption,
    StatusChange,
)
from app.modules.assessment.scope import (
    AssessmentViewer,
    assert_assessee_in_scope,
    assert_assessees_in_scope,
    assessment_group_scope,
    assessment_scope,
    assessment_viewer,
    cpa_scope,
    detailed_results_scope,
    pdp_scope,
    pdp_status_scope,
    reads_plans,
    runs_plans,
)
from app.modules.auth.dependencies import get_current_user, require_role
from app.modules.auth.models import User

router = APIRouter(tags=["assessments"])

# HRP-907: the seeded ``assessment_statuses`` codes. A closed set, so a typo in
# ``GET /assessments?status=`` answers 422 instead of a silent total of 0.
AssessmentStatusCode = Literal[
    "draft",
    "sent",
    "in_progress",
    "on_review",
    "summarizing",
    "await_result",
    "done",
    "cancelled",
]

# HRP-826: running assessments - single and mass, calibration, external
# reviewers, detailed results, CPA - asks the tenant's ``assessments`` row
# for ``manage`` in place of the admin/manager role list; whose assessment
# it is stays ``assessment_scope``'s answer. Respondents answer at
# ``view``, so the section guards itself and these routes carry the level.
# The answer-scale catalogue keeps its admin/hr role gate (HRP-631).
_manage_assessments = require_section("assessments", "manage")
# QA 27.10: admin, hr and manager read the section's list at ``view`` too,
# read-only - so the detailed results it opens read at that level.
_read_assessments = require_section_reads("assessments")


# --- Assessment CRUD ---


@router.post("/assessments", response_model=AssessmentRead, status_code=201)
async def create_assessment(
    data: AssessmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    await assert_assessee_in_scope(db, current_user, data.employee_id)
    return await service.create_assessment(
        db, current_user.tenant_id, current_user.id, data, viewer=viewer
    )


@router.get("/assessments", response_model=AssessmentList)
async def list_assessments(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    employee_id: uuid.UUID | None = None,
    # HRP-907: the dashboard's Active assessments block reads ``total`` per
    # status — a page of 100 rows capped every count at 100.
    status: list[AssessmentStatusCode] | None = Query(None),
    q: str | None = Query(default=None, max_length=255),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    items, total = await service.list_assessments(
        db,
        current_user.tenant_id,
        employee_id,
        skip,
        limit,
        visible_employee_ids=viewer.visible,
        participant_user_id=current_user.id,
        restrict_to_active=not viewer.reads,
        status_codes=status,
        q=q,
        viewer=viewer,
    )
    return {"items": items, "total": total}


@router.get("/assessments/{assessment_id}", response_model=AssessmentDetail)
async def get_assessment(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.get_assessment_detail(
        db,
        current_user.tenant_id,
        assessment_id,
        visible_employee_ids=viewer.visible,
        participant_user_id=current_user.id,
        restrict_to_active=not viewer.reads,
        viewer=viewer,
    )


@router.post("/assessments/{assessment_id}/status", response_model=AssessmentRead)
async def change_status(
    assessment_id: uuid.UUID,
    data: StatusChange,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.change_status(
        db, current_user.tenant_id, assessment_id, data.status_code, viewer=viewer
    )


@router.patch("/assessments/{assessment_id}", response_model=AssessmentRead)
async def update_assessment(
    assessment_id: uuid.UUID,
    data: AssessmentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    # Honour PATCH semantics: only forward fields the client actually sent.
    # `data.ended_at = None` means "clear deadline"; absence means "leave it".
    kwargs: dict[str, Any] = {}
    if "title" in data.model_fields_set:
        kwargs["title"] = data.title
    if "ended_at" in data.model_fields_set:
        kwargs["ended_at"] = data.ended_at
    return await service.update_assessment(
        db, current_user.tenant_id, assessment_id, **kwargs, viewer=viewer
    )


# --- Participants ---


@router.post(
    "/assessments/{assessment_id}/participants",
    response_model=ParticipantRead,
    status_code=201,
)
async def add_participant(
    assessment_id: uuid.UUID,
    data: ParticipantAdd,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
):
    return await service.add_participant(
        db, current_user.tenant_id, assessment_id, data
    )


# --- Competences / Criteria ---


class _LegacyCompetenceIds(BaseModel):
    """``competences`` name their level (HRP-1171); bare ``competence_ids``
    carry none, so a non-empty list of them is refused like a level-less
    item. A body with neither is refused too."""

    competences: list[CompetenceCriteriaItem] | None = None
    competence_ids: list[uuid.UUID] | None = Field(
        default=None,
        deprecated=True,
        description=(
            "Deprecated (HRP-1171): ids carry no level, so a non-empty list "
            "answers 400 assessment_competence_level_required. Send "
            "`competences` with a skill_level_id each."
        ),
    )


@router.post("/assessments/{assessment_id}/competences", status_code=201)
async def add_competences(
    assessment_id: uuid.UUID,
    data: _LegacyCompetenceIds,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
):
    items = (data.competences or []) + [
        CompetenceCriteriaItem(competence_id=cid) for cid in data.competence_ids or []
    ]
    return await service.add_competences(
        db, current_user.tenant_id, assessment_id, items
    )


@router.put("/assessments/{assessment_id}/criteria", response_model=AssessmentDetail)
async def set_assessment_criteria(
    assessment_id: uuid.UUID,
    data: CriteriaUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.set_assessment_criteria(
        db, current_user.tenant_id, assessment_id, data, viewer=viewer
    )


@router.put(
    "/assessment-groups/{group_id}/criteria", response_model=AssessmentGroupDetail
)
async def set_group_criteria(
    group_id: uuid.UUID,
    data: CriteriaUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_group_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.set_group_criteria(
        db, current_user.tenant_id, group_id, data, viewer=viewer
    )


@router.get(
    "/assessments/criteria/specializations",
    response_model=list[SpecializationOption],
)
async def list_criteria_specializations(
    include_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
):
    # HRP-292: include_id keeps a saved-but-deactivated specialization
    # selectable in the criteria sheet.
    return await service.list_criteria_specializations(
        db, current_user.tenant_id, include_id=include_id
    )


@router.get(
    "/assessments/criteria/specializations/{specialization_id}/grades",
    response_model=list[GradeOption],
)
async def list_criteria_grades(
    specialization_id: uuid.UUID,
    include_id: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
):
    return await service.list_criteria_grades(
        db, current_user.tenant_id, specialization_id, include_id=include_id
    )


# --- Answers ---


@router.post("/assessments/{assessment_id}/answers", status_code=201)
async def record_answer(
    assessment_id: uuid.UUID,
    data: AnswerRecord,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await service.record_answer(
        db, current_user.tenant_id, current_user.id, assessment_id, data
    )


@router.get("/assessments/{assessment_id}/my-answers")
async def get_my_answers(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """HRP-146: caller's own draft answers so the survey Sheet can
    rehydrate previously selected options when reopened."""
    return await service.get_participant_answers(
        db, current_user.tenant_id, current_user.id, assessment_id
    )


# --- Results ---


@router.get(
    "/assessments/{assessment_id}/results", response_model=list[AssessmentResultRead]
)
async def get_results(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    # HRP-112: results inherit the same scope fence as `GET /assessments/{id}`.
    # Without this, a restricted caller can read calibrated scores via the URL.
    return await service.get_results(
        db,
        current_user.tenant_id,
        assessment_id,
        visible_employee_ids=viewer.visible,
        participant_user_id=current_user.id,
        restrict_to_active=not viewer.reads,
        viewer=viewer,
    )


@router.get(
    "/assessments/{assessment_id}/detailed-results",
    response_model=DetailedResultsResponse,
)
async def get_detailed_results(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_read_assessments),
    viewer: AssessmentViewer = Depends(assessment_viewer),
    _scope: None = Depends(detailed_results_scope),
):
    """HRP-154: per-competence/skill-level/indicator breakdown for the
    Results page. Whoever reads the section's list (HRP-826: ``manage``
    on the section, which ``platform_admin`` always reaches, or ``view``
    for admin, hr and manager - QA 27.10); a respondent gets 403, and
    so does the assessee of an assessment somebody else started, whatever
    their role (HRP-1226, ``detailed_results_scope``). The
    employee-id scope from ``get_results`` is reused so a manager
    can't peek at out-of-division assessments via the URL.
    """
    return await service.get_detailed_results(
        db,
        current_user.tenant_id,
        assessment_id,
        visible_employee_ids=viewer.visible,
    )


@router.post(
    "/assessments/{assessment_id}/calibrate", response_model=list[AssessmentResultRead]
)
async def calibrate(
    assessment_id: uuid.UUID,
    data: CalibrateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
):
    return await service.calibrate(
        db, current_user.tenant_id, assessment_id, data.results
    )


# HRP-185: per-indicator Total calibration -----------------------------------


@router.post(
    "/assessments/{assessment_id}/calibration/start",
    response_model=AssessmentDetail,
)
async def start_calibration(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.start_calibration(
        db, current_user.tenant_id, assessment_id, viewer=viewer
    )


@router.post(
    "/assessments/{assessment_id}/calibration/save",
    response_model=AssessmentDetail,
)
async def save_calibration(
    assessment_id: uuid.UUID,
    data: CalibrateTotalsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.save_calibration(
        db, current_user.tenant_id, assessment_id, data.totals, viewer=viewer
    )


@router.post(
    "/assessments/{assessment_id}/calibration/cancel",
    response_model=AssessmentDetail,
)
async def cancel_calibration(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.cancel_calibration(
        db, current_user.tenant_id, assessment_id, viewer=viewer
    )


# --- Answer Scales ---


@router.get("/answer-scales", response_model=list[AnswerScaleDetailRead])
async def list_scales(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await service.list_scales(db, current_user.tenant_id)


@router.post("/answer-scales", response_model=AnswerScaleDetailRead, status_code=201)
async def create_answer_scale(
    data: AnswerScaleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin", "hr")),
):
    return await service.create_answer_scale(db, current_user.tenant_id, data)


@router.get("/answer-scales/{scale_id}", response_model=AnswerScaleDetailRead)
async def get_answer_scale(
    scale_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await service.get_answer_scale(db, current_user.tenant_id, scale_id)


@router.put("/answer-scales/{scale_id}", response_model=AnswerScaleDetailRead)
async def update_answer_scale(
    scale_id: uuid.UUID,
    data: AnswerScaleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin", "hr")),
):
    return await service.update_answer_scale(db, current_user.tenant_id, scale_id, data)


@router.delete("/answer-scales/{scale_id}", response_model=AnswerScaleDeleteResult)
async def delete_answer_scale(
    scale_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin", "hr")),
):
    return await service.delete_answer_scale(db, current_user.tenant_id, scale_id)


@router.put("/assessments/{assessment_id}/scale", response_model=AssessmentDetail)
async def set_assessment_scale(
    assessment_id: uuid.UUID,
    data: ScaleAssign,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.set_assessment_scale(
        db, current_user.tenant_id, assessment_id, data.scale_id, viewer=viewer
    )


@router.put("/assessment-groups/{group_id}/scale", response_model=AssessmentGroupDetail)
async def set_group_scale(
    group_id: uuid.UUID,
    data: ScaleAssign,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_group_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.set_group_scale(
        db, current_user.tenant_id, group_id, data.scale_id, viewer=viewer
    )


# --- Mass Assessment (Groups) ---


@router.post(
    "/assessment-groups",
    response_model=AssessmentGroupDetail,
    status_code=201,
)
async def create_mass_assessment(
    data: MassAssessmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    await assert_assessees_in_scope(db, current_user, data.employee_ids)
    return await service.create_mass_assessment(
        db, current_user.tenant_id, current_user.id, data, viewer=viewer
    )


# HRP-826 (QA 13.10): the two tabs every level opens on /assessments -
# "My assessments" and "To do" (see ``service.list_assessments_grouped``).
# Both answer for the caller as a participant whatever their level or read
# scope, so a division head sees only their own there.
AssessmentTab = Literal["mine", "todo"]


@router.get("/assessments-grouped/todo-count")
async def count_my_assessments_to_do(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    """The N of the "To do (N)" tab (HRP-826), one COUNT (HRP-1126)."""
    return {
        "count": await service.count_assessments_to_do(
            db, current_user.tenant_id, current_user.id
        )
    }


@router.get("/assessments-grouped", response_model=GroupedAssessmentList)
async def list_assessments_grouped(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    tab: AssessmentTab | None = None,
    # HRP-193: server-side filters so X-Y of N + pagination follow the
    # filtered slice instead of the (already-paged) raw list. Mirrors
    # the contract used by /employees: case-insensitive search + repeated
    # query params for multi-select filters (type=self&type=360&status=cancelled).
    search: str | None = Query(None, max_length=200),
    type: list[str] | None = Query(None),
    status: list[str] | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    items, total = await service.list_assessments_grouped(
        db,
        current_user.tenant_id,
        skip,
        limit,
        visible_employee_ids=viewer.visible,
        participant_user_id=current_user.id,
        restrict_to_active=not viewer.reads,
        search=search,
        type_codes=type,
        status_codes=status,
        tab=tab,
        viewer=viewer,
    )
    return {"items": items, "total": total}


@router.get("/assessment-groups/{group_id}", response_model=AssessmentGroupDetail)
async def get_assessment_group(
    group_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.get_assessment_group(
        db,
        current_user.tenant_id,
        group_id,
        visible_employee_ids=viewer.visible,
        participant_user_id=current_user.id,
        restrict_to_active=not viewer.reads,
        viewer=viewer,
    )


@router.get(
    "/assessment-groups/{group_id}/analytics",
    response_model=GroupAnalyticsResponse,
)
async def get_group_analytics(
    group_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    """HRP-528: aggregated analytics for a mass assessment.

    Read-only companion to ``GET /assessment-groups/{group_id}``, and it must
    carry exactly the same guard: tenant check plus the HRP-40 scope predicate
    (subtree / participant) and the Draft filter for regular employees.
    Without the scope arguments this route would hand any authenticated user
    every assessee's results in the group — the group page's own endpoint is
    scoped, so an unscoped analytics route would be the way around it.

    The scope predicate alone is not enough, though: its participant arm lets
    a respondent through to a colleague's child assessment, and this payload
    carries the results (percent, per-competence and per-grade matches) that
    ``GET /assessments/{id}/results`` deliberately withholds from an
    employee-only caller. Hence the same ``hide_results_for_employee`` gate as
    on the results route.
    """
    return await group_analytics.get_group_analytics(
        db,
        current_user.tenant_id,
        group_id,
        visible_employee_ids=viewer.visible,
        participant_user_id=current_user.id,
        restrict_to_active=not viewer.reads,
        hide_results_for_employee=not viewer.reads,
    )


@router.patch(
    "/assessment-groups/{group_id}",
    response_model=AssessmentGroupDetail,
)
async def update_assessment_group(
    group_id: uuid.UUID,
    data: AssessmentGroupUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_group_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.update_assessment_group(
        db, current_user.tenant_id, group_id, title=data.title, viewer=viewer
    )


@router.post(
    "/assessment-groups/{group_id}/status",
    response_model=BulkStatusChangeResult,
)
async def bulk_change_status(
    group_id: uuid.UUID,
    data: BulkStatusChange,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_group_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.bulk_change_status(
        db, current_user.tenant_id, group_id, data.status_code, viewer=viewer
    )


# --- CPA ---


@router.post("/cpa", response_model=CPARead, status_code=201)
async def create_cpa(
    data: CPACreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
):
    return await service.create_cpa(db, current_user.tenant_id, current_user.id, data)


@router.get("/cpa", response_model=list[CPARead])
async def list_cpas(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
):
    # HRP-640: below the admin level one's own rounds only.
    return await service.list_cpas(
        db, current_user.tenant_id, author_id=authored_only(current_user)
    )


@router.get("/cpa/{cpa_id}", response_model=CPADetail)
async def get_cpa_detail(
    cpa_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(cpa_scope),
):
    return await service.get_cpa_detail(db, current_user.tenant_id, cpa_id)


@router.post("/cpa/{cpa_id}/criteria", response_model=CPACriteriaRead, status_code=201)
async def add_cpa_criteria(
    cpa_id: uuid.UUID,
    data: CPACriteriaCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(cpa_scope),
):
    return await service.add_cpa_criteria(db, current_user.tenant_id, cpa_id, data)


@router.post(
    "/cpa/{cpa_id}/participants", response_model=CPAParticipantRead, status_code=201
)
async def add_cpa_participant(
    cpa_id: uuid.UUID,
    data: CPAParticipantAdd,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(cpa_scope),
):
    return await service.add_cpa_participant(db, current_user.tenant_id, cpa_id, data)


@router.get("/cpa/{cpa_id}/analytics", response_model=CPAAnalytics)
async def get_cpa_analytics(
    cpa_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(cpa_scope),
    viewer: AssessmentViewer = Depends(assessment_viewer),
):
    return await service.get_cpa_analytics(
        db,
        current_user.tenant_id,
        cpa_id,
        visible_employee_ids=viewer.visible,
        viewer=viewer,
    )


class CPACopyRequest(BaseModel):
    title: str = Field(max_length=255)


@router.post("/cpa/{cpa_id}/copy", response_model=CPARead, status_code=201)
async def copy_cpa(
    cpa_id: uuid.UUID,
    data: CPACopyRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(cpa_scope),
):
    return await service.copy_cpa(
        db, current_user.tenant_id, current_user.id, cpa_id, data.title
    )


# ===================================================================
# GF4: External Reviewers (anonymous / open access)
# ===================================================================


@router.post(
    "/assessments/{assessment_id}/external-reviewers",
    response_model=ExternalReviewerRead,
    status_code=201,
)
async def create_external_reviewer(
    assessment_id: uuid.UUID,
    data: ExternalReviewerCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
):
    return await service.create_external_reviewer(
        db, current_user.tenant_id, assessment_id, data.name, data.email, data.role
    )


@router.get(
    "/assessments/{assessment_id}/external-reviewers",
    response_model=list[ExternalReviewerRead],
)
async def list_external_reviewers(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
):
    return await service.list_external_reviewers(
        db, current_user.tenant_id, assessment_id
    )


@router.delete(
    "/assessments/{assessment_id}/external-reviewers/{reviewer_id}",
    response_model=ExternalReviewerRead,
)
async def delete_external_reviewer(
    assessment_id: uuid.UUID,
    reviewer_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_assessments),
    _scope: None = Depends(assessment_scope),
):
    return await service.delete_external_reviewer(
        db, current_user.tenant_id, assessment_id, reviewer_id
    )


# --- Public endpoints (no auth) ---


@router.get("/review/{token}", response_model=ExternalAssessmentInfo)
async def get_external_assessment(
    token: str,
    db: AsyncSession = Depends(get_db),
):
    return await service.get_external_assessment(db, token)


@router.post("/review/{token}/submit")
async def submit_external_answers(
    token: str,
    data: ExternalAnswerSubmit,
    db: AsyncSession = Depends(get_db),
):
    return await service.submit_external_answers(db, token, data.answers)


# ===================================================================
# PDP
# ===================================================================

# HRP-825: authoring a plan asks the tenant's ``development`` row for
# ``manage`` in place of the admin/manager role list; whose plan it is
# stays ``pdp_scope``'s answer. The owner and the reviewer drive their
# half (status, item checkboxes, comments) at ``view`` - hence the
# section guards itself and these routes carry the level.
_manage_plans = require_section("development", "manage")



@router.post("/pdp", response_model=PDPRead, status_code=201)
async def create_pdp(
    data: PDPCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
):
    await assert_assessee_in_scope(db, current_user, data.employee_id)
    return await pdp_service.create_pdp(
        db, current_user.tenant_id, current_user.id, data
    )


# HRP-825 (QA 13.10): the two tabs every level opens on /development -
# "My plans" (where the caller is the plan's employee, once it left Draft)
# and "To do" (the same in Sent, In progress or Returned). Both answer for
# the caller's own employee row whatever their level or read scope.
PDPTab = Literal["mine", "todo"]
_PDP_TODO_STATUSES = ("sent", "in_progress", "returned")


async def _own_pdps(db: AsyncSession, current_user: User, tab: PDPTab) -> list[dict]:
    from app.core.access_scope import get_current_employee

    own = await get_current_employee(db, current_user)
    if own is None:
        return []
    return await pdp_service.list_pdps(
        db,
        current_user.tenant_id,
        own.id,
        visible_employee_ids=None,
        hide_drafts=True,
        statuses=_PDP_TODO_STATUSES if tab == "todo" else None,
    )


@router.get("/pdp/todo-count")
async def count_my_pdps_to_do(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    """The N of the "To do (N)" tab (HRP-825)."""
    return {"count": len(await _own_pdps(db, current_user, "todo"))}


@router.get("/pdp", response_model=list[PDPRead])
async def list_pdps(
    employee_id: uuid.UUID | None = None,
    tab: PDPTab | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.core.access_scope import get_visible_employee_ids

    if tab is not None:
        return await _own_pdps(db, current_user, tab)
    visible_ids = await get_visible_employee_ids(db, current_user)
    # HRP-19 + HRP-142: only the plan owner is hidden from drafts (their own
    # authoring queue is irrelevant to them). Admins/HR/platform_admin and
    # division managers (incl. deputies) see drafts inside their visibility
    # scope so they can pick up Plans created for their team. HRP-825: the
    # manager role is the section's level now - ``manage``, or ``view`` for
    # admin, hr and manager, who read the section's list (QA 27.10).
    privileged = await reads_plans(db, current_user)
    return await pdp_service.list_pdps(
        db,
        current_user.tenant_id,
        employee_id,
        visible_employee_ids=visible_ids,
        hide_drafts=not privileged,
    )


@router.get("/pdp/{pdp_id}", response_model=PDPDetail)
async def get_pdp(
    pdp_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _scope: None = Depends(pdp_status_scope),
):
    return await pdp_service.get_pdp_detail(
        db,
        current_user.tenant_id,
        pdp_id,
        viewer_user_id=current_user.id,
    )


@router.patch("/pdp/{pdp_id}", response_model=PDPRead)
async def update_pdp(
    pdp_id: uuid.UUID,
    data: PDPUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.update_pdp(db, current_user.tenant_id, pdp_id, data)


@router.post("/pdp/{pdp_id}/status", response_model=PDPRead)
async def change_pdp_status(
    pdp_id: uuid.UUID,
    data: StatusChange,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _scope: None = Depends(pdp_status_scope),
):
    # HRP-19: the plan owner needs a single transition path — submit for
    # review — out of sent / in_progress / returned. Whoever runs plans
    # keeps the full transition graph (HRP-825: admin-level or ``manage``).
    # We do the role/owner split here rather than via two endpoints so the
    # frontend keeps using one URL.
    privileged = await runs_plans(db, current_user)
    if not privileged:
        from fastapi import status as http_status
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.modules.assessment.models import PDP, PDPItem

        pdp = await pdp_service._get_pdp(db, current_user.tenant_id, pdp_id)
        employee_user_id = getattr(getattr(pdp, "employee", None), "user_id", None)
        is_owner = employee_user_id is not None and employee_user_id == current_user.id
        owner_allowed = (
            is_owner
            and pdp.status in {"sent", "in_progress", "returned"}
            and data.status_code == "review"
        )
        if not owner_allowed:
            raise AppError(
                "pdp_status_change_forbidden", http_status.HTTP_403_FORBIDDEN
            )
        # HRP-19 case 2: the owner can only submit for review once every item
        # is marked passed. UI keeps the button disabled until then but we
        # block bypass at the API too.
        items_result = await db.execute(
            select(PDP).options(selectinload(PDP.items)).where(PDP.id == pdp_id)
        )
        pdp_with_items = items_result.scalar_one()
        items: list[PDPItem] = list(pdp_with_items.items)
        if not items or any(not it.is_passed for it in items):
            raise AppError(
                "pdp_mark_all_items_before_review",
                http_status.HTTP_409_CONFLICT,
            )
        # HRP-19 case 3: the strict transition map only allows admins to
        # bounce a returned plan back to sent/cancelled, but the owner can
        # legitimately submit for review out of ``returned``. We've already
        # confirmed the owner case above, so let the service skip the map.
        return await pdp_service.change_pdp_status(
            db,
            current_user.tenant_id,
            pdp_id,
            data.status_code,
            bypass_transition_check=True,
            user_id=current_user.id,
        )
    return await pdp_service.change_pdp_status(
        db, current_user.tenant_id, pdp_id, data.status_code, user_id=current_user.id
    )


@router.post("/pdp/{pdp_id}/items", response_model=PDPItemRead, status_code=201)
async def add_pdp_item(
    pdp_id: uuid.UUID,
    data: PDPItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.add_item(db, current_user.tenant_id, pdp_id, data)


@router.patch("/pdp/{pdp_id}/items/{item_id}", response_model=PDPItemRead)
async def update_pdp_item(
    pdp_id: uuid.UUID,
    item_id: uuid.UUID,
    data: PDPItemUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.update_item(
        db, current_user.tenant_id, pdp_id, item_id, data
    )


@router.delete("/pdp/{pdp_id}/items/{item_id}", status_code=204)
async def delete_pdp_item(
    pdp_id: uuid.UUID,
    item_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    await pdp_service.delete_item(db, current_user.tenant_id, pdp_id, item_id)
    return None


@router.post("/pdp/{pdp_id}/items/reorder", response_model=list[PDPItemRead])
async def reorder_pdp_items(
    pdp_id: uuid.UUID,
    data: PDPItemReorder,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.reorder_items(
        db, current_user.tenant_id, pdp_id, data.ordered_ids
    )


@router.post("/pdp/{pdp_id}/items/{item_id}/pass")
async def mark_item_passed(
    pdp_id: uuid.UUID,
    item_id: uuid.UUID,
    data: PDPItemPassUpdate = Body(default=PDPItemPassUpdate()),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _scope: None = Depends(pdp_status_scope),
):
    # HRP-13/19/130: who can toggle depends on the plan status — owner while
    # the plan is in sent/in_progress/returned, admin or assigned reviewer
    # while it's under review. The service enforces both axes.
    is_admin = any(r.code in ADMIN_ROLE_CODES for r in current_user.roles)
    return await pdp_service.mark_item_passed(
        db,
        current_user.tenant_id,
        pdp_id,
        item_id,
        current_user.id,
        is_passed=data.is_passed,
        is_admin=is_admin,
    )


@router.post(
    "/pdp/{pdp_id}/items/{item_id}/materials",
    response_model=PDPMaterialRead,
    status_code=201,
)
async def add_pdp_material(
    pdp_id: uuid.UUID,
    item_id: uuid.UUID,
    data: PDPMaterialCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.add_material(
        db, current_user.tenant_id, pdp_id, item_id, data
    )


@router.patch(
    "/pdp/{pdp_id}/items/{item_id}/materials/{material_id}",
    response_model=PDPMaterialRead,
)
async def update_pdp_material(
    pdp_id: uuid.UUID,
    item_id: uuid.UUID,
    material_id: uuid.UUID,
    data: PDPMaterialUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.update_material(
        db, current_user.tenant_id, pdp_id, item_id, material_id, data
    )


@router.delete(
    "/pdp/{pdp_id}/items/{item_id}/materials/{material_id}",
    status_code=204,
)
async def delete_pdp_material(
    pdp_id: uuid.UUID,
    item_id: uuid.UUID,
    material_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    await pdp_service.delete_material(
        db, current_user.tenant_id, pdp_id, item_id, material_id
    )
    return None


@router.post("/pdp/{pdp_id}/comments", response_model=PDPCommentRead, status_code=201)
async def add_pdp_comment(
    pdp_id: uuid.UUID,
    data: PDPCommentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _scope: None = Depends(pdp_status_scope),
):
    # Whoever runs plans comments (the admin tier and ``manage``, as in
    # 2.5.4); anyone else comments on the plans they own or review - a
    # manager at ``view`` reads their subtree's plans as they are (QA 27.10).
    if not await runs_plans(db, current_user):
        pdp = await pdp_service._get_pdp(db, current_user.tenant_id, pdp_id)
        owner = getattr(getattr(pdp, "employee", None), "user_id", None)
        reviewer = await pdp_service._resolve_reviewer_user_id(db, pdp)
        if current_user.id not in (owner, reviewer):
            raise AppError("auth_insufficient_permissions", 403)
    return await pdp_service.add_comment(
        db, current_user.tenant_id, pdp_id, current_user.id, data
    )


# --- GF12: PDP Versions ---


@router.get("/pdp/{pdp_id}/versions", response_model=list[PDPVersionRead])
async def list_pdp_versions(
    pdp_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _scope: None = Depends(pdp_status_scope),
):
    return await pdp_service.list_versions(db, current_user.tenant_id, pdp_id)


@router.get("/pdp/{pdp_id}/versions/{version_id}", response_model=PDPVersionDetail)
async def get_pdp_version(
    pdp_id: uuid.UUID,
    version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _scope: None = Depends(pdp_status_scope),
):
    return await pdp_service.get_version(db, current_user.tenant_id, pdp_id, version_id)


@router.post("/pdp/{pdp_id}/versions/{version_id}/restore")
async def restore_pdp_version(
    pdp_id: uuid.UUID,
    version_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manage_plans),
    _scope: None = Depends(pdp_scope),
):
    return await pdp_service.restore_version(
        db, current_user.tenant_id, pdp_id, version_id
    )
