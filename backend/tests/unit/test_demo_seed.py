"""HRP-250 (D2) — reusable demo seed.

Covers ``clone_seed_into_demo_tenant`` end-to-end on a freshly created
demo tenant: counts of vacancies / candidates / interviews, idempotency,
the ``with_completed_interviews=False`` toggle, and that the produced
``Interview`` row carries ``analysis_status='completed'`` with the deep
analysis payload populated (the demo's first-screen promise).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.config import settings
from app.models import Person
from app.modules.assessment.models import (
    PDP,
    Assessment,
    AssessmentAnswer,
    AssessmentParticipant,
    AssessmentResult,
    AssessmentStatus,
    AssessmentType,
    PDPItem,
    PDPItemMaterial,
)
from app.modules.company.models import Division, Tenant
from app.modules.competence.models import Competence, Indicator, Material, SkillLevel
from app.modules.demo.seed import (
    _held_interview_stage,
    _seed_company_structure,
    _seed_employees,
    _seed_question_sets,
    _seed_recruitment_extras,
    _seed_salary,
    _seed_stage_history,
    clone_seed_into_demo_tenant,
)
from app.modules.demo.seed_data import (
    ELENA_INTERVIEW_ANALYSIS,
    INVESTOR_MARKER,
    TOMAS_INTERVIEW_ANALYSIS,
    VACANCIES,
    candidates,
)
from app.modules.demo.seed_data_company import GRADE_SPECIALIZATIONS
from app.modules.demo.seed_data_competences import (
    COMPETENCES,
    GRADE_COMPETENCE_LINKS,
    INDICATORS,
    MATERIALS,
)
from app.modules.demo.seed_data_recruitment_extras import (
    EXTRA_CANDIDATES,
    EXTRA_VACANCIES,
)
from app.modules.demo.seed_i18n import translate
from app.modules.dictionary.models import DictionaryItem
from app.modules.employee.issues import (
    collect_issue_facts,
    issue_cohorts,
    latest_scored,
)
from app.modules.employee.models import Compensation, Employee, WorkExperience
from app.modules.exam.models import Exam, MassExam
from app.modules.grade_system.models import GradeSpecialization
from app.modules.notification.models import Notification
from app.modules.recruitment.models import (
    Candidate,
    CandidateVacancy,
    Interview,
    Vacancy,
)
from app.modules.talent_market.matching import (
    _auto_populate_candidates,
    _comp_gap_rows,
    _compute_match_score,
    _fetch_match_inputs,
    _last_passed_percents,
)
from app.modules.talent_market.models import (
    TalentCandidate,
    TalentCard,
    TalentCardSpecialization,
)
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import sharing_demos


async def _flag_demo(db, tenant) -> None:
    """Flip ``tenant.is_demo`` on so the seeder's guard passes.

    The conftest tenant fixture defaults to is_demo=False (standard
    paying tenant). For the seed tests we want the demo branch.
    """
    tenant.is_demo = True
    await db.commit()
    await db.refresh(tenant)


@pytest.fixture(autouse=True)
def _seed_origin_levels(skill_levels):
    """Every demo-seed test needs the Basic/Intermediate/Advanced origin
    SkillLevels — without them the seeder raises a hard error (see
    ``_seed_competences``). Requesting the ``skill_levels`` fixture
    here implicitly satisfies the precondition for every test in this
    module without each test having to spell it out."""
    return skill_levels


@pytest.mark.asyncio
async def test_clone_seed_populates_expected_counts(db: AsyncSession, demo_world):
    tenant = demo_world.tenant
    result = demo_world.seeded

    assert result["skipped"] is False
    # HRP-281 / S7: extras layer adds vacancies + candidates + interviews
    # on top of the legacy base — the result dict now reports the merged
    # totals, so the lower bound is still the legacy counts.
    assert result["vacancies"] >= len(VACANCIES)
    assert result["candidates"] >= len(candidates())
    assert result["interviews"] >= 2

    vac_count = (
        (await db.execute(select(Vacancy).where(Vacancy.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(vac_count) == result["vacancies"]

    cand_count = (
        (
            await db.execute(
                select(Candidate).where(
                    Candidate.tenant_id == tenant.id,
                    Candidate.source == INVESTOR_MARKER,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cand_count) == result["candidates"]
    # HRP-276 / H2: demo seed must NOT mint Person rows beyond the one it
    # needs — those are tenant-less and would accumulate after each demo
    # purge. HRP-679: the single exception is the internal candidate, who
    # shares a Person with his employee User so ``is_employee`` can join.
    assert sum(c.person_id is not None for c in cand_count) == 1


@pytest.mark.asyncio
async def test_seeded_candidate_cards_serialise(db: AsyncSession, demo_world):
    """HRP-625: every seeded candidate answers 200, almost none has a Person.

    ``CandidateRead`` required ``person_id`` / ``person``, which the demo
    seed deliberately leaves NULL (HRP-276 keeps tenant-less Person rows out
    of the sandbox) — so opening any demo candidate answered 500. HRP-679
    added exactly one candidate that does carry a Person; both shapes have
    to serialise.
    """
    from app.modules.recruitment import candidate_service
    from app.modules.recruitment.schemas import CandidateRead

    tenant = demo_world.tenant

    seeded = (
        (await db.execute(select(Candidate).where(Candidate.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert seeded, "demo seed produced no candidates"
    with_person = 0
    for candidate in seeded:
        payload = CandidateRead.model_validate(
            await candidate_service.get_candidate(db, tenant.id, candidate.id)
        )
        assert payload.full_name
        if payload.person_id is None:
            assert payload.person is None
        else:
            with_person += 1
    assert with_person == 1


@pytest.mark.asyncio
async def test_clone_seed_marks_interviews_completed_with_analysis(
    db: AsyncSession, demo_world
):
    tenant = demo_world.tenant

    interviews = (
        (await db.execute(select(Interview).where(Interview.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(interviews) >= 2

    # The two legacy AI-analyzed interviews still carry the deep
    # ``analysis_data`` payload. The HRP-281 / S7 extras layer adds
    # interviews in the non-completed states (scheduled / in_progress /
    # completed-without-analysis / archived) which intentionally do NOT
    # set ``analysis_data`` — assert only on the AI-analyzed subset.
    analyzed = [
        iv
        for iv in interviews
        if iv.analysis_status == "completed" and iv.analysis_data is not None
    ]
    assert len(analyzed) >= 2
    for iv in analyzed:
        assert iv.transcription_status == "completed"
        assert "competence_assessments" in iv.analysis_data
        assert iv.analysis_data["competence_assessments"]

    elena = next(iv for iv in analyzed if "Elena" in (iv.title or ""))

    # HRP-980: the fixture lands as written, except that the seed anchors
    # each citation on the segment holding its quote (pinned below).
    def _unanchored(analysis: dict) -> dict:
        return {
            **analysis,
            "competence_assessments": [
                {**ca, "citations": [c["quote"] for c in ca["citations"]]}
                for ca in analysis["competence_assessments"]
            ],
        }

    assert _unanchored(elena.analysis_data) == _unanchored(ELENA_INTERVIEW_ANALYSIS)
    # Transcript packaged with the module gets attached verbatim — the
    # demo opens this exact interview on the first screen and we want
    # the panel populated.
    assert elena.transcript
    assert len(elena.transcript) > 100


@pytest.mark.asyncio
async def test_every_seeded_citation_points_at_a_segment_that_holds_it(
    db: AsyncSession, demo_world
):
    """HRP-980: a click on a demo citation opens the place it quotes.

    Every citation the seed wrote — on the interview, on the run and on
    the AI rows the matrix reads — names a real segment of its own
    interview, carries that segment's timecodes, and quotes text the
    segment holds.
    """
    from app.modules.recruitment.models import (
        AIAnalysisRun,
        AIAssessment,
        InterviewSegment,
    )

    tenant = demo_world.tenant

    segments = {
        str(seg.id): seg
        for seg in (
            await db.execute(
                select(InterviewSegment).where(InterviewSegment.tenant_id == tenant.id)
            )
        ).scalars()
    }

    def _check(interview_id, citations) -> int:
        for citation in citations:
            segment = segments[citation["segment_id"]]
            assert segment.interview_id == interview_id
            assert (citation["start_sec"], citation["end_sec"]) == (
                segment.start_sec,
                segment.end_sec,
            )
            quote = " ".join(citation["quote"].split()).casefold()
            assert quote in " ".join(segment.text.split()).casefold()
        return len(citations)

    checked = 0
    interviews = (
        await db.execute(select(Interview).where(Interview.tenant_id == tenant.id))
    ).scalars()
    for iv in interviews:
        for ca in (iv.analysis_data or {}).get("competence_assessments") or []:
            checked += _check(iv.id, ca.get("citations") or [])
    for row in (
        await db.execute(
            select(AIAssessment).where(AIAssessment.tenant_id == tenant.id)
        )
    ).scalars():
        checked += _check(row.interview_id, row.citations or [])
    runs = (
        await db.execute(
            select(AIAnalysisRun).where(
                AIAnalysisRun.tenant_id == tenant.id,
                AIAnalysisRun.mode == "full",
            )
        )
    ).scalars()
    for run in runs:
        for ca in run.analysis_data["competence_assessments"]:
            checked += _check(run.interview_id, ca["citations"])
    assert checked > 50


@pytest.mark.asyncio
async def test_the_headline_interview_has_a_recording_to_seek(
    db: AsyncSession, tenant, user, monkeypatch
):
    """HRP-980: at least one demo interview plays back, so a citation click
    seeks a recording rather than doing nothing. The asset goes to the
    tenant's own prefix, which the demo purge sweeps. It is a voiced mp3
    as long as the interview says, and every transcript line starts
    inside it. The recordings ship with the enterprise edition only."""
    pytest.importorskip("ee.i18n_catalogs")
    from app.modules.demo.seed import elena_recording
    from app.modules.recruitment import interview_service
    from app.modules.recruitment.media_duration import get_audio_duration_seconds
    from app.modules.recruitment.models import InterviewSegment
    from app.modules.storage.models import File

    stored: dict[str, tuple[bytes, str]] = {}

    def _upload(data: bytes, path: str, content_type: str) -> str:
        stored[path] = (data, content_type)
        return f"s3://bucket/{path}"

    monkeypatch.setattr("app.core.s3.upload_file", _upload)
    monkeypatch.setattr(
        "app.core.s3.get_presigned_url", lambda path, **_: f"https://s3/{path}"
    )
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    with_audio = (
        (
            await db.execute(
                select(Interview).where(
                    Interview.tenant_id == tenant.id,
                    Interview.audio_file_id.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(with_audio) == 1
    elena = with_audio[0]
    assert "Elena" in elena.title
    file_row = await db.get(File, elena.audio_file_id)
    assert file_row.path.startswith(f"tenants/{tenant.id}/")
    recording = elena_recording().read_bytes()
    assert stored[file_row.path] == (recording, "audio/mpeg")
    assert file_row.path.endswith(".mp3") and file_row.mime_type == "audio/mpeg"
    # Speech bitrate: a few MB, not a studio master.
    assert file_row.size == len(recording) < 5_000_000
    assert file_row.original_name == f"{elena.title}.mp3"

    seconds = get_audio_duration_seconds(recording)
    assert elena.duration_seconds == round(seconds) > 5 * 60
    assert elena.duration_minutes == round(seconds / 60)
    starts = (
        (
            await db.execute(
                select(InterviewSegment.start_sec).where(
                    InterviewSegment.interview_id == elena.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert starts and max(starts) < seconds

    media = await interview_service.get_interview_media_url(db, tenant.id, elena.id)
    assert media["kind"] == "audio" and media["url"].endswith(file_row.path)


@pytest.mark.asyncio
async def test_a_community_build_seeds_the_interview_as_text(
    db: AsyncSession, tenant, user, monkeypatch
):
    """HRP-980: the voiced recordings live in ``ee/demo_seed/`` only - the
    demo sandbox is enterprise, and the public repo carries no mp3. Without
    ``ee`` the seed still runs: Elena's interview is a text transcript with
    no recording and no made-up duration."""
    import sys

    from app.modules.demo.seed import elena_recording
    from app.modules.demo.seed_i18n import _CATALOG_DIR

    assert not list(_CATALOG_DIR.glob("*.mp3"))
    monkeypatch.setitem(sys.modules, "ee.i18n_catalogs", None)
    uploads: list[str] = []
    monkeypatch.setattr(
        "app.core.s3.upload_file", lambda data, path, ct: uploads.append(path) or path
    )
    assert elena_recording() is None
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    elena = (
        await db.execute(
            select(Interview).where(
                Interview.tenant_id == tenant.id,
                Interview.title.like("%Elena Volkova"),
                Interview.transcript.is_not(None),
            )
        )
    ).scalar_one()
    assert elena.audio_file_id is None and elena.type == "text_transcript"
    assert elena.duration_seconds is None and elena.duration_minutes is None
    assert not [path for path in uploads if path.endswith(".mp3")]


@pytest.mark.asyncio
async def test_without_object_storage_the_seed_stays_text_only(
    db: AsyncSession, tenant, user, monkeypatch
):
    monkeypatch.setattr("app.core.s3.upload_file", lambda *a, **k: None)
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()
    assert not (
        await db.execute(
            select(Interview.id).where(
                Interview.tenant_id == tenant.id,
                Interview.audio_file_id.is_not(None),
            )
        )
    ).all()


@pytest.mark.asyncio
async def test_every_seeded_candidate_has_signed_the_consent(
    db: AsyncSession, demo_world
):
    """HRP-979: AI processing needs a signed, unrevoked consent request.

    The demo seed hands every candidate one on the tenant's active
    template, and their interviews carry the signature, so re-running an
    analysis on stage never stops at the consent check.
    """
    from datetime import datetime, timedelta

    from app.modules.recruitment.models import ConsentRequest, ConsentTemplate

    tenant = demo_world.tenant

    [template] = (
        (
            await db.execute(
                select(ConsentTemplate).where(ConsentTemplate.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    assert template.is_active and template.name and template.body

    candidates = (
        (await db.execute(select(Candidate).where(Candidate.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    requests = (
        (
            await db.execute(
                select(ConsentRequest).where(ConsentRequest.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    signed = {
        r.candidate_id: r
        for r in requests
        if r.status == "signed" and r.signed_at is not None and r.signed_at < now
    }
    assert candidates and {c.id for c in candidates} == set(signed)
    for candidate in candidates:
        request = signed[candidate.id]
        assert request.email == candidate.email
        assert request.template_id == template.id
        assert request.expires_at > now + timedelta(days=300)
    assert len({r.token for r in requests}) == len(requests)

    interviews = (
        (await db.execute(select(Interview).where(Interview.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert interviews
    for interview in interviews:
        assert interview.consent_template_id == template.id
        assert interview.consent_signed_at is not None
        assert interview.consent_signed_at < (interview.interview_date or now)


@pytest.mark.asyncio
async def test_annas_open_plan_is_built_from_her_q4_review(
    db: AsyncSession, demo_world
):
    """HRP-737 REDO (QA 29.09): the plan answers the review it is based on.

    One item per growth zone of that review — named by the competence, as
    the assessment page's plan button names it (HRP-731) — and each item
    carries the competence's materials up to the level the review
    measured. The seeded reviews pin no level, so they ran up to Advanced:
    the Advanced material must be there, not just the ladder's
    Intermediate ones.
    """
    from app.modules.auth.models import User as AuthUser
    from app.modules.employee.issues import is_gap, passing_bar

    tenant = demo_world.tenant

    anna = (
        await db.execute(
            select(Employee)
            .join(AuthUser, Employee.user_id == AuthUser.id)
            .where(
                Employee.tenant_id == tenant.id,
                AuthUser.email == "anna.rising@demo.example.com",
            )
        )
    ).scalar_one()
    plan = (
        await db.execute(
            select(PDP).where(PDP.employee_id == anna.id, PDP.status == "in_progress")
        )
    ).scalar_one()
    review = await db.get(Assessment, plan.assessment_id)
    assert review.title == "Q4 360° review — Anna Rising"

    results = (
        (
            await db.execute(
                select(AssessmentResult).where(
                    AssessmentResult.assessment_id == review.id,
                    AssessmentResult.competence_id.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    bar = passing_bar(review.passing_score)
    growth = {
        r.competence_id
        for r in results
        if r.percent is not None and is_gap(r.percent, bar)
    }
    competences = {
        c.id: c
        for c in (
            await db.execute(
                select(Competence).where(Competence.tenant_id == tenant.id)
            )
        ).scalars()
    }
    assert {competences[c].title for c in growth} == {
        "Distributed Systems",
        "Mentoring",
    }

    items = (
        (await db.execute(select(PDPItem).where(PDPItem.pdp_id == plan.id)))
        .scalars()
        .all()
    )
    assert {i.competence_id for i in items} == growth
    advanced = {
        level.id
        for level in (
            await db.execute(
                # The ladder rides on the origin levels (tenant NULL).
                select(SkillLevel).where(SkillLevel.title == "Advanced")
            )
        ).scalars()
    }
    for item in items:
        assert item.title == competences[item.competence_id].title
        assert item.description, "the concrete task stays on the item"
        levels = set(
            (
                await db.execute(
                    select(Material.skill_level_id)
                    .join(PDPItemMaterial, PDPItemMaterial.material_id == Material.id)
                    .where(PDPItemMaterial.item_id == item.id)
                )
            ).scalars()
        )
        assert levels & advanced, item.title
    assert plan.total_progress == 50


@pytest.mark.asyncio
async def test_clone_seed_writes_ready_ai_assessments_with_citations(
    db: AsyncSession, demo_world
):
    """HRP-250 acceptance: the demo opens on a finished AI evaluation.

    QA saw an empty AI matrix on a freshly started demo: the seed marked
    the interviews ``completed`` and stored ``analysis_data``, but wrote
    no AIAssessment rows — and the compact matrix reads those rows, not
    the JSON blob. Nothing was visible until someone pressed Analyze.
    """
    from app.modules.recruitment.common import normalize_competence_id
    from app.modules.recruitment.models import AIAssessment

    tenant = demo_world.tenant

    rows = (
        (
            await db.execute(
                select(AIAssessment).where(AIAssessment.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "seeded interviews must carry ready AI assessments"
    # HRP-598: every *assessed* competence cites its evidence; a
    # ``not_covered`` one has nothing to quote, exactly as the real
    # LLM path writes it.
    assert all(r.citations for r in rows if r.status == "assessed"), (
        "citations are the demo's headline"
    )

    # Keyed on the vacancy-profile slug namespace, the ids the matrix
    # looks up (HRP-275) — a label-derived uuid renders as '--'.
    expected = {
        str(normalize_competence_id(ca["competence_id"]))
        for ca in ELENA_INTERVIEW_ANALYSIS["competence_assessments"]
    }
    assert expected <= {str(r.competence_id) for r in rows}


@pytest.mark.asyncio
async def test_clone_seed_is_idempotent(db: AsyncSession, tenant, user):
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    second = await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()
    assert second["skipped"] is True
    assert second["vacancies"] == 0
    assert second["candidates"] == 0
    assert second["interviews"] == 0

    # And the row counts did not double. The merged total now includes
    # the HRP-281 / S7 extras, but the assertion is still: same number
    # of marked candidates after a re-run as after the first run.
    cand_count = (
        (
            await db.execute(
                select(Candidate).where(
                    Candidate.tenant_id == tenant.id,
                    Candidate.source == INVESTOR_MARKER,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(cand_count) >= len(candidates())


@pytest.mark.asyncio
async def test_clone_seed_without_interviews_skips_interview_rows(
    db: AsyncSession, tenant, user
):
    await _flag_demo(db, tenant)
    result = await clone_seed_into_demo_tenant(
        db, tenant.id, owner_user_id=user.id, with_completed_interviews=False
    )
    await db.commit()
    assert result["interviews"] == 0

    interviews = (
        (await db.execute(select(Interview).where(Interview.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert interviews == []


@pytest.mark.asyncio
async def test_clone_seed_without_interviews_leaves_headline_rows_unanalysed(
    db: AsyncSession, tenant, user
):
    """HRP-726: the toggle governs the ``ai_*`` mirror on the two headline
    rows too. With no Interview row behind them Elena and Tomás must read
    as resume-only with no verdict — the extras and the spec-driven
    funnels already do."""
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(
        db, tenant.id, owner_user_id=user.id, with_completed_interviews=False
    )
    await db.commit()

    rows = (
        (
            await db.execute(
                select(CandidateVacancy)
                .join(Candidate, Candidate.id == CandidateVacancy.candidate_id)
                .where(
                    CandidateVacancy.tenant_id == tenant.id,
                    Candidate.email.in_(
                        ["elena.volkova@example.com", "tomas.becker@example.com"]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    for cv in rows:
        assert cv.ai_readiness == "resume_only"
        # ``ai_verdict`` is NOT NULL; ``pending`` is the row default.
        assert cv.ai_verdict == "pending"
        assert cv.ai_score is None
        assert cv.ai_verdict_summary is None


@pytest.mark.asyncio
async def test_clone_seed_refuses_non_demo_tenant_by_default(
    db: AsyncSession, tenant, user
):
    """Tenant.is_demo guard fires unless the caller explicitly opts out."""
    # ``tenant`` fixture defaults to is_demo=False, mirroring a real
    # paying customer tenant.
    assert tenant.is_demo is False

    with pytest.raises(ValueError, match="is_demo"):
        await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)


@pytest.mark.asyncio
async def test_clone_seed_opt_out_allows_non_demo_tenant(
    db: AsyncSession, tenant, user
):
    """``require_demo_tenant=False`` is the escape hatch used by the
    self-hosted CLI on the long-lived Pulsar Technologies tenant."""
    assert tenant.is_demo is False
    result = await clone_seed_into_demo_tenant(
        db,
        tenant.id,
        owner_user_id=user.id,
        require_demo_tenant=False,
    )
    await db.commit()
    assert result["skipped"] is False
    assert result["vacancies"] >= len(VACANCIES)


# ---------------------------------------------------------------------------
# HRP-281 / S9 — coverage assertions for the seed expansion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seed_creates_minimum_employees(db: AsyncSession, demo_world):
    """S3 must materialise at least 30 employee cards so the Employees
    page is no longer empty."""
    tenant = demo_world.tenant
    result = demo_world.seeded

    assert result["employees"] >= 30
    rows = (
        (await db.execute(select(Employee).where(Employee.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(rows) >= 30
    # Statuses are mixed — not every row is active.
    statuses = {r.status for r in rows}
    assert "active" in statuses
    assert statuses - {"active"}  # at least one non-active row


@pytest.mark.asyncio
async def test_seed_division_tree_consistent(db: AsyncSession, demo_world):
    """Every Division.parent_id must reference another Division in the
    same tenant — no orphan pointers."""
    tenant = demo_world.tenant

    divisions = (
        (await db.execute(select(Division).where(Division.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert divisions
    ids = {d.id for d in divisions}
    for d in divisions:
        if d.parent_id is not None:
            assert (
                d.parent_id in ids
            ), f"Division {d.name} has orphan parent_id {d.parent_id}"


@pytest.mark.asyncio
async def test_seed_pdps_cover_all_statuses(db: AsyncSession, demo_world):
    """S4 must produce PDPs in every status the demo shows (sent /
    in_progress / review / returned / done / cancelled) and no drafts:
    the demo does not show them (HRP-1076)."""
    tenant = demo_world.tenant

    pdps = (
        (await db.execute(select(PDP).where(PDP.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    statuses = {p.status for p in pdps}
    for expected in {"sent", "in_progress", "review", "returned", "done", "cancelled"}:
        assert expected in statuses, f"PDP status '{expected}' is missing"
    assert "draft" not in statuses


@pytest.mark.asyncio
async def test_every_seeded_plan_has_its_progress_dynamics(
    db: AsyncSession, demo_world
):
    """HRP-1076: the plan page draws "Progress dynamics" from the plan's
    versions (``analytics.pdp_progress_timeline``). Every seeded plan carries
    the versions its path writes — "sent" first, with nothing done yet — and
    the last one shows the items as they are now; a returned one dips after
    its review, and no version predates its plan (review round 1). Only the
    statuses the product itself snapshots (review round 2)."""
    from app.modules.analytics.service import pdp_progress_timeline
    from app.modules.assessment.pdp_service import PDP_VERSION_STATUSES
    from app.modules.demo.seed import PDP_VERSION_PATH

    tenant = demo_world.tenant

    pdps = (
        (await db.execute(select(PDP).where(PDP.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert pdps
    for pdp in pdps:
        path = PDP_VERSION_PATH[pdp.status]
        assert set(path) <= PDP_VERSION_STATUSES
        timeline = await pdp_progress_timeline(db, tenant.id, pdp.id)
        assert [p["status"] for p in timeline] == list(path), pdp.title
        assert timeline[0]["progress"] == 0, pdp.title
        items = (
            (await db.execute(select(PDPItem).where(PDPItem.pdp_id == pdp.id)))
            .scalars()
            .all()
        )
        passed = sum(1 for i in items if i.is_passed)
        if len(path) > 1:
            assert timeline[-1]["passed_items"] == passed, pdp.title
        dates = [p["created_at"] for p in timeline]
        assert dates == sorted(dates), pdp.title
        assert dates[0] >= pdp.created_at.isoformat(), pdp.title
        if pdp.status == "returned":
            assert timeline[1]["progress"] == 100, pdp.title
            assert 0 < timeline[-1]["progress"] < 100, pdp.title
    review = [p for p in pdps if p.status == "review"]
    # A plan on review with an open item: "Return" stays available
    # (409 pdp_all_items_accepted otherwise).
    assert any(p.total_progress < 100 for p in review)


@pytest.mark.asyncio
async def test_seed_exam_assignments_have_mix_of_statuses(db: AsyncSession, demo_world):
    """S5 must populate Exam rows across done / in_progress / assigned
    so the assignments kanban has all columns populated."""
    tenant = demo_world.tenant

    mass_exams = (
        (await db.execute(select(MassExam).where(MassExam.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(mass_exams) >= 4

    exams = (
        (await db.execute(select(Exam).where(Exam.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    statuses = {e.status for e in exams}
    for expected in {"done", "in_progress", "assigned"}:
        assert expected in statuses, f"Exam assignment status '{expected}' is missing"


@pytest.mark.asyncio
async def test_seed_talent_cards_cover_every_status(db: AsyncSession, demo_world):
    """S6 must produce TalentCards in every status (draft / published /
    completed / cancelled)."""
    tenant = demo_world.tenant

    cards = (
        (await db.execute(select(TalentCard).where(TalentCard.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    statuses = {c.status for c in cards}
    for expected in {"draft", "published", "completed", "cancelled"}:
        assert expected in statuses, f"TalentCard status '{expected}' is missing"


@pytest.mark.asyncio
async def test_seed_shows_one_internal_candidate_on_a_vacancy(
    db: AsyncSession, demo_world
):
    """HRP-679: the demo has an applicant the badge can actually mark.

    Both sides of the ``is_employee`` join used to be NULL in the seed, so
    the badge shipped in HRP-663 was invisible on a live demo. Drive the
    same enriched list the vacancy table renders and prove exactly one row
    comes back flagged — and that the flag rests on a Person genuinely
    shared with an employee's ``User``, not on a stray row.
    """
    from app.modules.auth.models import User
    from app.modules.recruitment.candidate_service import (
        list_vacancy_candidates_enriched,
    )

    tenant = demo_world.tenant

    internal = [
        c
        for c in (
            await db.execute(select(Candidate).where(Candidate.tenant_id == tenant.id))
        )
        .scalars()
        .all()
        if c.person_id is not None
    ]
    assert len(internal) == 1, "seed must mint exactly one shared Person"
    candidate = internal[0]

    # The Person is the employee's, not a lookalike: same row id on the
    # User that an Employee of this tenant hangs off.
    employee_user = (
        await db.execute(
            select(User)
            .join(Employee, Employee.user_id == User.id)
            .where(
                User.tenant_id == tenant.id,
                User.person_id == candidate.person_id,
            )
        )
    ).scalar_one()
    assert employee_user.email == candidate.email
    assert candidate.full_name == (
        f"{employee_user.first_name} {employee_user.last_name}"
    )

    vacancy_id = (
        await db.execute(
            select(CandidateVacancy.vacancy_id).where(
                CandidateVacancy.candidate_id == candidate.id
            )
        )
    ).scalar_one()
    items, _total = await list_vacancy_candidates_enriched(db, tenant.id, vacancy_id)
    flagged = [i for i in items if i["is_employee"]]
    assert len(flagged) == 1, "exactly one row on this vacancy is internal"
    assert flagged[0]["candidate_id"] == candidate.id
    # The point of the story: he is not alone on the vacancy — the badge
    # has external applicants to stand out against.
    assert len(items) > 1


@pytest.mark.asyncio
async def test_seed_reruns_without_minting_a_second_person(
    db: AsyncSession, tenant, user
):
    """HRP-679: a second pass over the internal applicant reuses the
    Person it already linked.

    ``_seed_recruitment_extras`` skips a candidate whose row is still
    there, so the Person branch only runs again once that row is gone --
    the demo candidate was deleted and the tenant re-seeded on top. Then
    the branch must find ``user.person_id`` already set and reuse it,
    instead of minting a second registry row nobody points at.
    Re-running ``clone_seed_into_demo_tenant`` cannot show this: it
    returns at the ``_already_seeded`` guard long before the branch.
    """
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()
    persons = select(Person.id).order_by(Person.id)
    before = (await db.execute(persons)).scalars().all()
    assert before, "the internal applicant must have minted one Person"

    internal = (
        await db.execute(
            select(Candidate).where(
                Candidate.tenant_id == tenant.id,
                Candidate.person_id.is_not(None),
            )
        )
    ).scalar_one()
    linked_person_id = internal.person_id
    internal_id = internal.id
    # Deleted, not archived: ``uq_candidate_person_tenant`` spans the
    # archived rows too, so a re-seed on top of an archived internal
    # applicant could never insert the second row in the first place.
    await db.delete(internal)
    await db.commit()

    # Rebuild the context the seeder passes around (both helpers are
    # idempotent on an already-seeded tenant) and run the extras again --
    # this time the candidate lookup misses and the Person branch runs.
    now = datetime.now(UTC)
    ctx = await _seed_company_structure(db, tenant.id)
    await _seed_employees(db, tenant.id, ctx, now=now)
    await _seed_recruitment_extras(
        db,
        tenant.id,
        ctx,
        owner_user_id=user.id,
        legacy_vacancies={},
        now=now,
        with_interviews=False,
    )
    await db.commit()

    assert (await db.execute(persons)).scalars().all() == before
    reseeded = (
        await db.execute(
            select(Candidate).where(
                Candidate.tenant_id == tenant.id,
                Candidate.person_id.is_not(None),
                Candidate.archived_at.is_(None),
            )
        )
    ).scalar_one()
    assert reseeded.id != internal_id
    assert reseeded.person_id == linked_person_id


@pytest.mark.asyncio
async def test_seed_talent_candidates_agree_with_the_matcher(
    db: AsyncSession,
    tenant,
    user,
    assessment_statuses,
    assessment_types,
    default_answer_scale,
):
    """HRP-664: the demo must not advertise numbers the product cannot
    reproduce.

    Before this guard the fixture carried invented scores (88 / 82 / 64)
    while the matcher scored the same people in the twenties, so the
    first press of "Recompute" pruned most of the roster. Every seeded
    candidate is re-scored here with the engine the UI calls, and the
    auto-pool is rebuilt from scratch, so an edit to the assessment
    fixtures that breaks the agreement fails here instead of in a demo.
    """
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    cards = (
        (await db.execute(select(TalentCard).where(TalentCard.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert cards

    for card in cards:
        seeded = {
            (row.employee_id, row.status, row.match_score)
            for row in (
                await db.execute(
                    select(TalentCandidate).where(TalentCandidate.card_id == card.id)
                )
            )
            .scalars()
            .all()
        }

        # 1. Every stored score is the one the matcher computes.
        comp_rows, spec_rows = await _fetch_match_inputs(db, card.id)
        for employee_id, _status, score in seeded:
            computed, _basis = await _compute_match_score(
                db,
                card,
                employee_id,
                comp_rows=comp_rows,
                spec_rows=spec_rows,
                _inputs_loaded=True,
            )
            assert score == computed, (
                f"{card.title}: seeded match_score {score} for employee "
                f"{employee_id} but the matcher computes {computed}"
            )

        # 2. Recomputing the auto-pool leaves the roster untouched — no
        #    pruned "matched" row, no promotion, no surprise addition.
        await _auto_populate_candidates(db, tenant.id, card.id)
        await db.commit()
        after = {
            (row.employee_id, row.status, row.match_score)
            for row in (
                await db.execute(
                    select(TalentCandidate).where(TalentCandidate.card_id == card.id)
                )
            )
            .scalars()
            .all()
        }
        assert after == seeded, f"{card.title}: recompute changed the candidate roster"


@pytest.mark.asyncio
async def test_seed_talent_card_leaves_a_gap_to_plan_for(db: AsyncSession, demo_world):
    """HRP-664: the bench card's promise is a development plan.

    Its description says the gaps found here become development plans,
    and the drawer only offers "Create development plan" when the
    candidate is short on a Required Competence -- the card used to ask
    for exactly the two competences its only candidate had aced, so the
    flagship gap-to-plan flow answered 409 ``tm_no_competence_gaps``.
    Every candidate on the card must clear the bar *and* still carry a
    gap: strong enough to keep, short enough to grow.
    """
    tenant = demo_world.tenant

    card = (
        await db.execute(
            select(TalentCard).where(
                TalentCard.tenant_id == tenant.id,
                TalentCard.card_type == "talent",
                TalentCard.status == "draft",
            )
        )
    ).scalar_one()
    comp_rows, _spec_rows = await _fetch_match_inputs(db, card.id)
    required_pairs = {(r.competence_id, r.skill_level_id) for r in comp_rows}
    rows = (
        (
            await db.execute(
                select(TalentCandidate).where(TalentCandidate.card_id == card.id)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "the bench card carries the candidate the story is about"
    for row in rows:
        last_by_comp = (
            await _last_passed_percents(db, [row.employee_id], required_pairs)
        ).get(row.employee_id, {})
        gaps = _comp_gap_rows(comp_rows, last_by_comp, card.match_percent)
        assert gaps, (
            f"{card.title}: candidate {row.employee_id} meets every "
            "requirement, so the card can produce no development plan"
        )
        assert row.match_score is not None and row.match_score >= card.match_percent


@pytest.mark.asyncio
async def test_seed_keeps_a_red_competence_without_a_plan(db: AsyncSession, demo_world):
    """HRP-661: the demo keeps one competence in the red band.

    The employee card paints a competence red below 50% and amber below
    the passing bar, and the whole dev-loop story starts from a red one
    nobody has a plan for (the seed's sales fixtures put a product
    knowledge score under 50). Nothing pinned that: raising a single
    fixture score would have quietly left the demo with four look-alike
    ambers and no red example at all.
    """
    tenant = demo_world.tenant

    facts = await collect_issue_facts(db, tenant.id, visible_employee_ids=None)
    without_plan = issue_cohorts(facts)["gaps_without_plan"]
    # 50 is the card's red band (below it the bar chart turns red);
    # `gaps_without_plan` is the same cohort the admin action queue lists.
    in_the_red = {
        emp_id
        for (emp_id, _), row in latest_scored(facts.scored).items()
        if row.percent < 50
    }
    assert in_the_red & without_plan, (
        "no seeded employee carries a competence below 50% without an open "
        "plan — the demo lost its red example"
    )


@pytest.mark.asyncio
async def test_seed_experience_axis_is_measured_not_assumed(
    db: AsyncSession, demo_world
):
    """HRP-682: the Experience axis reads a real tenure.

    The seed used to create no ``WorkExperience`` at all, so every card
    had to drop ``min_years`` (HRP-664) and the Match cell could only say
    "current position matches". Now every employee carries the spell they
    are in, cards carry years floors again, and the floor decides — some
    candidates clear it, some honestly do not.
    """
    from app.modules.talent_market.card_service import _compute_candidates_breakdown
    from sqlalchemy.orm import selectinload

    tenant = demo_world.tenant

    # Every seeded employee has a Current Employment spell that starts on
    # their hire date — the row the matcher measures tenure from.
    employees = (
        (await db.execute(select(Employee).where(Employee.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    spells = (
        (
            await db.execute(
                select(WorkExperience).where(WorkExperience.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    by_employee = {w.employee_id: w for w in spells}
    assert len(by_employee) == len(employees), "every demo employee needs a spell"
    for emp in employees:
        spell = by_employee[emp.id]
        assert spell.position_id == emp.position_id
        assert spell.start_date == emp.hire_date
        # Whoever still works here is in an open spell. The former
        # teammate's is closed: an "Inactive" card that also reads
        # "hire date — present" contradicts itself (HRP-682 review).
        if emp.status == "inactive":
            assert spell.end_date is not None
        else:
            assert spell.end_date is None
    assert any(e.status == "inactive" for e in employees), (
        "the seed keeps one former teammate — without them the closed "
        "spell above is never exercised"
    )

    cards = (
        (
            await db.execute(
                select(TalentCard)
                .options(selectinload(TalentCard.candidates))
                .where(TalentCard.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    floored = []
    for card in cards:
        min_years = (
            (
                await db.execute(
                    select(TalentCardSpecialization.min_experience_years).where(
                        TalentCardSpecialization.card_id == card.id
                    )
                )
            )
            .scalars()
            .all()
        )
        if not card.candidates or not any(m for m in min_years):
            continue
        floored.append(card)
        breakdown = await _compute_candidates_breakdown(
            db, card, [c.employee_id for c in card.candidates]
        )
        for bd in breakdown.values():
            if bd["exp_months"] is None:
                # HRP-713: a card may carry candidates from another ladder
                # on purpose (the DACH vacancy ranks a product manager),
                # and "no tenure on this card's specialization" is the
                # honest answer for them — the Experience chip paints it
                # red. What must never come back is the HRP-210
                # "current position matches" fallback standing in for a
                # measured number.
                assert bd["exp_via_current_position"] is False
                continue
            # A measured tenure, not the HRP-210 "current position matches"
            # fallback the demo was stuck on.
            assert bd["exp_months"] > 0
            assert bd["exp_via_current_position"] is False
        assert any(bd["exp_months"] is not None for bd in breakdown.values()), (
            f"{card.title}: a years floor with nobody measured against it"
        )
        # Whoever the card keeps as `matched` cleared the floor on tenure.
        for cand in card.candidates:
            if cand.status == "matched":
                assert breakdown[cand.employee_id]["exp_qualifies"], (
                    f"{card.title}: matched candidate below the years floor"
                )

    assert len(floored) >= 4, "the demo must show years floors on several cards"

    # And the floor has teeth: the DACH vacancy keeps an account executive
    # who is short on years — a red experience chip next to a real number.
    dach = next(c for c in cards if c.title.startswith("Senior Account Executive"))
    dach_breakdown = await _compute_candidates_breakdown(
        db, dach, [c.employee_id for c in dach.candidates]
    )
    verdicts = {bd["exp_qualifies"] for bd in dach_breakdown.values()}
    assert verdicts == {True, False}, "the DACH card must split on experience"


@pytest.mark.asyncio
async def test_seed_cross_tenant_isolation(db: AsyncSession, tenant, user):
    """Two demo sessions on different tenants must not see each other's
    employee rows."""
    import uuid as _uuid
    from datetime import datetime

    from app.core.security import hash_password
    from app.modules.auth.models import User
    from app.modules.company.models import Tenant

    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    other_tenant = Tenant(
        name=f"Other demo {_uuid.uuid4().hex[:6]}",
        slug=f"other-{_uuid.uuid4().hex[:8]}",
        is_demo=True,
    )
    db.add(other_tenant)
    await db.commit()
    await db.refresh(other_tenant)

    other_user = User(
        email=f"otherowner-{_uuid.uuid4().hex[:6]}@demo.example.com",
        password_hash=hash_password("testpass123"),
        first_name="Other",
        last_name="Owner",
        tenant_id=other_tenant.id,
        email_verified_at=datetime.now(UTC),
    )
    db.add(other_user)
    await db.commit()
    await db.refresh(other_user)

    await clone_seed_into_demo_tenant(db, other_tenant.id, owner_user_id=other_user.id)
    await db.commit()

    first_employees = (
        (await db.execute(select(Employee).where(Employee.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    second_employees = (
        (
            await db.execute(
                select(Employee).where(Employee.tenant_id == other_tenant.id)
            )
        )
        .scalars()
        .all()
    )
    assert first_employees
    assert second_employees
    first_ids = {e.id for e in first_employees}
    second_ids = {e.id for e in second_employees}
    assert first_ids.isdisjoint(second_ids)


@pytest.mark.asyncio
async def test_seed_creates_assessments_across_statuses(db: AsyncSession, demo_world):
    """HRP-314: assessments are back. The demo tenant ships cycles in
    every kanban status (draft / in_progress / done / cancelled) so the
    /assessments page lands on real content."""
    tenant = demo_world.tenant
    result = demo_world.seeded

    assert result["assessments"] > 0, "demo seed must create Assessment rows (HRP-314)"
    assert result["pdps"] > 0
    assert (
        result["notifications"] > 0
    ), "expected Notification rows when templates present"

    assessments = (
        (
            await db.execute(
                select(Assessment)
                .join(AssessmentStatus, Assessment.status_id == AssessmentStatus.id)
                .where(Assessment.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(assessments) == result["assessments"]

    status_rows = (await db.execute(select(AssessmentStatus))).scalars().all()
    code_by_id = {s.id: s.code for s in status_rows}
    seen_statuses = {code_by_id[a.status_id] for a in assessments}
    for expected in {"draft", "in_progress", "on_review", "done", "cancelled"}:
        assert (
            expected in seen_statuses
        ), f"Assessment status '{expected}' is missing — kanban will look empty"

    notifications = (
        (
            await db.execute(
                select(Notification).where(Notification.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(notifications) == result["notifications"]


@pytest.mark.asyncio
async def test_seed_assessments_have_criteria_type_set(db: AsyncSession, demo_world):
    """HRP-314: every demo assessment must declare a criteria_type so the
    Draft → Sent transition (which checks criteria_type IS NOT NULL) does
    not block the cycle the moment a user tries to send it."""
    tenant = demo_world.tenant

    assessments = (
        (await db.execute(select(Assessment).where(Assessment.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert assessments
    for a in assessments:
        assert a.criteria_type in {
            "competences",
            "target_position",
            "current_positions",
        }, (
            f"Assessment {a.title!r} has criteria_type={a.criteria_type!r}, "
            "expected one of competences/target_position/current_positions"
        )


@pytest.mark.asyncio
async def test_seed_180_360_assessments_have_division_manager(
    db: AsyncSession, demo_world
):
    """HRP-314: 180/360 cycles must pick up the assessee's Division
    Manager as a 'manager' participant — that's the whole point of those
    review types and the original HRP-300 cycles shipped without one."""
    tenant = demo_world.tenant

    assessments = (
        (
            await db.execute(
                select(Assessment)
                .join(AssessmentType, Assessment.type_id == AssessmentType.id)
                .where(
                    Assessment.tenant_id == tenant.id,
                    AssessmentType.code.in_(("180", "360")),
                )
            )
        )
        .scalars()
        .all()
    )
    assert assessments, "demo seed must include at least one 180/360 cycle"

    for a in assessments:
        participants = (
            (
                await db.execute(
                    select(AssessmentParticipant).where(
                        AssessmentParticipant.assessment_id == a.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        roles = {p.role for p in participants}
        assert (
            "self" in roles
        ), f"Assessment {a.title!r} is missing the self participant"
        assert "manager" in roles, (
            f"Assessment {a.title!r} ({a.id}) is a 180/360 cycle but has no "
            f"'manager' participant — the Division chain lookup did not "
            f"resolve a Division.manager_id"
        )


@pytest.mark.asyncio
async def test_seed_done_assessments_have_results_for_each_competence(
    db: AsyncSession, demo_world
):
    """HRP-314: every done cycle must produce one AssessmentResult per
    competence in its result_overrides so the /assessments/[id] results
    widget renders a populated table instead of an empty state."""
    from app.modules.demo.seed_data_assessments import ASSESSMENTS

    tenant = demo_world.tenant

    done_specs = [s for s in ASSESSMENTS if s["status_code"] == "done"]
    assert done_specs, "expected demo seed to ship at least one done assessment"

    for spec in done_specs:
        # Catches the gap where a done spec ships ``result_overrides=[]``
        # — the previous test would pass at 0==0 even though the results
        # widget would render an empty table on the demo.
        assert spec["result_overrides"], (
            f"Done spec {spec['title']!r} ships empty result_overrides — "
            "/assessments/[id] would render an empty results widget"
        )
        assessment = (
            await db.execute(
                select(Assessment).where(
                    Assessment.tenant_id == tenant.id,
                    Assessment.title == spec["title"],
                )
            )
        ).scalar_one()
        results = (
            (
                await db.execute(
                    select(AssessmentResult).where(
                        AssessmentResult.assessment_id == assessment.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(results) == len(spec["result_overrides"]), (
            f"Done assessment {spec['title']!r} has {len(results)} result rows, "
            f"expected {len(spec['result_overrides'])}"
        )


# ---------------------------------------------------------------------------
# S2 follow-up: indicators + per-indicator assessment answers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seed_competences_have_indicators_per_skill_level(
    db: AsyncSession, demo_world
):
    """Each demo competence ships one indicator per ladder cell.

    HRP-299 collapsed the legacy 4-level ladder onto the 3-level origin
    set. The seed dedupes by (competence, skill_level), so an INDICATORS
    spec carrying both an sl-l3 and an sl-l4 entry for the same
    competence lands as a single Advanced indicator — not two indicators
    on the same Advanced row (which is the duplicated-ladder UX HRP-299
    was meant to eliminate).
    """
    tenant = demo_world.tenant

    competences = (
        (await db.execute(select(Competence).where(Competence.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(competences) >= len(COMPETENCES)

    # Expected count: unique (competence_key, collapsed skill_level_key)
    # pairs across INDICATORS, where sl-l4 collapses onto sl-l3.
    _COLLAPSE = {"sl-l4": "sl-l3"}
    expected_cells = {
        (
            spec["competence_key"],
            _COLLAPSE.get(spec["skill_level_key"], spec["skill_level_key"]),
        )
        for spec in INDICATORS
    }

    indicators = (
        (await db.execute(select(Indicator).where(Indicator.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(indicators) == len(expected_cells)

    by_competence: dict = {}
    for ind in indicators:
        by_competence.setdefault(ind.competence_id, []).append(ind)
    for comp in competences:
        rows = by_competence.get(comp.id, [])
        # Every indicator on a competence sits on a distinct skill_level
        # — no duplicate Advanced rows, no duplicate any-level rows.
        assert len({r.skill_level_id for r in rows}) == len(rows), (
            f"Competence {comp.title!r} has duplicate indicators on the "
            f"same skill_level"
        )
        # And no competence ships more than the 3-level ladder allows.
        assert len(rows) <= 3, (
            f"Competence {comp.title!r} has {len(rows)} indicators, "
            f"expected ≤ 3 (one per origin ladder cell)"
        )


@pytest.mark.asyncio
async def test_seed_in_progress_and_done_assessments_have_answers(
    db: AsyncSession, demo_world
):
    """HRP-314: every in_progress / on_review / done cycle must produce
    at least one AssessmentAnswer per resolvable competence_key. Draft /
    cancelled cycles intentionally have no answers — asserted via the
    per-spec answer count, not a blanket "any > 0" so a silent 80% drop
    in answers still fails the test."""
    from app.modules.demo.seed_data_assessments import ASSESSMENTS

    tenant = demo_world.tenant

    for spec in ASSESSMENTS:
        assessment = (
            await db.execute(
                select(Assessment).where(
                    Assessment.tenant_id == tenant.id,
                    Assessment.title == spec["title"],
                )
            )
        ).scalar_one()
        answers = (
            (
                await db.execute(
                    select(AssessmentAnswer).where(
                        AssessmentAnswer.assessment_id == assessment.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        if spec["status_code"] in {"in_progress", "on_review", "done"}:
            assert answers, (
                f"Assessment {spec['title']!r} ({spec['status_code']}) "
                "must have AssessmentAnswer rows so the scoring form is "
                "not blank"
            )
        else:
            assert not answers, (
                f"Assessment {spec['title']!r} ({spec['status_code']}) "
                "must not ship AssessmentAnswer rows — draft/cancelled "
                "cycles should look untouched"
            )


# ---------------------------------------------------------------------------
# HRP-296 wave: demo-tenant correctness pass
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seed_uses_origin_skill_levels_only(db: AsyncSession, demo_world):
    """HRP-299: demo no longer ships a 4-level custom skill ladder. After
    the seed runs the tenant must only see the 3 origin levels (Basic /
    Intermediate / Advanced), not a 3+N mix."""
    tenant = demo_world.tenant

    tenant_levels = (
        (await db.execute(select(SkillLevel).where(SkillLevel.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert tenant_levels == [], (
        "demo seed should not create tenant-scoped SkillLevels (HRP-299); "
        f"got {[lvl.title for lvl in tenant_levels]}"
    )


@pytest.mark.asyncio
async def test_seed_fills_plan_items_with_materials(db: AsyncSession, demo_world):
    """HRP-713: a seeded development plan opens with something to study.

    The seeder wrote PDPItem rows and stopped, so every in_progress /
    review plan in the demo showed items with an empty Materials block —
    while a plan created on stage through the product arrives full. Block
    3 of the sales script walks somebody else's plan and clicks a
    material, so the fixtures have to carry them too.
    """
    tenant = demo_world.tenant

    items = (
        (
            await db.execute(
                select(PDPItem)
                .join(PDP, PDP.id == PDPItem.pdp_id)
                .where(PDP.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    competence_items = [i for i in items if i.competence_id is not None]
    assert competence_items, "the demo ships plans built on competences"

    materials_by_item: dict = {}
    for row in (
        (
            await db.execute(
                select(PDPItemMaterial).where(
                    PDPItemMaterial.item_id.in_([i.id for i in competence_items])
                )
            )
        )
        .scalars()
        .all()
    ):
        materials_by_item.setdefault(row.item_id, []).append(row)

    empty = [i.title for i in competence_items if i.id not in materials_by_item]
    assert not empty, f"plan items seeded without any material: {empty}"

    # No seeded plan runs on the GTM ladder — the sales plan is the one
    # the presenter builds on stage from Will's card, and it inherits
    # these Material rows through the product's own filler. So pin the
    # links where they live: every material behind the three sales
    # competences has to open on something.
    gtm = {"c-sales-discovery", "c-product-knowledge", "c-objection-handling"}
    sales_titles = {m["title"] for m in MATERIALS if m["competence_key"] in gtm}
    # HRP-767 narrowed this from "all nine carry a link". Six of them are
    # the fictional company's own workshops and playbooks, and the links
    # they used to carry were invented — an internal product tour opening
    # our documentation site. What the sales script actually needs is one
    # material the presenter can open, at the level the plan reaches:
    # Will Gapp is a junior grade, so his plan caps at level 1.
    entry_level_titles = {
        m["title"]
        for m in MATERIALS
        if m["competence_key"] in gtm and m["skill_level_key"] == "sl-l1"
    }
    sales_materials = [
        m
        for m in (
            await db.execute(select(Material).where(Material.tenant_id == tenant.id))
        )
        .scalars()
        .all()
        if m.title in sales_titles
    ]
    assert len(sales_materials) == 9, "three GTM competences x three levels"
    openable = [
        m for m in sales_materials if m.link and m.title in entry_level_titles
    ]
    assert openable, (
        "no openable GTM material at level 1 — the sales script clicks one "
        "inside the plan it builds on stage"
    )
    ours = [m.title for m in sales_materials if m.link and "hrpulsar.com" in m.link]
    assert not ours, f"GTM material pointing at our own site: {ours}"


@pytest.mark.asyncio
async def test_seed_attaches_materials_to_every_competence_level(
    db: AsyncSession, demo_world
):
    """HRP-298: every (competence × Basic/Intermediate/Advanced) cell
    must produce at least one Material row so the /competences "Materials"
    tab is non-empty."""
    tenant = demo_world.tenant

    competences = (
        (await db.execute(select(Competence).where(Competence.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert competences

    materials = (
        (await db.execute(select(Material).where(Material.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(materials) == len(MATERIALS)

    by_competence: dict = {}
    for m in materials:
        by_competence.setdefault(m.competence_id, set()).add(m.skill_level_id)
    for comp in competences:
        levels = by_competence.get(comp.id, set())
        assert len(levels) == 3, (
            f"Competence {comp.title!r} has materials on {len(levels)} "
            "levels, expected 3 (Basic/Intermediate/Advanced)"
        )


@pytest.mark.asyncio
async def test_seed_grades_reuse_origin_dictionary_items(db: AsyncSession, demo_world):
    """HRP-302: demo no longer creates tenant-scoped Custom copies of the
    System grade dictionary — the Dictionaries → Grades page must render
    a single Junior / Middle / Senior / Lead / Principal set."""
    tenant = demo_world.tenant

    tenant_grades = (
        (
            await db.execute(
                select(DictionaryItem).where(
                    DictionaryItem.tenant_id == tenant.id,
                    DictionaryItem.type == "grade",
                )
            )
        )
        .scalars()
        .all()
    )
    assert tenant_grades == [], (
        "demo seed should not create tenant-scoped grade DictionaryItems "
        f"when origin rows exist (HRP-302); got {[g.title for g in tenant_grades]}"
    )


@pytest.mark.asyncio
async def test_seed_engineering_parent_has_manager_and_deputy(
    db: AsyncSession, demo_world
):
    """HRP-303: the Engineering parent division (no direct headcount,
    only sub-divisions) must still have manager_id + deputy_manager_id
    wired up so downstream assessment / PDP flows can resolve a Division
    Manager for any employee dragged under it."""
    tenant = demo_world.tenant

    eng = (
        await db.execute(
            select(Division).where(
                Division.tenant_id == tenant.id,
                Division.name == "Engineering",
                Division.parent_id.is_(None),
            )
        )
    ).scalar_one()
    assert eng.manager_id is not None, "Engineering must have a Manager"
    assert eng.deputy_manager_id is not None, "Engineering must have a Deputy Manager"
    assert (
        eng.manager_id != eng.deputy_manager_id
    ), "Manager and Deputy Manager must be different employees"


def test_demo_session_ttl_default_is_four_hours():
    """HRP-297: the documented behaviour is that a demo session lives
    for 4 h; the default must match so a deploy that forgets the env
    override does not log visitors out at the 30-minute mark."""
    from app.config import settings

    assert settings.demo_session_ttl_seconds == 14400
    assert settings.demo_inactivity_ttl_seconds == 14400


def test_seed_analysis_payloads_match_writer_schemas():
    """The interview page renders ``analysis_data`` through the real
    ``ProcessFinding``/``BlindSpot``/``RedFlag`` shapes (HRP-579) —
    the plain strings seeded before crashed the demo's Elena page."""
    from app.modules.recruitment.prompts_interview import (
        BlindSpot,
        ProcessFinding,
        RedFlag,
    )

    profile_slugs = {
        c["id"]
        for v in VACANCIES
        if v["key"] == "senior-backend"
        for c in v["profile"]["competences"]
    }
    for payload in (ELENA_INTERVIEW_ANALYSIS, TOMAS_INTERVIEW_ANALYSIS):
        assert payload["verdict"] in {"recommended", "needs_check", "not_recommended"}
        for item in payload["process_findings"]:
            ProcessFinding.model_validate(item)
        for item in payload["blind_spots"]:
            BlindSpot.model_validate(item)
            # The panel resolves the competence name via the vacancy
            # profile — an unknown slug renders a nameless blind spot.
            assert item["competence_id"] in profile_slugs
        for item in payload["red_flags"]:
            RedFlag.model_validate(item)


