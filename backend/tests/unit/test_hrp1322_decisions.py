"""HRP-1322: vacancy first, then the decision - the queue and the list.

The decisions queue gives every candidacy one status, computed in one
place and read by both views of a vacancy and by the candidate page. The
manager's score has two writers - the assessment rounds and the short
dialog - and the rounds outrank the dialog. The vacancy list leads with
open vacancies and a draft says what Publish would refuse it on.

The search has its own file, ``test_hrp1322_search.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from app.modules.recruitment import (
    audit_service,
    gdpr_service,
    service,
    settings_service,
    vacancy_service,
)
from app.modules.recruitment import manager_assessment_service as rounds
from app.modules.recruitment.candidate_service import decision_status
from app.modules.recruitment.manager_assessment_schemas import RoundCreate
from app.modules.recruitment.models import (
    AIAnalysisRun,
    Candidate,
    CandidateFile,
    CandidateVacancy,
    Interview,
    InterviewSegment,
    Vacancy,
)
from app.modules.recruitment.schemas import (
    AssessmentScoreCreate,
    CandidateVacancyPatch,
    VacancyProfileUpdate,
)
from app.modules.recruitment.score_normalization import gap_reaches
from app.modules.recruitment.settings_schemas import MatrixSettingsUpdate
from sqlalchemy import event, update

from tests.unit.test_hrp727_manager_score_round import (
    _score_round,
    _vacancy_with_scale,
)
from tests.unit.test_recruitment_manager_scope import (
    _headers,
    hiring,  # noqa: F401 - a fixture
)
from tests.unit.test_recruitment_section_access import SCOPE, _refused


def _scale(*values: int) -> dict:
    top = max(values) - min(values)
    return {
        "name": f"Scale {min(values)}-{max(values)}",
        "levels": [
            {
                "value": v,
                "label": str(v),
                "weight": round(100 * (v - min(values)) / top),
            }
            for v in values
        ],
    }


STANDARD_1_4 = _scale(1, 2, 3, 4)


# ---------------------------------------------------------------------------
# The status rule, as the ticket states it
# ---------------------------------------------------------------------------

# What is known about a candidacy -> the status it reads, and what a
# "needs evidence" one is missing. Unnamed facts are the calm ones: an
# active stage, a resume on file, no manager score, an AI score, no
# divergence.
STATUS_CASES = [
    # The ticket's six lines.
    ("no file", {"has_resume": False}, "needs_evidence", "resume"),
    ("a file, no manager score", {}, "needs_decision", None),
    (
        "both scores, a point apart",
        {"manager_score": 4.0, "diverges": True},
        "scores_diverge",
        None,
    ),
    ("the scores agree", {"manager_score": 3.0}, "aligned", None),
    (
        "hired without the manager score",
        {"stage_type": "terminal_positive"},
        "hired_score_missing",
        None,
    ),
    (
        "hired",
        {"stage_type": "terminal_positive", "manager_score": 3.0},
        "hired",
        None,
    ),
    ("rejected", {"stage_type": "terminal_negative"}, "rejected", None),
    # Agreement takes two scores: a manager's score and no AI score to
    # compare it with waits for the analysis, it is not "aligned".
    (
        "a manager score, no AI score",
        {"manager_score": 3.0, "has_ai_score": False},
        "needs_evidence",
        "ai_analysis",
    ),
    # A competence the two disagree on shows a chip; the status follows the
    # chip even while the overall AI score is missing.
    (
        "a manager score, no overall AI score, a diverging competence",
        {"manager_score": 3.0, "has_ai_score": False, "diverges": True},
        "scores_diverge",
        None,
    ),
    # The candidate withdrew: closed, in neither queue, and not "rejected".
    ("withdrew", {"stage_type": "terminal_neutral"}, "closed", None),
    (
        "withdrew with everything on file",
        {"stage_type": "terminal_neutral", "manager_score": 4.0, "diverges": True},
        "closed",
        None,
    ),
    # By the letter of the ticket the file is the resume: a transcript and
    # both scores do not stand in for it.
    (
        "no resume, a transcript and both scores",
        {"has_resume": False, "manager_score": 3.0},
        "needs_evidence",
        "resume",
    ),
    ("no stage set", {"stage_type": None}, "needs_decision", None),
    (
        "no stage set, no file",
        {"stage_type": None, "has_resume": False},
        "needs_evidence",
        "resume",
    ),
    # A closed candidacy says how it closed, whatever it lacks.
    (
        "rejected with no file",
        {"stage_type": "terminal_negative", "has_resume": False},
        "rejected",
        None,
    ),
    (
        "hired with no file",
        {"stage_type": "terminal_positive", "has_resume": False, "manager_score": 2.0},
        "hired",
        None,
    ),
    # The file comes before the score: nothing to decide on yet.
    (
        "no file and no manager score",
        {"has_resume": False, "has_ai_score": False},
        "needs_evidence",
        "resume",
    ),
    (
        "a file, neither score",
        {"has_ai_score": False},
        "needs_decision",
        None,
    ),
]


@pytest.mark.parametrize(
    ("known", "status", "missing"),
    [case[1:] for case in STATUS_CASES],
    ids=[case[0] for case in STATUS_CASES],
)
def test_a_candidacy_reads_the_status_the_ticket_gives_it(known, status, missing):
    facts = {
        "stage_type": "active",
        "has_resume": True,
        "manager_score": None,
        "has_ai_score": True,
        "diverges": False,
    } | known
    assert decision_status(**facts) == (status, missing)


@pytest.mark.parametrize(
    ("a", "b", "apart"),
    [(2.3, 1.3, True), (1.8, 2.8, True), (2.3, 1.4, False), (3.0, 3.0, False)],
)
def test_a_full_point_apart_does_not_hang_on_float_noise(a, b, apart):
    # 2.3 - 1.3 is 0.9999999999999998 and 2.8 - 1.8 is 0.9999999999999998.
    assert gap_reaches(a, b, 1.0) is apart
    assert gap_reaches(b, a, 1.0) is apart


# ---------------------------------------------------------------------------
# The queue: one row, one status, on every read
# ---------------------------------------------------------------------------


async def _funnel(db, tenant, user, scale=STANDARD_1_4):
    """A vacancy on ``scale`` with three people: no resume, a resume, a
    resume and an AI score of 0.5 (2.5 on the 1-4 scale)."""
    await service.seed_default_recruitment_stages(db, tenant.id)
    vacancy = Vacancy(
        tenant_id=tenant.id,
        title=f"Role {uuid.uuid4().hex[:5]}",
        owner_id=user.id,
        status="open",
        assessment_scale_snapshot=scale,
    )
    db.add(vacancy)
    await db.commit()
    stages = {
        s.code: s
        for s in await service._get_applicable_stages(db, tenant.id, vacancy.id)
    }
    out = {"vacancy": vacancy, "stages": stages}
    for key, resume, ai in (
        ("bare", None, None),
        ("filed", {"summary": "Go"}, None),
        ("scored", {"summary": "Go"}, 0.5),
    ):
        cand = Candidate(
            tenant_id=tenant.id, full_name=f"{key} person", parsed_resume_jsonb=resume
        )
        db.add(cand)
        await db.flush()
        cv = CandidateVacancy(
            tenant_id=tenant.id,
            candidate_id=cand.id,
            vacancy_id=vacancy.id,
            stage_id=stages["new"].id,
            ai_score=ai,
        )
        db.add(cv)
        await db.commit()
        out[key], out[f"{key}_cv"] = cand, cv
    return out


async def _interview(db, tenant, cv, *, transcript=None, segment=None, **more):
    interview = Interview(
        tenant_id=tenant.id, candidate_vacancy_id=cv.id, transcript=transcript, **more
    )
    db.add(interview)
    await db.flush()
    if segment is not None:
        db.add(
            InterviewSegment(
                tenant_id=tenant.id,
                interview_id=interview.id,
                speaker="candidate",
                start_sec=0,
                end_sec=5,
                text=segment,
            )
        )
    await db.commit()
    return interview


async def _resume_file(db, tenant, candidate, raw_text):
    db.add(
        CandidateFile(
            tenant_id=tenant.id,
            candidate_id=candidate.id,
            file_type="resume",
            original_filename="cv.pdf",
            mime_type="application/pdf",
            file_size=1024,
            parse_status="completed",
            raw_text=raw_text,
            parsed_data={"summary": raw_text},
        )
    )
    await db.commit()


async def _rows(client, vacancy_id, **params) -> dict[str, dict]:
    resp = await client.get(
        f"/api/recruitment/vacancies/{vacancy_id}/candidates/enriched", params=params
    )
    assert resp.status_code == 200, resp.text
    return {row["candidate_name"].split()[0]: row for row in resp.json()}


def _patch(client, cv, headers=None, **body):
    return client.patch(
        f"/api/recruitment/candidate-vacancies/{cv.id}", json=body, headers=headers
    )


async def test_the_list_says_what_each_person_waits_for(auth_client, db, tenant, user):
    fx = await _funnel(db, tenant, user)
    rows = await _rows(auth_client, fx["vacancy"].id)
    assert rows["bare"]["decision_status"] == "needs_evidence"
    assert rows["bare"]["evidence_missing"] == "resume"
    assert rows["bare"]["has_resume"] is False
    assert rows["filed"]["decision_status"] == "needs_decision"
    assert rows["filed"]["evidence_missing"] is None
    assert rows["filed"]["has_resume"] is True
    # The units the overall scores are compared in travel with the row.
    assert (rows["scored"]["scale_min"], rows["scored"]["scale_max"]) == (1.0, 4.0)
    assert rows["scored"]["ai_score_on_scale"] == 2.5
    assert rows["scored"]["has_manager_round"] is False
    # The public matrix answer names the ends of the scale, not its weights.
    matrix = await auth_client.get(
        f"/api/recruitment/vacancies/{fx['vacancy'].id}/assessment-matrix"
    )
    assert (matrix.json()["min_score"], matrix.json()["max_score"]) == (1.0, 4.0)
    assert "scale_levels" not in matrix.json()


@pytest.mark.parametrize(
    ("typed", "status", "percent"),
    [
        (3.0, "aligned", 67.0),
        (3.5, "scores_diverge", 83.5),
        (1.0, "scores_diverge", 0.0),
    ],
)
async def test_a_typed_manager_score_moves_the_status_at_once(
    auth_client, db, tenant, user, typed, status, percent
):
    """The score from the short dialog reaches no competence cell, so the
    overall half of the rule is what it moves: 2.5 against 3.0 agrees,
    one full point apart diverges (the default threshold, inclusive)."""
    fx = await _funnel(db, tenant, user)
    patched = await _patch(auth_client, fx["scored_cv"], manager_score=typed)
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["decision_status"] == status
    # No cell carries a percent for it, so the row says where the typed
    # score sits on the scale (weights 0 / 33 / 67 / 100) - the Manager
    # column sorts by that next to the cells' % match.
    assert (body["manager_percent"], body["manager_score_percent"]) == (None, percent)
    diverges = status == "scores_diverge"
    assert (body["score_divergence"], body["overall_divergence"]) == (
        diverges,
        diverges,
    )
    # The list - what the other view and the candidate page re-read - agrees.
    assert (await _rows(auth_client, fx["vacancy"].id))["scored"][
        "decision_status"
    ] == status


@pytest.mark.parametrize(("ai_raw", "typed"), [(0.1, 2.3), (0.6, 1.8)])
async def test_the_boundary_pair_diverges_whichever_way_the_floats_fall(
    auth_client, db, tenant, user, ai_raw, typed
):
    """1.3 against 2.3 and 2.8 against 1.8 on the 1-4 scale: exactly the
    threshold apart on paper, a hair under it in floats."""
    fx = await _funnel(db, tenant, user)
    await db.execute(
        update(CandidateVacancy)
        .where(CandidateVacancy.id == fx["scored_cv"].id)
        .values(ai_score=ai_raw)
    )
    await db.commit()
    body = (await _patch(auth_client, fx["scored_cv"], manager_score=typed)).json()
    assert abs(body["manager_score"] - body["ai_score_on_scale"]) < 1.0
    assert body["decision_status"] == "scores_diverge"


async def _boundary_competence(db, tenant, user, fx) -> None:
    """One competence the manager scores 2.3 and the AI 0.075 raw - 1.3 on
    the 1-5 scale, a hair under a point apart in floats. The 1-5 scale, so
    the manager's sheet score needs no rescaling from the tenant's."""
    from app.modules.recruitment.models import HumanAssessment

    await service.save_profile(
        db,
        tenant.id,
        fx["vacancy"].id,
        VacancyProfileUpdate(
            profile_data={"competences": [{"id": "go", "name": "Go"}]}
        ),
    )
    db.add_all(
        [
            HumanAssessment(
                tenant_id=tenant.id,
                candidate_vacancy_id=fx["scored_cv"].id,
                competence_id=service.normalize_competence_id("go"),
                evaluator_id=user.id,
                score=2.3,
            ),
            AIAnalysisRun(
                tenant_id=tenant.id,
                candidate_vacancy_id=fx["scored_cv"].id,
                mode="resume_only",
                status="completed",
                analysis_data={
                    "competence_assessments": [
                        {"competence_id": "go", "score": 0.075, "status": "assessed"}
                    ]
                },
            ),
        ]
    )
    await db.commit()


async def test_the_report_counts_the_boundary_pair_as_the_matrix_does(
    db, tenant, user, monkeypatch
):
    import io

    from app.config import settings as app_settings
    from app.modules.recruitment.schemas import ReportGenerateRequest
    from openpyxl import load_workbook

    from tests.conftest import TEST_DB_URL

    # The task opens its own sync engine on ``database_url``.
    monkeypatch.setattr(app_settings, "database_url", TEST_DB_URL)
    from app.modules.recruitment.tasks import generate_report_task

    fx = await _funnel(db, tenant, user, _scale(1, 2, 3, 4, 5))
    await _boundary_competence(db, tenant, user, fx)
    matrix = await service.get_assessment_matrix(db, tenant.id, fx["vacancy"].id)
    assert "scale_levels" not in matrix
    (on_screen,) = [
        c
        for c in matrix["candidates"]
        if c["candidate_vacancy_id"] == fx["scored_cv"].id
    ]
    assert [(c["manager_score"], c["ai_score"]) for c in on_screen["cells"]] == [
        (2.3, 1.3)
    ]
    assert on_screen["divergence_count"] == 1

    with patch("app.modules.recruitment.tasks.generate_report_task.delay") as delay:
        delay.return_value.id = "tid"
        queued = await service.enqueue_report(
            db,
            tenant.id,
            user.id,
            fx["vacancy"].id,
            ReportGenerateRequest(sections=["summary_ranking"]),
        )
    await db.commit()
    uploaded: dict[str, bytes] = {}

    def upload(data: bytes, path: str, content_type: str) -> str:
        uploaded["xlsx"] = data
        return f"http://example/{path}"

    monkeypatch.setattr("app.core.s3.upload_file", upload, raising=True)
    monkeypatch.setattr("app.core.s3.get_s3_client", lambda: None, raising=True)
    result = generate_report_task.run(str(queued["export_id"]), str(tenant.id))
    assert result["status"] == "completed", result

    sheet = load_workbook(io.BytesIO(uploaded["xlsx"]))["Summary"]
    notes = [cell.value for row in sheet.iter_rows() for cell in row]
    assert "* scored person: Manager and AI diverge on 1 competence(s)." in notes


async def test_the_next_questions_count_the_boundary_pair_as_the_matrix_does(
    db, tenant, user
):
    from app.modules.recruitment import question_service
    from app.modules.recruitment.models import AIAssessment, HumanAssessment

    fx = await _funnel(db, tenant, user)
    interview = await _interview(db, tenant, fx["scored_cv"], transcript="Go talk")
    competence = uuid.uuid4()
    db.add_all(
        [
            HumanAssessment(
                tenant_id=tenant.id,
                candidate_vacancy_id=fx["scored_cv"].id,
                competence_id=competence,
                evaluator_id=user.id,
                score=2.3,
            ),
            AIAssessment(
                tenant_id=tenant.id,
                interview_id=interview.id,
                competence_id=competence,
                score=1.3,
                status="assessed",
            ),
        ]
    )
    await db.commit()
    assert 2.3 - 1.3 < 1.0
    assert await question_service._collect_manager_divergence(
        db, tenant.id, fx["scored_cv"].id, [interview.id]
    ) == [{"competence_id": str(competence), "disagreed": True}]


async def test_a_manager_score_with_no_ai_score_waits_for_the_analysis(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    body = (await _patch(auth_client, fx["filed_cv"], manager_score=3.0)).json()
    assert body["ai_score_on_scale"] is None
    assert (body["decision_status"], body["evidence_missing"]) == (
        "needs_evidence",
        "ai_analysis",
    )
    assert body["has_resume"] is True


async def test_the_threshold_is_the_workspace_one(auth_client, db, tenant, user):
    fx = await _funnel(db, tenant, user)
    await service.patch_candidate_vacancy(
        db, tenant.id, fx["scored_cv"].id, CandidateVacancyPatch(manager_score=4.0)
    )
    assert (await _rows(auth_client, fx["vacancy"].id))["scored"][
        "decision_status"
    ] == "scores_diverge"
    await settings_service.update_matrix_settings(
        db, tenant.id, MatrixSettingsUpdate(divergence_threshold=2.0)
    )
    assert (await _rows(auth_client, fx["vacancy"].id))["scored"][
        "decision_status"
    ] == "aligned"


async def test_one_diverging_competence_is_enough(db, tenant, user):
    """The overall scores agree (3.0 against 2.5); a competence the two
    sit two levels apart on still makes the row diverge - the chip's count
    and the status are one rule, and the row says which half it is."""
    fx = await _funnel(db, tenant, user)
    competence = service.normalize_competence_id("go")
    await service.save_profile(
        db,
        tenant.id,
        fx["vacancy"].id,
        VacancyProfileUpdate(
            profile_data={"competences": [{"id": "go", "name": "Go"}]}
        ),
    )
    await service.record_human_assessment(
        db,
        tenant.id,
        fx["scored_cv"].id,
        user.id,
        AssessmentScoreCreate(competence_id=competence, score=4.0),
    )
    db.add(
        AIAnalysisRun(
            tenant_id=tenant.id,
            candidate_vacancy_id=fx["scored_cv"].id,
            mode="resume_only",
            status="completed",
            analysis_data={
                "competence_assessments": [
                    {"competence_id": "go", "score": 0.2, "status": "assessed"}
                ]
            },
        )
    )
    await db.execute(
        update(CandidateVacancy)
        .where(CandidateVacancy.id == fx["scored_cv"].id)
        .values(manager_score=3.0)
    )
    await db.commit()
    rows, _ = await service.list_vacancy_candidates_enriched(
        db, tenant.id, fx["vacancy"].id
    )
    row = next(r for r in rows if r["id"] == fx["scored_cv"].id)
    assert row["divergence_count"] == 1
    assert (row["overall_divergence"], row["score_divergence"]) == (False, True)
    assert row["decision_status"] == "scores_diverge"


async def test_a_closed_candidacy_reads_by_its_stage_type(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    stages = fx["stages"]

    async def move(cv, code):
        resp = await _patch(auth_client, cv, stage_id=str(stages[code].id))
        assert resp.status_code == 200, resp.text
        return resp.json()["decision_status"]

    # Hired without the manager's score is its own status; the score ends it.
    assert await move(fx["filed_cv"], "hired") == "hired_score_missing"
    scored = await _patch(auth_client, fx["filed_cv"], manager_score=3.0)
    assert scored.json()["decision_status"] == "hired"
    # Probation completed is a positive stage too - the type decides, not the name.
    assert await move(fx["filed_cv"], "probation_completed") == "hired"
    # Rejected outranks everything, a missing resume included.
    assert await move(fx["bare_cv"], "rejected") == "rejected"
    # Withdrew is a neutral ending: closed, not waiting for anybody's
    # decision and not called rejected.
    assert await move(fx["scored_cv"], "withdrew") == "closed"


# ---------------------------------------------------------------------------
# The manager's score: rounds outrank the short dialog
# ---------------------------------------------------------------------------


async def test_the_dialog_writes_the_score_while_there_is_no_round(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    cv = fx["scored_cv"]
    first = await _patch(auth_client, cv, manager_score=3.0)
    assert first.status_code == 200, first.text
    again = await _patch(auth_client, cv, manager_score=2.0)
    assert again.json()["manager_score"] == 2.0

    # The audit trail keeps what was typed and what it replaced.
    events, _ = await audit_service.list_events(
        db, tenant.id, action="candidate.update_stage", entity_id=cv.id
    )
    diffs = [e["payload_diff"]["manager_score"] for e in events]
    assert diffs == [{"before": 3.0, "after": 2.0}, {"before": None, "after": 3.0}]


async def test_a_stage_move_and_a_score_in_one_request_leave_one_audit_row(
    db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    cv = fx["scored_cv"]
    await service.patch_candidate_vacancy(
        db,
        tenant.id,
        cv.id,
        CandidateVacancyPatch(stage_id=fx["stages"]["screening"].id, manager_score=3.0),
        user_id=user.id,
    )
    events, _ = await audit_service.list_events(
        db, tenant.id, action="candidate.update_stage", entity_id=cv.id
    )
    (diff,) = [e["payload_diff"] for e in events]
    assert diff["manager_score"] == {"before": None, "after": 3.0}
    assert diff["stage"]["after"]["name"] == "Screening"


async def test_a_typed_score_gives_way_once_a_round_exists(
    auth_client, db, tenant, user
):
    """Scenarios (1) and (2) of the review: a number typed in the dialog,
    then a round. The dialog is refused from the round's first moment, the
    round is what the Manager score is computed from from then on, and
    the typed number stays in the audit trail."""
    _, cv = await _vacancy_with_scale(db, tenant, user)
    typed = await _patch(auth_client, cv, manager_score=3.0)
    assert typed.status_code == 200, typed.text
    assert typed.json()["has_manager_round"] is False

    # (2) A round with nothing scored yet. Creating it recomputes nothing:
    # the typed number stays until the first action on a round or the
    # first saved cell recomputes the score, from the rounds.
    created = await rounds.create_round(
        db, tenant.id, user.id, cv.id, RoundCreate(type="pre_interview")
    )
    await db.refresh(cv)
    assert cv.manager_score == 3.0
    refused = await _patch(auth_client, cv, manager_score=3.0)
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "manager_score_set_by_rounds"
    # What such an action runs: the score follows the empty round to empty.
    await rounds.recompute_manager_score(db, tenant.id, cv.id)
    await db.refresh(cv)
    assert cv.manager_score is None
    events, _ = await audit_service.list_events(
        db, tenant.id, action="candidate.update_stage", entity_id=cv.id
    )
    # The refused PATCH may add the audit hook's {"outcome": "raised"} row
    # (written on its own session, so whether this test sees it depends on
    # the database it runs against); only the score's own rows are counted.
    assert [
        e["payload_diff"]["manager_score"]["after"]
        for e in events
        if "manager_score" in (e["payload_diff"] or {})
    ] == [3.0]

    # (1) An evaluator scores a cell: the score is the round's.
    await _score_round(db, tenant, user, cv, "interview", 4)
    await db.refresh(cv)
    assert cv.manager_score == 4.0
    row = (await _rows(auth_client, cv.vacancy_id))[
        next(iter(await _rows(auth_client, cv.vacancy_id)))
    ]
    assert row["has_manager_round"] is True
    assert row["manager_score_round"]["type"] == "interview"

    # Archiving every round hands the score back to the dialog.
    for round_id in (
        uuid.UUID(str(created["id"])),
        uuid.UUID(row["manager_score_round"]["id"]),
    ):
        await rounds.apply_round_action(db, tenant.id, user.id, round_id, "archive")
    assert (await _patch(auth_client, cv, manager_score=2.0)).status_code == 200


async def test_a_scored_round_is_not_overwritten_from_the_dialog(
    auth_client, db, tenant, user
):
    """Scenario (3): the round says 4; a 2 typed over it would leave the
    column showing the round's percent and the status counting the 2."""
    _, cv = await _vacancy_with_scale(db, tenant, user)
    await _score_round(db, tenant, user, cv, "final", 4)
    for body in ({"manager_score": 2.0}, {"manager_score": None}):
        refused = await _patch(auth_client, cv, **body)
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "manager_score_set_by_rounds"
    await db.refresh(cv)
    assert cv.manager_score == 4.0