@pytest.mark.asyncio
async def test_seed_parks_a_review_the_presenter_can_approve(
    db: AsyncSession,
    tenant,
    user,
    assessment_statuses,
    assessment_types,
    default_answer_scale,
):
    """HRP-713: the demo's climax is one assessment waiting on review.

    The presenter opens it, reads the self/manager divergence and presses
    Finish. That only works if the seed left exactly the state the
    product's own ``_maybe_auto_move_to_on_review`` leaves — every
    participant finished, preliminary results already computed, nothing
    approved — and if the self column really does sit above the manager
    column, which is the whole reason the checkpoint exists.
    """
    from app.modules.assessment.service import change_status
    from app.modules.demo.seed_data_assessments import ASSESSMENTS

    spec = next(a for a in ASSESSMENTS if a["status_code"] == "on_review")

    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    review = (
        await db.execute(
            select(Assessment)
            .join(AssessmentStatus, AssessmentStatus.id == Assessment.status_id)
            .where(
                Assessment.tenant_id == tenant.id,
                AssessmentStatus.code == "on_review",
            )
        )
    ).scalar_one()
    assert review.finished_at is None, "nothing is approved yet"

    participants = (
        await db.execute(
            select(AssessmentParticipant).where(
                AssessmentParticipant.assessment_id == review.id
            )
        )
    ).scalars().all()
    assert {p.role for p in participants} == {"self", "manager"}
    assert all(p.is_completed for p in participants), (
        "on_review means everybody answered — an unfinished participant "
        "would have left the cycle in in_progress"
    )

    results = (
        await db.execute(
            select(AssessmentResult).where(
                AssessmentResult.assessment_id == review.id
            )
        )
    ).scalars().all()
    assert len(results) == len(spec["competence_keys"]), (
        "the auto-transition computes preliminary results for every "
        "competence — without them the On Review page is blank"
    )

    # ``self_bias``: the assessee rates themselves above their manager on
    # every single indicator, so the comparison view has a divergence to
    # show rather than two identical columns.
    role_by_participant = {p.id: p.role for p in participants}
    answers = (
        await db.execute(
            select(AssessmentAnswer).where(
                AssessmentAnswer.assessment_id == review.id
            )
        )
    ).scalars().all()
    by_indicator: dict = {}
    for ans in answers:
        by_indicator.setdefault(ans.indicator_id, {})[
            role_by_participant[ans.participant_id]
        ] = ans.score
    assert by_indicator
    flat = [
        (ind, scores)
        for ind, scores in by_indicator.items()
        if not scores["self"] > scores["manager"]
    ]
    assert not flat, f"self must outscore manager on every indicator: {flat}"

    # Approving it changes the numbers on screen by nothing at all.
    before = {r.competence_id: (r.percent, r.avg_score) for r in results}
    await change_status(db, tenant.id, review.id, "done")
    after = {
        r.competence_id: (r.percent, r.avg_score)
        for r in (
            await db.execute(
                select(AssessmentResult).where(
                    AssessmentResult.assessment_id == review.id
                )
            )
        ).scalars().all()
    }
    assert after == before, (
        "pressing Finish rewrote the results the reviewer had just read"
    )