async def test_the_dialog_and_a_new_round_take_the_candidacy_lock_first(
    db, tenant, user
):
    """The check for a round and the typed score are one step against
    ``create_round``: both take the candidacy's row lock before they look
    at the rounds, so a round cannot land between the check and the write.
    The lock is FOR NO KEY UPDATE: the foreign-key checks of the
    candidacy's child inserts (KEY SHARE) do not wait on it."""
    fx = await _funnel(db, tenant, user)
    cv = fx["scored_cv"]
    seen: list[str] = []
    engine = db.get_bind()

    def capture(_conn, _cursor, statement, *_rest):
        seen.append(statement)

    def lock_before_rounds() -> bool:
        locks = [
            n
            for n, s in enumerate(seen)
            if "FROM candidate_vacancies" in s and "FOR NO KEY UPDATE" in s
        ]
        reads = [
            n for n, s in enumerate(seen) if "FROM recruitment_assessment_rounds" in s
        ]
        return bool(locks) and bool(reads) and locks[0] < reads[0]

    event.listen(engine, "before_cursor_execute", capture)
    try:
        await service.patch_candidate_vacancy(
            db, tenant.id, cv.id, CandidateVacancyPatch(manager_score=3.0)
        )
        assert lock_before_rounds(), seen
        seen.clear()
        await rounds.create_round(
            db, tenant.id, user.id, cv.id, RoundCreate(type="pre_interview")
        )
        assert lock_before_rounds(), seen
    finally:
        event.remove(engine, "before_cursor_execute", capture)