@pytest.mark.asyncio
async def test_seeded_results_survive_a_recompute(
    db: AsyncSession,
    tenant,
    user,
    assessment_statuses,
    assessment_types,
    default_answer_scale,
):
    """The seeded percent must equal what the recompute engine derives
    from the seeded answers — otherwise the first status re-transition
    (or calibration reset) silently rewrites the storyline: every
    below-the-bar score snapped to 75 and the dev-loop story vanished
    (review finding)."""
    from app.modules.assessment.service import _recompute_assessment_results

    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    scored = (
        await db.execute(
            select(Assessment)
            .join(AssessmentStatus, AssessmentStatus.id == Assessment.status_id)
            .where(
                Assessment.tenant_id == tenant.id,
                # HRP-713: on_review carries preliminary results too, and it
                # is the one assessment the presenter finishes on stage — a
                # guard that skipped it would miss the only drift that shows
                # up live.
                AssessmentStatus.code.in_(["done", "on_review"]),
            )
        )
    ).scalars().all()
    assert scored

    before: dict = {}
    for a in scored:
        rows = (
            await db.execute(
                select(AssessmentResult).where(
                    AssessmentResult.assessment_id == a.id
                )
            )
        ).scalars().all()
        for r in rows:
            before[(a.id, r.competence_id)] = (r.percent, r.avg_score)

    for a in scored:
        await _recompute_assessment_results(db, a)
    await db.commit()

    drifted = {}
    for a in scored:
        rows = (
            await db.execute(
                select(AssessmentResult).where(
                    AssessmentResult.assessment_id == a.id
                )
            )
        ).scalars().all()
        for r in rows:
            # HRP-713: avg_score travels with percent. The seed stored the
            # 0..4 scale mean while the engine stores the 0..1 ratio, so
            # the Avg Score column jumped the first time anybody pressed
            # Finish on a seeded assessment — live, mid-demo.
            if before[(a.id, r.competence_id)] != (r.percent, r.avg_score):
                drifted[(str(a.title), str(r.competence_id))] = (
                    before[(a.id, r.competence_id)],
                    (r.percent, r.avg_score),
                )
    assert not drifted, f"recompute changed seeded results: {drifted}"


async def test_seeded_tenant_tells_the_dev_loop_story(db: AsyncSession, demo_world):
    """The demo's first screen is the dashboard dev-loop: the seed must
    produce below-the-bar employees without a plan (GTM storyline), an
    overdue plan and a stalled review — so a fresh demo session opens
    on real problems with real actions, not flat stats."""
    from app.modules.analytics.service import dev_loop
    from app.modules.auth.models import User as AuthUser

    tenant = demo_world.tenant

    payload = await dev_loop(db, tenant.id, None)
    findings = {f["code"]: f for f in payload["findings"]}

    # Storyline A: sales team below the bar with no development plan.
    # Floor is the GTM trio (Victor, Noah, Will) — HRP-737 moved Anna out
    # of this cohort by giving her an open Q4 plan for the gap her closed
    # Q3 plan did not cover.
    assert "gaps_without_plan" in findings
    assert findings["gaps_without_plan"]["count"] >= 3
    # Storyline B: an overdue plan. HRP-941 narrowed the stuck row to plans
    # in review: the storyline's stalled plan is "returned" (back with its
    # author) and the seed's review plans are fresh, so a freshly seeded demo
    # has no stuck row. Seeding a review plan aged past the threshold — the
    # demo seed's call, not this pin's — brings it back.
    assert findings["pdp_overdue"]["count"] >= 1
    assert "pdp_stuck_review" not in findings
    # Coverage is deliberately partial — the "run assessments" CTA fires.
    assert "assessment_coverage" in findings
    assert 0 < payload["stages"]["assessed"]["percent"] < 100
    # Ivan Petrov: gap that HAS a plan — the plan is just going nowhere.
    assert payload["stages"]["developing"]["gap_employees_with_plan"] >= 1
    # HRP-737: Anna's closed Q3 plan left one competence under the bar, so
    # she carries an OPEN Q4 plan for it — the demo shows the loop repeating
    # instead of queueing her as unattended work. Assert the cohort itself,
    # not the finding's employee list: that list is capped for display, so a
    # truncated one would hide her absence rather than prove it.
    anna = (
        await db.execute(
            select(Employee)
            .join(AuthUser, Employee.user_id == AuthUser.id)
            .where(
                Employee.tenant_id == tenant.id,
                AuthUser.email == "anna.rising@demo.example.com",
            )
        )
    ).scalar_one()
    anna_cohorts = issue_cohorts(
        await collect_issue_facts(db, tenant.id, visible_employee_ids=None)
    )
    assert anna.id in anna_cohorts["competence_gap"], (
        "Anna's remaining gap is the premise — without it the Q4 plan is noise"
    )
    assert anna.id not in anna_cohorts["gaps_without_plan"], (
        "Anna's open Q4 plan must keep her out of the dashboard action queue"
    )
    assert payload["stages"]["developing"]["gap_employees_with_plan"] >= 3
    # Storyline C: Bella Martins closed her Python gap in a re-assessment.
    assert payload["stages"]["closed"]["gaps_closed"] >= 1
    # Anna's Q3 plan finished before its deadline — the sub-line is alive.
    assert payload["stages"]["closed"]["plans_done_on_time"] >= 1

    # The demo employee persona (Will Gapp, HRP-713) opens a live
    # personal dashboard: the two findings the sales script names, three
    # named gaps and a growth direction one rung up the sales ladder.
    from app.modules.analytics.service import my_loop

    persona = (
        await db.execute(
            select(AuthUser).where(
                AuthUser.tenant_id == tenant.id,
                AuthUser.email == "will.gapp@demo.example.com",
            )
        )
    ).scalar_one()
    personal = await my_loop(db, tenant.id, persona.id)
    codes = {f["code"] for f in personal["findings"]}
    # Both chips at once is the whole point of the 200-day-old review.
    assert {"gap_without_plan", "assessment_stale"} <= codes
    assert personal["stages"]["gaps"]["competences"] == 3
    assert personal["stages"]["developing"]["pdp"] is None, (
        "the presenter creates this plan live — a seeded one steals the beat"
    )
    # ``my_loop`` only calls a competence a strength when it clears the
    # passing bar, and every one of hers is a gap by construction — so the
    # strengths block is empty until the re-assessment is approved on
    # stage. Pin what the presenter actually sees, not what reads better.
    assert personal["strengths"]["top"] == []
    assert personal["growth"] is not None
    assert personal["growth"]["next_grade"]["title"] == "Middle"
    assert len(personal["growth"]["missing"]) == 3