async def test_one_list_read_reads_the_vacancy_scale_once(
    auth_client, db, tenant, user
):
    """The queue status and the typed score's percent are put on the scale
    the matrix was read on; the list does not read that scale again."""
    fx = await _funnel(db, tenant, user)
    await service.patch_candidate_vacancy(
        db, tenant.id, fx["scored_cv"].id, CandidateVacancyPatch(manager_score=3.0)
    )
    from app.modules.recruitment import assessment_service, candidate_service

    real = assessment_service._matrix_scale
    reads: list[uuid.UUID] = []

    async def counted(db_, tenant_id, vacancy, *rest, **kwargs):
        reads.append(vacancy.id)
        return await real(db_, tenant_id, vacancy, *rest, **kwargs)

    with (
        patch.object(assessment_service, "_matrix_scale", counted),
        patch.object(candidate_service, "_matrix_scale", counted),
    ):
        rows = await _rows(auth_client, fx["vacancy"].id)
    assert reads == [fx["vacancy"].id]
    # Weights 0 / 33 / 67 / 100: the levels came with the matrix read.
    assert rows["scored"]["manager_score_percent"] == 67.0
    assert rows["scored"]["decision_status"] == "aligned"


async def test_a_refused_score_moves_no_stage_either(auth_client, db, tenant, user):
    """Nothing of a request applies when part of it cannot."""
    await service.seed_default_recruitment_stages(db, tenant.id)
    _, cv = await _vacancy_with_scale(db, tenant, user)
    await _score_round(db, tenant, user, cv, "final", 4)
    stages = {
        s.code: s
        for s in await service._get_applicable_stages(db, tenant.id, cv.vacancy_id)
    }
    before = (await db.get(CandidateVacancy, cv.id)).stage_id
    refused = await _patch(
        auth_client, cv, stage_id=str(stages["screening"].id), manager_score=2.0
    )
    assert refused.status_code == 409
    await db.refresh(cv)
    assert cv.stage_id == before
    # The stage alone still moves: only the score is the round's.
    moved = await _patch(auth_client, cv, stage_id=str(stages["screening"].id))
    assert moved.status_code == 200, moved.text