@pytest.mark.asyncio
async def test_seeded_tenant_answers_each_period_differently(
    db: AsyncSession, demo_world
):
    """HRP-766: the 30 / 90 / 365 switch has to move numbers.

    Two halves, and the bug needed both. The tiles ignored the period
    outright, and every event the seed laid down sat inside the last
    month -- so even after the code read the parameter, three periods
    would still have printed one snapshot three times.
    """
    tenant = demo_world.tenant

    from app.modules.analytics.service import dev_loop

    by_period = {
        days: await dev_loop(db, tenant.id, None, days=days)
        for days in (30, 90, 365)
    }
    completed = {
        days: payload["dynamics"]["plans_completed"]
        for days, payload in by_period.items()
    }
    assert completed[30] < completed[90] < completed[365], completed
    on_time = {
        days: payload["stages"]["closed"]["plans_done_on_time"]
        for days, payload in by_period.items()
    }
    assert on_time[30] < on_time[90] < on_time[365], on_time
    # The tile has to say which window it is answering over, or the
    # reader cannot tell a changed period from changed data.
    assert [p["stages"]["closed"]["window_days"] for p in by_period.values()] == [
        30,
        90,
        365,
    ]
    # HRP-766 asks the shortest and the longest period to disagree; assert
    # the whole block so a future seed cannot quietly flatten one of them.
    assert by_period[30]["stages"] != by_period[365]["stages"]
    # HRP-724 REDO: a competence counts as raised only when an assessment
    # completed after a finished plan scores it above the one before the
    # plan. Anna's Q3 plan (a week back) sits inside every window, her Q2
    # review precedes it and her Q4 review follows it, so each period has
    # something to show -- and the same two competences in all three.
    raised = {
        days: payload["dynamics"]["competences_improved"]
        for days, payload in by_period.items()
    }
    assert all(n >= 1 for n in raised.values()), raised