@pytest.mark.parametrize(
    ("scale", "typed", "accepted"),
    [
        (STANDARD_1_4, 1, True),
        (STANDARD_1_4, 4, True),
        (STANDARD_1_4, 10, False),
        (STANDARD_1_4, 4.1, False),
        (STANDARD_1_4, 0.5, False),
        # A fixed upper bound of 10 used to refuse this one.
        (_scale(1, 10, 20), 15, True),
        (_scale(1, 10, 20), 21, False),
    ],
)
async def test_the_score_has_to_be_on_the_vacancy_scale(
    auth_client, db, tenant, user, scale, typed, accepted
):
    fx = await _funnel(db, tenant, user, scale)
    resp = await _patch(auth_client, fx["scored_cv"], manager_score=typed)
    if accepted:
        assert resp.status_code == 200, resp.text
        assert resp.json()["manager_score"] == typed
        return
    assert resp.status_code == 422, resp.text
    low, high = scale["levels"][0]["value"], scale["levels"][-1]["value"]
    assert resp.json() == {
        "code": "manager_score_out_of_scale",
        "detail": (
            f"The manager score has to be between {low} and {high}, "
            "the assessment scale of this vacancy."
        ),
    }
    await db.refresh(fx["scored_cv"])
    assert fx["scored_cv"].manager_score is None