@pytest.mark.asyncio
async def test_demo_recruiting_funnel_tells_the_recommendation_story(
    db: AsyncSession, demo_world
):
    """HRP-666: the vacancy the demo opens on must be readable at a glance.

    Three candidates, each in a funnel stage, and all three manager/AI
    states represented: agreement (Elena), one explainable disagreement
    (Tomás — the AI rated his payments background near the top, the
    manager did not), and no manager opinion yet (Priya). Without the
    manager rounds the MANAGER column, the % match and the whole
    DIVERGENCE story were empty on every demo row.

    HRP-662 rides on the same fixture: ``score_divergence`` is now the
    per-competence count, so the flag and the number in one row agree.
    """
    from app.modules.recruitment import candidate_service

    tenant = demo_world.tenant

    vacancy = (
        await db.execute(
            select(Vacancy).where(
                Vacancy.tenant_id == tenant.id,
                Vacancy.title == "Senior Backend Engineer — Payments",
            )
        )
    ).scalar_one()

    rows, _total = await candidate_service.list_vacancy_candidates_enriched(
        db, tenant.id, vacancy.id
    )
    assert len(rows) == 3, "HRP-666 caps the headline funnel at three candidates"
    by_name = {r["candidate_name"]: r for r in rows}
    assert set(by_name) == {"Elena Volkova", "Priya Shah", "Tomás Becker"}
    assert all(r["stage"] is not None for r in rows), "every demo row has a stage"

    elena = by_name["Elena Volkova"]
    assert elena["manager_score"] is not None
    assert elena["divergence_count"] == 0
    assert elena["score_divergence"] is False

    tomas = by_name["Tomás Becker"]
    assert tomas["manager_score"] is not None
    assert tomas["divergence_count"] == 1
    assert tomas["score_divergence"] is True
    assert tomas["divergence_top"][0]["competence_name"] == "Payments domain"
    # The card verdict agrees with the verdict his own interview analysis
    # produced — a "recommended" chip over a "needs check" analysis was
    # exactly the kind of noise the ticket is about.
    assert tomas["ai_verdict"] == "needs_check"

    priya = by_name["Priya Shah"]
    assert priya["manager_score"] is None
    assert priya["ai_verdict"] == "not_recommended"