# ---------------------------------------------------------------------------
# An erased resume is not a resume
# ---------------------------------------------------------------------------


async def test_an_erased_candidate_does_not_wait_for_a_decision(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    await _resume_file(db, tenant, fx["filed"], "Go, PostgreSQL")
    assert (await _rows(auth_client, fx["vacancy"].id))["filed"]["has_resume"] is True

    await gdpr_service.gdpr_erase(db, tenant.id, user.id, fx["filed"].id)

    rows = await _rows(auth_client, fx["vacancy"].id)
    erased = rows["redacted"]
    # The rows the erasure leaves behind - a completed file, a mirror that
    # is not NULL - no longer read as a resume on file.
    assert erased["has_resume"] is False
    assert (erased["decision_status"], erased["evidence_missing"]) == (
        "needs_evidence",
        "resume",
    )
    assert erased["ai_readiness"] == "none"
    # And the prompt loaders hand the model no erasure stamp for a resume.
    from app.modules.recruitment.resume_presence import load_parsed_resume

    assert await load_parsed_resume(db, tenant.id, fx["filed"].id) is None
    assert await load_parsed_resume(db, tenant.id, fx["scored"].id) == {"summary": "Go"}


# ---------------------------------------------------------------------------
# One person's row
# ---------------------------------------------------------------------------


async def test_one_person_can_be_asked_for(auth_client, db, tenant, user):
    fx = await _funnel(db, tenant, user)
    rows = await _rows(auth_client, fx["vacancy"].id, candidate_id=str(fx["filed"].id))
    assert list(rows) == ["filed"]
    assert rows["filed"]["decision_status"] == "needs_decision"
    # Someone who is not on this vacancy is an empty list, not an error.
    assert (
        await _rows(auth_client, fx["vacancy"].id, candidate_id=str(uuid.uuid4())) == {}
    )


async def test_an_admin_asking_for_another_workspaces_candidate_gets_nothing(
    auth_client, db, tenant, user
):
    from app.modules.company.models import Tenant

    fx = await _funnel(db, tenant, user)
    other = Tenant(name="Other Corp", slug=f"other-{uuid.uuid4().hex[:8]}")
    db.add(other)
    await db.flush()
    foreign = Candidate(tenant_id=other.id, full_name="Foreign Person")
    db.add(foreign)
    await db.commit()
    assert (
        await _rows(auth_client, fx["vacancy"].id, candidate_id=str(foreign.id)) == {}
    )


async def test_a_scoped_caller_cannot_ask_for_someone_out_of_their_scope(
    client,
    hiring,  # noqa: F811
):
    h = _headers(hiring["mgr_user"])
    table = (
        f"/api/recruitment/vacancies/{hiring['mine_vacancy'].id}/candidates/enriched"
    )
    own = await client.get(
        table, params={"candidate_id": str(hiring["mine_candidate"].id)}, headers=h
    )
    assert [r["candidate_id"] for r in own.json()] == [str(hiring["mine_candidate"].id)]
    theirs = await client.get(
        table, params={"candidate_id": str(hiring["theirs_candidate"].id)}, headers=h
    )
    assert _refused(theirs, SCOPE)
    # An id that names nobody is refused the same way: whether a candidate
    # exists is not a scoped caller's to learn.
    nobody = await client.get(
        table, params={"candidate_id": str(uuid.uuid4())}, headers=h
    )
    assert _refused(nobody, SCOPE)


# ---------------------------------------------------------------------------
# The vacancy list
# ---------------------------------------------------------------------------


async def test_open_vacancies_lead_the_list_and_drafts_follow_across_pages(
    auth_client, db, tenant, user
):
    now = datetime.now(UTC)
    # Created oldest-first in the order that would be wrong: the open one is the oldest.
    for age, status in enumerate(("closed", "draft", "paused", "open")):
        vacancy = Vacancy(
            tenant_id=tenant.id, title=status, owner_id=user.id, status=status
        )
        db.add(vacancy)
        await db.flush()
        vacancy.created_at = now - timedelta(days=10 * age)
    await db.commit()

    listed = await auth_client.get("/api/recruitment/vacancies")
    assert [v["title"] for v in listed.json()["items"]] == [
        "open",
        "draft",
        "closed",
        "paused",
    ]
    # One row a page: the order is the query's, not a sort of the loaded page.
    pages = [
        (
            await auth_client.get(
                "/api/recruitment/vacancies", params={"page": n, "page_size": 1}
            )
        ).json()["items"][0]["title"]
        for n in (1, 2)
    ]
    assert pages == ["open", "draft"]


async def test_vacancies_created_in_one_instant_keep_their_places(
    auth_client, db, tenant, user
):
    moment = datetime.now(UTC)
    twins = [
        Vacancy(tenant_id=tenant.id, title=f"Twin {n}", owner_id=user.id, status="open")
        for n in range(4)
    ]
    db.add_all(twins)
    await db.flush()
    for vacancy in twins:
        vacancy.created_at = moment
    await db.commit()

    async def page(n: int) -> str:
        resp = await auth_client.get(
            "/api/recruitment/vacancies",
            params={"page": n, "page_size": 1, "archived": "include"},
        )
        return resp.json()["items"][0]["id"]

    # Every vacancy once, in one order, however many times the pages are read.
    walked = [await page(n) for n in (1, 2, 3, 4)]
    assert walked == sorted((str(v.id) for v in twins), reverse=True)
    assert [await page(n) for n in (4, 3, 2, 1)] == walked[::-1]


async def test_a_draft_says_what_keeps_it_from_being_published(
    auth_client, db, tenant, user
):
    draft = Vacancy(
        tenant_id=tenant.id, title="Draft role", owner_id=user.id, status="draft"
    )
    live = Vacancy(
        tenant_id=tenant.id, title="Open role", owner_id=user.id, status="open"
    )
    shelved = Vacancy(
        tenant_id=tenant.id,
        title="Archived draft",
        owner_id=user.id,
        status="draft",
        archived_at=datetime.now(UTC),
    )
    db.add_all([draft, live, shelved])
    await db.commit()

    async def blockers() -> dict[str, str | None]:
        listed = await auth_client.get(
            "/api/recruitment/vacancies", params={"archived": "include"}
        )
        return {v["title"]: v["publish_blocker"] for v in listed.json()["items"]}

    # Publish refuses a draft with an empty Competences & indicators block,
    # and only that; an open vacancy has nothing to publish, and an archived
    # draft is refused as archived whatever it holds.
    assert await blockers() == {
        "Draft role": "no_competences",
        "Open role": None,
        "Archived draft": None,
    }
    detail = await auth_client.get(f"/api/recruitment/vacancies/{draft.id}")
    assert detail.json()["publish_blocker"] == "no_competences"
    # The body a save answers with carries it too - the page merges it.
    saved = await auth_client.patch(
        f"/api/recruitment/vacancies/{draft.id}",
        json={"location": "Berlin"},
        headers={"If-Match": detail.headers["ETag"]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["publish_blocker"] == "no_competences"

    await service.save_profile(
        db,
        tenant.id,
        draft.id,
        VacancyProfileUpdate(
            profile_data={"competences": [{"id": "go", "name": "Go"}]}
        ),
    )
    assert (await blockers())["Draft role"] is None
    published = await auth_client.post(
        f"/api/recruitment/vacancies/{draft.id}/status", json={"status": "open"}
    )
    assert published.status_code == 200, published.text
    assert published.json()["publish_blocker"] is None


async def test_the_blockers_of_a_page_cost_one_statement(db, tenant, user):
    drafts = [
        Vacancy(tenant_id=tenant.id, title=f"Draft {n}", owner_id=user.id)
        for n in range(6)
    ]
    db.add_all(drafts)
    await db.commit()
    await service.save_profile(
        db,
        tenant.id,
        drafts[0].id,
        VacancyProfileUpdate(
            profile_data={"competences": [{"id": "go", "name": "Go"}]}
        ),
    )

    statements: list[str] = []
    engine = db.get_bind()

    def capture(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        blockers = await vacancy_service._publish_blockers(db, tenant.id, drafts)
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert len(statements) == 1, statements
    assert [blockers[v.id] for v in drafts] == [None] + ["no_competences"] * 5