@pytest.mark.asyncio
async def test_flagship_funnel_reads_as_a_real_pipeline(db: AsyncSession, demo_world):
    """HRP-657 (redo): three candidates, three obviously different matches.

    The complaint was a funnel that looked staged: resumes with empty
    fields behind rows that printed a verdict. The resumes arrived with
    v1.22.0; what was left was the ranking. The AI % match is scored over
    the competences a round actually covered, so a strong senior whose
    interview only reached three of eight competences landed at 36% —
    below the junior the same screen calls "not recommended". A demo that
    ranks the wrong way round is worse than one with blank fields.

    Pins the shape rather than the exact numbers: the resumes are
    complete, every candidate has a run, and the three matches are far
    enough apart, and in the right order, to be read off the list.
    """
    from app.modules.recruitment.models import AIAnalysisRun, Candidate, Vacancy

    tenant = demo_world.tenant

    vacancy = (
        await db.execute(
            select(Vacancy).where(
                Vacancy.tenant_id == tenant.id,
                Vacancy.title.like("Senior Backend Engineer%"),
            )
        )
    ).scalar_one()

    rows = (
        (
            await db.execute(
                select(CandidateVacancy, Candidate)
                .join(Candidate, Candidate.id == CandidateVacancy.candidate_id)
                .where(CandidateVacancy.vacancy_id == vacancy.id)
            )
        )
        .all()
    )
    assert len(rows) == 3, "the flagship funnel is the one a visitor reads first"

    for cv, candidate in rows:
        parsed = candidate.parsed_resume_jsonb or {}
        # Every section the candidate card renders — a blank one is the
        # reported symptom, and the card gives no hint which is missing.
        assert parsed.get("summary"), candidate.full_name
        for section in ("experience", "education", "skills", "languages"):
            assert parsed.get(section), f"{candidate.full_name}: {section}"
        runs = (
            (
                await db.execute(
                    select(AIAnalysisRun).where(
                        AIAnalysisRun.candidate_vacancy_id == cv.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(runs) == 1, candidate.full_name
        assert cv.ai_score is not None, candidate.full_name

    # The per-competence match the list column actually prints, not the
    # headline ai_score — that is the number the redo was about.
    from app.modules.recruitment.assessment_service import get_assessment_matrix

    matrix = await get_assessment_matrix(db, tenant.id, vacancy.id)
    by_name = {
        c["name"]: c["ai_percent"] for c in matrix["candidates"]
    }
    elena = by_name["Elena Volkova"]
    tomas = by_name["Tomás Becker"]
    priya = by_name["Priya Shah"]
    assert elena is not None and tomas is not None
    assert elena > tomas, (by_name, "the offer-stage candidate must lead")
    assert tomas > (priya or 0), (
        by_name,
        "the seven-year senior must outrank the three-year junior",
    )
    # Far enough apart to be told apart at a glance: the funnel used to
    # separate second from third by under two points.
    assert elena - tomas >= 10, by_name
    assert tomas - (priya or 0) >= 10, by_name


@pytest.mark.asyncio
async def test_seeded_analysis_runs_back_the_candidate_card(
    db: AsyncSession, demo_world
):
    """HRP-666: AI Insights reads ``AIAnalysisRun``, not the interview.

    Without a run the card offered "Analyze this candidate" on the very
    candidates whose finished analysis the demo is meant to show off.
    """
    from app.modules.recruitment.models import AIAnalysisRun

    tenant = demo_world.tenant

    runs = (
        (
            await db.execute(
                select(AIAnalysisRun).where(AIAnalysisRun.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    # HRP-726: one run per seeded candidate — the list columns are a
    # summary of the card, so a row with a verdict must have a run.
    assert len(runs) == len(candidates()) + len(EXTRA_CANDIDATES)
    for run in runs:
        assert run.status == "completed"
        assert run.verdict_summary
        # HRP-680: the interview-backed runs are ``full``; a resume-only
        # run has no interview by construction.
        assert (run.interview_id is not None) is (run.mode == "full")
    modes = sorted(r.mode for r in runs)
    assert modes.count("full") == 7, "two headline + one hero per supporting funnel"
    assert set(modes) == {"full", "resume_only"}


@pytest.mark.asyncio
async def test_seeded_resume_citations_open_the_resume(db: AsyncSession, demo_world):
    """HRP-680: the AI Insights citation chips are click-to-locate into
    the parsed resume, and both halves only exist on a resume-only run —
    ``extract_resume_excerpts`` returns nothing for ``full``.
    """
    from app.modules.recruitment import resume_analysis_service
    from app.modules.recruitment.models import AIAnalysisRun

    tenant = demo_world.tenant

    candidate = (
        await db.execute(
            select(Candidate).where(
                Candidate.tenant_id == tenant.id,
                Candidate.email == "priya.shah@example.com",
            )
        )
    ).scalar_one()
    # HRP-726: every supporting funnel has resume-only runs now, so pin
    # the one this test is about instead of assuming it is the only one.
    run = (
        await db.execute(
            select(AIAnalysisRun)
            .join(
                CandidateVacancy,
                CandidateVacancy.id == AIAnalysisRun.candidate_vacancy_id,
            )
            .where(
                AIAnalysisRun.tenant_id == tenant.id,
                AIAnalysisRun.mode == "resume_only",
                CandidateVacancy.candidate_id == candidate.id,
            )
        )
    ).scalar_one()
    assert run.candidate_vacancy_id
    parsed = candidate.parsed_resume_jsonb
    assert parsed, "the chips have no resume to point at"

    # Same call the runs endpoint makes — the raw payload never reaches
    # the client, so this is the only place the chips come from.
    current_hash = await resume_analysis_service.current_resume_hash_for_candidate(
        db, tenant.id, candidate.id
    )
    read = resume_analysis_service.serialize_run_for_read(run, current_hash)
    assert read.resume_excerpts, "resume-only run produced no citation chips"
    # A freshly cloned demo must not open on a "resume updated" banner.
    assert read.resume_outdated is False

    companies = {e["company"] for e in parsed["experience"]}
    for excerpt in read.resume_excerpts:
        if excerpt.section == "experience":
            assert excerpt.source_company in companies


@pytest.mark.asyncio
async def test_seeded_money_is_all_in_the_installation_currency(
    db: AsyncSession, tenant, user, monkeypatch
):
    """HRP-708: one currency across the whole demo tenant.

    The seed used to pick its currency off the interface locale, so a
    USD flagship got EUR vacancies and EUR grade cells sitting next to
    the USD compensations the column default writes — two currencies in
    one demo workspace.
    """
    monkeypatch.setattr(settings, "billing_currency", "USD")
    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    cells = (
        (
            await db.execute(
                select(GradeSpecialization).where(
                    GradeSpecialization.tenant_id == tenant.id
                )
            )
        )
        .scalars()
        .all()
    )
    vacancies = (
        (await db.execute(select(Vacancy).where(Vacancy.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert cells and vacancies
    assert {cell.salary_currency for cell in cells} == {"USD"}
    assert {vacancy.salary_currency for vacancy in vacancies} == {"USD"}

    # The money the seed writes has to agree with the money the app
    # writes afterwards: Compensation.currency defaults through the same
    # installation_currency() the seed now reads.
    employee = (
        (await db.execute(select(Employee).where(Employee.tenant_id == tenant.id)))
        .scalars()
        .first()
    )
    assert employee is not None
    compensation = Compensation(
        tenant_id=tenant.id,
        employee_id=employee.id,
        type="salary",
        amount=9_000_000,
        effective_date=date(2026, 1, 1),
    )
    db.add(compensation)
    await db.flush()
    assert compensation.currency == "USD"
    assert {cell.salary_currency for cell in cells} == {compensation.currency}


@pytest.mark.parametrize("locale", ["en", "de", "ru"])
def test_rouble_site_quotes_monthly_bands_whatever_the_locale(monkeypatch, locale):
    """HRP-708: the rouble conversion follows the site's currency, so the
    interface language no longer moves the salary figures either way."""
    monkeypatch.setattr(settings, "billing_currency", "RUB")
    monkeypatch.setattr(settings, "default_locale", locale)
    assert _seed_salary(90_000) == 360_000
    assert _seed_salary(None) is None

    monkeypatch.setattr(settings, "billing_currency", "EUR")
    assert _seed_salary(90_000) == 90_000


@pytest.mark.asyncio
async def test_every_seeded_vacancy_row_has_the_card_behind_it(
    db: AsyncSession, demo_world
):
    """HRP-726: the candidates table is a summary, not an independent claim.

    The bug this pins: six of the seven demo vacancies printed an AI
    score, a verdict and a manager score straight out of the
    ``candidate_vacancies.ai_*`` mirror columns while nothing stood
    behind them — clicking the row opened a blank card. So for every
    vacancy the seed lays down, every row the vacancy table renders must
    be backed by the record the card reads: a verdict by an
    ``AIAnalysisRun``, a manager score by an ``AssessmentRound``, and
    every candidate by a parsed resume the card can render.
    """
    from app.modules.recruitment.candidate_service import (
        get_candidate_full_card,
        list_vacancy_candidates_enriched,
    )
    from app.modules.recruitment.manager_assessment_models import AssessmentRound
    from app.modules.recruitment.models import AIAnalysisRun
    from app.modules.recruitment.schemas import CandidateCanonicalCardRead

    tenant = demo_world.tenant

    vacancies = (
        (await db.execute(select(Vacancy).where(Vacancy.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert len(vacancies) == len(VACANCIES) + len(EXTRA_VACANCIES)

    runs = {
        r.candidate_vacancy_id
        for r in (
            await db.execute(
                select(AIAnalysisRun).where(AIAnalysisRun.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    }
    rounds = {
        r.candidate_vacancy_id
        for r in (
            await db.execute(
                select(AssessmentRound).where(AssessmentRound.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    }

    unscored_funnels = 0
    for vacancy in vacancies:
        rows, total = await list_vacancy_candidates_enriched(db, tenant.id, vacancy.id)
        assert rows, f"{vacancy.title} has no candidates"
        assert total == len(rows)
        # Every vacancy names a position — the Position column read
        # ``---`` on all seven before this ticket; Customer Success Lead
        # got its own rung in HRP-1353.
        assert vacancy.position_id is not None, vacancy.title

        unscored = 0
        cv_by_id = {
            cv.id: cv
            for cv in (
                await db.execute(
                    select(CandidateVacancy).where(
                        CandidateVacancy.vacancy_id == vacancy.id,
                        CandidateVacancy.tenant_id == tenant.id,
                    )
                )
            )
            .scalars()
            .all()
        }
        for row in rows:
            where = f"{vacancy.title} / {row['candidate_name']}"
            # HRP-726: the stored mirror has to equal what the product
            # derives on read, or the list shows one value and the card
            # another depending on which screen you opened.
            assert row["ai_readiness"] == cv_by_id[row["id"]].ai_readiness, where
            if row["ai_verdict"] and row["ai_verdict"] != "pending":
                assert row["id"] in runs, f"verdict without an analysis run: {where}"
            if row["manager_score"] is not None:
                assert row["id"] in rounds, f"score without a round: {where}"
            else:
                unscored += 1

            candidate = await db.get(Candidate, row["candidate_id"])
            assert candidate is not None
            parsed = candidate.parsed_resume_jsonb
            assert parsed, f"empty resume: {where}"
            # The card renders these three; a card of empty sections is
            # the screenshot on the ticket.
            assert parsed.get("summary"), where
            assert parsed.get("experience"), where
            assert parsed.get("skills"), where

            card = await get_candidate_full_card(db, tenant.id, row["candidate_id"])
            card.pop("etag", None)
            assert CandidateCanonicalCardRead.model_validate(card)
        if unscored:
            unscored_funnels += 1
        # A funnel where the manager has scored nobody teaches the
        # visitor nothing about the manager-vs-AI comparison.
        assert unscored < len(rows), f"{vacancy.title}: nobody is scored"

    # HRP-726: "Not scored yet" is a real state and the demo should show
    # it — but only on funnels big enough to spare a row.
    assert unscored_funnels >= 4


@pytest.mark.asyncio
async def test_seed_individual_competences_carry_their_level(
    db: AsyncSession, demo_world
):
    """HRP-1171: every competence of an "individual competences" criteria
    names its level — Advanced, the level the seeded questionnaires reach —
    which the criteria drawer and PUT .../criteria now require."""
    from app.modules.assessment.models import AssessmentCompetence

    tenant = demo_world.tenant

    rows = (
        await db.execute(
            select(AssessmentCompetence.skill_level_id, SkillLevel.title)
            .join(Assessment, Assessment.id == AssessmentCompetence.assessment_id)
            .outerjoin(
                SkillLevel, SkillLevel.id == AssessmentCompetence.skill_level_id
            )
            .where(
                Assessment.tenant_id == tenant.id,
                Assessment.criteria_type == "competences",
            )
        )
    ).all()
    assert rows
    assert {title for _level, title in rows} == {"Advanced"}


@pytest.mark.asyncio
async def test_seeded_analyses_follow_the_prompt_contract(db: AsyncSession, demo_world):
    """HRP-1003 review round 3: a seeded analysis is shaped as the product
    writes one, so the candidate card and the vacancy table agree.

    The analysis prompts (``recruitment/prompts_interview.py``) leave a
    ``not_covered`` competence without a score in both modes, and an
    ``insufficient`` one in resume-only mode; the resume-only prompt also
    puts every ``not_covered`` competence into ``blind_spots``. The matrix
    skips any cell that is not assessed while ``aggregate_ai_score_sync``
    averages every score present — a score on an unassessed row is how the
    card's AI score and the table's AI % came apart. A full run's
    ``insufficient`` row carries no score either: the matrix ignores it,
    so a number there is the same divergence.
    """
    from app.modules.recruitment.assessment_service import get_assessment_matrix
    from app.modules.recruitment.models import AIAnalysisRun

    tenant = demo_world.tenant

    rows = (
        await db.execute(
            select(CandidateVacancy, AIAnalysisRun)
            .join(
                AIAnalysisRun, AIAnalysisRun.candidate_vacancy_id == CandidateVacancy.id
            )
            .where(CandidateVacancy.tenant_id == tenant.id)
        )
    ).all()
    assert rows
    for cv, run in rows:
        data = run.analysis_data or {}
        blind = {spot["competence_id"] for spot in data.get("blind_spots") or []}
        for row in data.get("competence_assessments") or []:
            where = (cv.id, run.mode, row["competence_id"], row["status"])
            if row["status"] != "assessed":
                assert row.get("score") is None, where
            if run.mode == "resume_only" and row["status"] == "not_covered":
                assert row["competence_id"] in blind, where
        assert run.ai_score == cv.ai_score, cv.id

    matrix_ai = {}
    for vacancy_id in {cv.vacancy_id for cv, _ in rows}:
        matrix = await get_assessment_matrix(db, tenant.id, vacancy_id)
        for candidate in matrix["candidates"]:
            matrix_ai[candidate["candidate_vacancy_id"]] = candidate["ai_percent"]
    for cv, _ in rows:
        assert cv.ai_score is not None and matrix_ai[cv.id] is not None, cv.id
        assert matrix_ai[cv.id] == pytest.approx(cv.ai_score * 100, abs=1), (
            cv.id,
            cv.ai_score,
            matrix_ai[cv.id],
        )


@pytest.mark.asyncio
async def test_demo_recruitment_screens_have_no_empty_fields(
    db: AsyncSession, demo_world
):
    """HRP-1353: the fields the recruitment screens print are filled.

    The vacancy Overview, the Questions tab, the candidate card and the
    Analytics time on a stage printed "---" across the demo. Each vacancy
    carries its texts, a hiring manager and its position's specialization
    and grade; each candidacy a question set and the moves that brought it
    to its stage; each candidate a phone, a LinkedIn profile and a note.
    """
    from app.modules.auth.models import User
    from app.modules.recruitment.models import (
        Question,
        QuestionSet,
        VacancyStage,
        vacancy_grades_table,
        vacancy_specializations_table,
    )

    tenant = demo_world.tenant

    vacancies = (
        (await db.execute(select(Vacancy).where(Vacancy.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    # The specialization a vacancy's title belongs to - the Recruitment
    # Lead once inherited the Recruiter's Product Management.
    families = {
        "Backend": "Backend Development",
        "Frontend": "Frontend Development",
        "Designer": "Product Design",
        "Customer Success": "Sales",
        "Recruitment": "People Operations",
    }
    for v in vacancies:
        for text in (v.requirements, v.responsibilities, v.conditions):
            assert text, v.title
        for tasks in (v.tasks_main, v.tasks_additional, v.tasks_kpi):
            assert (tasks or {}).get("text"), v.title
        assert v.hiring_manager_id is not None, v.title
        linked = {}
        for table, column in (
            (vacancy_specializations_table, "specialization_id"),
            (vacancy_grades_table, "grade_id"),
        ):
            rows = (
                await db.execute(
                    select(DictionaryItem.title)
                    .join(table, table.c[column] == DictionaryItem.id)
                    .where(table.c.vacancy_id == v.id)
                )
            ).scalars()
            linked[column] = list(rows)
            assert len(linked[column]) == 1, (v.title, table.name)
        family = next(spec for word, spec in families.items() if word in v.title)
        assert linked["specialization_id"] == [family], v.title
        if v.title == "Recruitment Lead":
            assert linked["grade_id"] == ["Lead"]
        # The hiring manager shares a surname with none of the candidates.
        manager = await db.get(User, v.hiring_manager_id)
        assert manager is not None
        applicants = (
            await db.execute(
                select(Candidate.full_name)
                .join(CandidateVacancy, CandidateVacancy.candidate_id == Candidate.id)
                .where(CandidateVacancy.vacancy_id == v.id)
            )
        ).scalars()
        for name in applicants:
            assert name.split()[-1] != manager.last_name, (v.title, name)

    stages = (
        await db.execute(
            select(VacancyStage.id, VacancyStage.code, VacancyStage.sort_order)
            .where(
                VacancyStage.tenant_id == tenant.id,
                VacancyStage.vacancy_id.is_(None),
            )
            .order_by(VacancyStage.sort_order)
        )
    ).all()
    first_stage = stages[0].id
    sort_of = {str(stage.id): stage.sort_order for stage in stages}
    code_of = {str(stage.id): stage.code for stage in stages}
    sort_of_code = {stage.code: stage.sort_order for stage in stages}
    # The stage each candidate's held interview took place on, off the
    # fixture that seeds the interview.
    held_stage_of = {
        translate(spec["email"]): _held_interview_stage(spec)
        for spec in [*candidates(), *EXTRA_CANDIDATES]
    }
    email_of = dict(
        (
            await db.execute(
                select(Candidate.id, Candidate.email).where(
                    Candidate.tenant_id == tenant.id
                )
            )
        )
        .tuples()
        .all()
    )
    moved_after_interview = tomas_checked = False
    cvs = (
        (
            await db.execute(
                select(CandidateVacancy).where(CandidateVacancy.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    for cv in cvs:
        sets = (
            (
                await db.execute(
                    select(QuestionSet).where(QuestionSet.candidate_vacancy_id == cv.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(sets) == 1, cv.id
        asked = (
            (
                await db.execute(
                    select(Question).where(Question.question_set_id == sets[0].id)
                )
            )
            .scalars()
            .all()
        )
        # The generator's own bounds for a set.
        assert 8 <= len(asked) <= 15, (cv.id, len(asked))
        if cv.stage_id == first_stage:
            assert not cv.status_history, cv.id
        else:
            assert cv.status_history, cv.id
            assert cv.status_history[-1]["to_stage_id"] == str(cv.stage_id)
            assert cv.added_at < datetime.fromisoformat(
                cv.status_history[0]["changed_at"]
            )
        held = [
            i.interview_date
            for i in (
                await db.execute(
                    select(Interview).where(Interview.candidate_vacancy_id == cv.id)
                )
            ).scalars()
            if i.interview_date is not None and i.interview_date < datetime.now(UTC)
        ]
        # Added, and moved up to the interview's stage, before the first
        # interview that already took place; moved past it after it, by
        # yesterday.
        if held:
            assert cv.added_at < min(held), cv.id
            held_on = sort_of_code[held_stage_of[email_of[cv.candidate_id]]]
            for move in cv.status_history:
                changed = datetime.fromisoformat(move["changed_at"])
                if sort_of[move["to_stage_id"]] <= held_on:
                    assert changed < min(held), cv.id
                else:
                    moved_after_interview = True
                    assert min(held) < changed, cv.id
                    assert changed <= datetime.now(UTC) - timedelta(days=1), cv.id
        if email_of[cv.candidate_id] == translate("tomas.becker@example.com"):
            # Screened in Screening, then moved on to the tech interview.
            entered = {
                code_of[move["to_stage_id"]]: datetime.fromisoformat(move["changed_at"])
                for move in cv.status_history
            }
            assert entered["screening"] < min(held) < entered["tech_interview"]
            tomas_checked = True
        assert sets[0].generated_at == cv.added_at, cv.id
    # Elena, on Offer, went through her later rounds after the technical one.
    assert moved_after_interview and tomas_checked

    seeded = (
        (await db.execute(select(Candidate).where(Candidate.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    for c in seeded:
        assert c.phone, c.id
        assert c.linkedin_url.startswith("https://www.linkedin.com/in/"), c.id
        assert c.linkedin_url.endswith("-hrp-demo"), c.id
        assert c.notes and "demo" not in c.notes.lower(), c.id
        # The candidates list's Added date is the earliest candidacy's.
        assert c.created_at == min(cv.added_at for cv in cvs if cv.candidate_id == c.id)


@pytest.mark.asyncio
async def test_demo_seed_passes_leave_hand_added_candidacies_alone(
    db: AsyncSession, tenant, user
):
    """HRP-1353: the stage-history and question-set passes touch only the
    seed's own candidacies, and once.

    The investor tenant (``seed_demo_investor.py``) lives on and keeps the
    candidates its users add by hand; a re-run must not rewrite their
    history, back-date them or hand them a question set, nor give a
    seeded candidacy a second set.
    """
    from app.modules.recruitment.models import QuestionSet, VacancyStage

    await _flag_demo(db, tenant)
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    vacancy = (
        await db.execute(
            select(Vacancy).where(
                Vacancy.tenant_id == tenant.id,
                Vacancy.title == "Senior Backend Engineer — Payments",
            )
        )
    ).scalar_one()
    stage_id = (
        await db.execute(
            select(VacancyStage.id)
            .where(
                VacancyStage.tenant_id == tenant.id,
                VacancyStage.vacancy_id.is_(None),
                VacancyStage.stage_type == "active",
            )
            .order_by(VacancyStage.sort_order.desc())
            .limit(1)
        )
    ).scalar_one()
    added = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
    history = [{"to_stage_id": str(stage_id), "changed_at": added.isoformat()}]
    candidate = Candidate(
        tenant_id=tenant.id,
        full_name="Hand Added",
        email="hand.added@example.com",
        source="manual",
        created_at=added,
    )
    db.add(candidate)
    await db.flush()
    manual = CandidateVacancy(
        tenant_id=tenant.id,
        candidate_id=candidate.id,
        vacancy_id=vacancy.id,
        status="offer",
        stage_id=stage_id,
        attached_by=user.id,
        status_history=history,
        added_at=added,
        created_at=added,
    )
    db.add(manual)
    await db.commit()

    await _seed_stage_history(
        db, tenant.id, owner_user_id=user.id, now=datetime.now(UTC)
    )
    await _seed_question_sets(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    await db.refresh(manual)
    await db.refresh(candidate)
    assert manual.status_history == history
    assert manual.added_at == added
    assert manual.created_at == added
    assert candidate.created_at == added
    sets_per_cv = dict(
        (
            await db.execute(
                select(QuestionSet.candidate_vacancy_id, func.count())
                .where(QuestionSet.tenant_id == tenant.id)
                .group_by(QuestionSet.candidate_vacancy_id)
            )
        )
        .tuples()
        .all()
    )
    assert manual.id not in sets_per_cv
    assert sets_per_cv and set(sets_per_cv.values()) == {1}


def test_every_ladder_cell_requires_a_competence():
    """HRP-1353: a cell without competence links leaves its position's
    matrix unconfigured - the Positions list and the position page warn,
    and the specialization page shows the cell with no competences."""
    linked = {
        (link["grade_key"], link["specialization_key"])
        for link in GRADE_COMPETENCE_LINKS
    }
    for cell in GRADE_SPECIALIZATIONS:
        assert (cell["grade_key"], cell["specialization_key"]) in linked, cell


# --- the shared demo tenant (conftest ``shared_demo``) ---


@pytest.fixture
def empty_clone(monkeypatch):
    """The seed replaced with a counter: these are about who gets which tenant."""
    clones: list[uuid.UUID] = []

    async def fake(db, tenant_id, *, owner_user_id):
        clones.append(tenant_id)
        return {"skipped": False}

    monkeypatch.setattr("app.modules.demo.seed.clone_seed_into_demo_tenant", fake)
    return clones


async def test_readers_of_one_variant_share_a_tenant(shared_demo, empty_clone):
    variant = uuid.uuid4().hex
    first = await shared_demo(variant)
    again = await shared_demo(variant)
    other = await shared_demo(uuid.uuid4().hex)

    assert again.tenant.id == first.tenant.id
    assert again.user_id == first.user_id
    assert other.tenant.id != first.tenant.id
    assert empty_clone == [first.tenant.id, other.tenant.id]


async def test_the_shared_tenant_outlives_a_purge_by_the_clock(
    db: AsyncSession, shared_demo, empty_clone
):
    world = await shared_demo(uuid.uuid4().hex)
    await db.refresh(world.tenant)
    assert world.tenant.is_demo is True
    assert world.tenant.expires_at > datetime.now(UTC) + timedelta(hours=23)


async def test_the_shared_tenant_ignores_the_settings_of_who_asks_first(
    shared_demo, monkeypatch
):
    seen = {}

    async def fake(db, tenant_id, *, owner_user_id):
        seen.update(locale=settings.default_locale, mode=settings.deployment_mode)
        return {"skipped": False}

    monkeypatch.setattr("app.modules.demo.seed.clone_seed_into_demo_tenant", fake)
    monkeypatch.setattr(settings, "default_locale", "de")
    monkeypatch.setattr(settings, "deployment_mode", "saas")
    await shared_demo(uuid.uuid4().hex)

    assert seen == {"locale": "en", "mode": "onprem"}
    assert settings.default_locale == "de"


async def test_a_variant_is_prepared_once(db: AsyncSession, shared_demo, empty_clone):
    variant = uuid.uuid4().hex
    prepared = []

    async def show_grades(world):
        prepared.append(world.tenant.id)
        world.tenant.directory_show_grades = True
        await db.commit()

    first = await shared_demo(variant, show_grades)
    again = await shared_demo(variant, show_grades)

    await db.refresh(again.tenant)
    assert again.tenant.directory_show_grades is True
    assert prepared == [first.tenant.id]


async def test_a_request_on_the_shared_tenant_is_not_a_change(
    db: AsyncSession, shared_demo, empty_clone
):
    """Any authenticated request moves ``last_active_at`` (HRP-1421)."""
    variant = uuid.uuid4().hex
    first = await shared_demo(variant)
    await db.execute(
        update(Tenant)
        .where(Tenant.id == first.tenant.id)
        .values(last_active_at=datetime.now(UTC) + timedelta(minutes=5))
    )
    await db.commit()

    assert (await shared_demo(variant)).tenant.id == first.tenant.id


async def test_a_deleted_shared_tenant_is_cloned_anew(
    db: AsyncSession, shared_demo, empty_clone
):
    """The demo purge tests delete every demo tenant they find."""
    variant = uuid.uuid4().hex
    first_id = (await shared_demo(variant)).tenant.id
    await db.execute(delete(Tenant).where(Tenant.id == first_id))
    await db.commit()

    second = await shared_demo(variant)
    assert second.tenant.id != first_id
    assert empty_clone == [first_id, second.tenant.id]


@pytest.mark.parametrize(
    "what", ["candidates", "employees", "assessments", "tenant", "a row edited"]
)
async def test_a_changed_shared_tenant_fails_the_next_reader_once(
    db: AsyncSession,
    shared_demo,
    empty_clone,
    assessment_types,
    assessment_statuses,
    what: str,
):
    variant = uuid.uuid4().hex

    async def one_employee(world):
        db.add(
            Employee(
                tenant_id=world.tenant.id,
                user_id=world.user_id,
                hire_date=date(2025, 1, 1),
            )
        )
        await db.commit()

    world = await shared_demo(variant, one_employee)
    tenant_id = world.tenant.id
    if what == "candidates":
        db.add(Candidate(tenant_id=tenant_id, full_name="Stray Row"))
    elif what == "employees":
        await db.execute(delete(Employee).where(Employee.tenant_id == tenant_id))
    elif what == "assessments":
        employee_id = await db.scalar(
            select(Employee.id).where(Employee.tenant_id == tenant_id)
        )
        db.add(
            Assessment(
                tenant_id=tenant_id,
                title="Stray",
                employee_id=employee_id,
                type_id=assessment_types["self"].id,
                status_id=assessment_statuses["sent"].id,
                initiator_id=world.user_id,
            )
        )
    elif what == "a row edited":
        employee = await db.scalar(
            select(Employee).where(Employee.tenant_id == tenant_id)
        )
        employee.position_title = "Stray"
    else:
        world.tenant.directory_show_grades = True
    await db.commit()

    column = {"tenant": "directory_show_grades", "a row edited": "employees"}.get(
        what, what
    )
    with pytest.raises(
        pytest.fail.Exception, match=f"was changed: .*'{column}'"
    ) as hit:
        await shared_demo(variant, one_employee)
    assert "test_a_changed_shared_tenant_fails_the_next_reader_once" in str(hit.value)
    assert "OWN" in str(hit.value)

    # One failure, not every reader after it.
    assert (await shared_demo(variant, one_employee)).tenant.id != tenant_id


async def test_a_test_that_changed_the_shared_tenant_fails_itself(
    db: AsyncSession, admin_role, empty_clone
):
    """The last test of a process has nobody after it to notice."""
    variant = uuid.uuid4().hex
    with pytest.raises(pytest.fail.Exception, match="last handed to the writer"):
        async with sharing_demos(db, admin_role, "the writer") as shared:
            world = await shared(variant)
            world.tenant.directory_show_grades = True
            await db.commit()

    async with sharing_demos(db, admin_role, "a reader") as shared:
        assert (await shared(variant)).tenant.id != world.tenant.id
