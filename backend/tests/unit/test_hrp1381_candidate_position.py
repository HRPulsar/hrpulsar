"""HRP-1381 — the position and the experience of a candidate in the lists.

The "Current position" field of the card wins over the resume, and an edit
of the resume moves only the fields it changed. Each test is a row of the
state table of the ticket.
"""

import uuid

import pytest
from app.modules.recruitment import service
from app.modules.recruitment.candidate_service import candidate_position
from app.modules.recruitment.models import Candidate, CandidateFile
from app.modules.recruitment.schemas import (
    BatchFinalizeFile,
    BatchFinalizeRequest,
    CandidateCanonicalPatch,
    CandidateVacancyCreate,
    VacancyCreate,
)
from sqlalchemy import select

# What the parser stores: the top-level position repeats the newest role.
RESUME = {
    "current_position": "Engineer",
    "years_of_experience": 9,
    "location": "Berlin",
    "contacts": {"linkedin": "https://li/ada"},
    "experience": [{"position": "Engineer"}, {"position": "Junior"}],
    "skills": ["Python"],
}
# The same resume as the editor sends it back: one section replaced.
SKILLS_EDITED = {**RESUME, "skills": ["Python", "SQL"]}
ROLE_EDITED = {**RESUME, "experience": [{"position": "CTO"}, *RESUME["experience"]]}
FROM_RESUME = {
    "current_position": "Engineer",
    "years_of_experience": 9,
    "location": "Berlin",
    "linkedin_url": "https://li/ada",
}


async def _listed(db, tenant, user, **columns) -> tuple[Candidate, uuid.UUID]:
    await service.seed_default_recruitment_stages(db, tenant.id)
    await db.commit()
    vacancy = await service.create_vacancy(
        db, tenant.id, user.id, VacancyCreate(title="V")
    )
    candidate = Candidate(tenant_id=tenant.id, full_name="Ada", **columns)
    db.add(candidate)
    await db.flush()
    await service.attach_candidate(
        db,
        tenant.id,
        user.id,
        CandidateVacancyCreate(candidate_id=candidate.id, vacancy_id=vacancy["id"]),
    )
    await db.commit()
    return candidate, vacancy["id"]


async def _row(db, tenant, vacancy_id) -> tuple[str | None, int | None]:
    items, _total = await service.list_vacancy_candidates_enriched(
        db, tenant.id, vacancy_id
    )
    return items[0]["last_position"], items[0]["years_of_experience"]


async def _patch(db, tenant, candidate, **fields) -> dict:
    return await service.patch_candidate(
        db, tenant.id, candidate.id, CandidateCanonicalPatch(**fields)
    )


@pytest.mark.parametrize(
    ("column", "resume", "shown"),
    [
        ("Lead", RESUME, "Lead"),
        (None, RESUME, "Engineer"),
        # The editor does not touch the top-level key: the list comes first.
        (None, ROLE_EDITED, "CTO"),
        (None, {"experience": [{"title": "Legacy title"}]}, "Legacy title"),
        (None, {"experience": [{"role": "Legacy role"}]}, "Legacy role"),
        (None, {"current_position": "Only top level"}, "Only top level"),
        (None, None, None),
        # A candidate from before the wave: the parser wrote its top-level
        # position to the column, and it differs from the newest role.
        ("Staff Engineer @ Klarna", RESUME, "Staff Engineer @ Klarna"),
        # Erased on request.
        (None, {"redacted": True}, None),
    ],
)
def test_position_order(column, resume, shown):
    assert (
        candidate_position(
            Candidate(current_position=column, parsed_resume_jsonb=resume)
        )
        == shown
    )


async def test_the_field_wins_in_the_vacancy_list(db, tenant, user):
    candidate, vacancy_id = await _listed(
        db, tenant, user, parsed_resume_jsonb=RESUME, **FROM_RESUME
    )
    assert await _row(db, tenant, vacancy_id) == ("Engineer", 9)
    await _patch(db, tenant, candidate, current_position="Lead", years_of_experience=4)
    assert await _row(db, tenant, vacancy_id) == ("Lead", 4)


async def test_a_corrected_field_survives_an_edit_of_the_skills(db, tenant, user):
    candidate, vacancy_id = await _listed(
        db, tenant, user, parsed_resume_jsonb=RESUME, **FROM_RESUME
    )
    corrected = {
        "current_position": "Lead",
        "years_of_experience": 0,
        "location": "Paris",
        "linkedin_url": "https://li/other",
    }
    await _patch(db, tenant, candidate, **corrected)
    card = await _patch(db, tenant, candidate, parsed_resume_jsonb=SKILLS_EDITED)
    # The 0 is a value, not an empty column.
    assert {k: card[k] for k in corrected} == corrected
    assert await _row(db, tenant, vacancy_id) == ("Lead", 0)


@pytest.mark.parametrize("field", ["Lead", "Engineer"], ids=["corrected", "untouched"])
async def test_a_new_last_role_in_the_resume_replaces_the_field(
    db, tenant, user, field
):
    candidate, vacancy_id = await _listed(
        db,
        tenant,
        user,
        parsed_resume_jsonb=RESUME,
        **{**FROM_RESUME, "current_position": field, "years_of_experience": 4},
    )
    await _patch(db, tenant, candidate, parsed_resume_jsonb=ROLE_EDITED)
    # The years did not change in the resume: the corrected ones stay.
    assert await _row(db, tenant, vacancy_id) == ("CTO", 4)


async def test_removing_the_whole_experience_keeps_the_column(db, tenant, user):
    candidate, vacancy_id = await _listed(
        db,
        tenant,
        user,
        parsed_resume_jsonb=RESUME,
        **{**FROM_RESUME, "current_position": "Lead"},
    )
    await _patch(
        db, tenant, candidate, parsed_resume_jsonb={**RESUME, "experience": []}
    )
    assert await _row(db, tenant, vacancy_id) == ("Lead", 9)


async def test_resume_parsed_after_a_manual_add(db, tenant, user):
    """The parse task writes the resume and leaves the columns empty."""
    candidate, vacancy_id = await _listed(db, tenant, user, parsed_resume_jsonb=RESUME)
    assert await _row(db, tenant, vacancy_id) == ("Engineer", None)
    # The first edit of the resume fills every empty column from it.
    card = await _patch(db, tenant, candidate, parsed_resume_jsonb=SKILLS_EDITED)
    assert {k: card[k] for k in FROM_RESUME} == FROM_RESUME


async def test_an_empty_column_is_filled_with_what_the_list_shows(db, tenant, user):
    """The top-level key of the resume is stale after the experience was
    edited: filling the column from it would bring the old role back."""
    candidate, vacancy_id = await _listed(
        db, tenant, user, parsed_resume_jsonb=ROLE_EDITED
    )
    assert (await _row(db, tenant, vacancy_id))[0] == "CTO"
    await _patch(
        db, tenant, candidate, parsed_resume_jsonb={**ROLE_EDITED, "skills": ["SQL"]}
    )
    assert (await _row(db, tenant, vacancy_id))[0] == "CTO"


@pytest.mark.parametrize(
    "head",
    [{"position": "Engineer "}, {"position": None, "role": "Engineer"}],
    ids=["trailing space", "role only"],
)
async def test_a_tidied_up_role_is_not_a_new_one(db, tenant, user, head):
    """Saving the experience block trims every entry and fills its aliases."""
    candidate, _vacancy_id = await _listed(
        db,
        tenant,
        user,
        parsed_resume_jsonb={"experience": [head]},
        current_position="Lead",
    )
    saved = {"position": "Engineer", "role": "Engineer", "title": "Engineer"}
    card = await _patch(
        db, tenant, candidate, parsed_resume_jsonb={"experience": [saved]}
    )
    assert card["current_position"] == "Lead"


async def test_a_new_job_with_the_same_title_keeps_the_corrected_field(
    db, tenant, user
):
    candidate, vacancy_id = await _listed(
        db,
        tenant,
        user,
        parsed_resume_jsonb=RESUME,
        **{**FROM_RESUME, "current_position": "Lead"},
    )
    newer = {"position": "Engineer", "company": "New Corp"}
    await _patch(
        db,
        tenant,
        candidate,
        parsed_resume_jsonb={**RESUME, "experience": [newer, *RESUME["experience"]]},
    )
    assert (await _row(db, tenant, vacancy_id))[0] == "Lead"


async def test_changed_years_location_and_linkedin_are_applied(db, tenant, user):
    candidate, _vacancy_id = await _listed(
        db, tenant, user, parsed_resume_jsonb=RESUME, **FROM_RESUME
    )
    card = await _patch(
        db,
        tenant,
        candidate,
        parsed_resume_jsonb={
            **RESUME,
            "years_of_experience": 11,
            "location": "Rome",
            "contacts": {"linkedin": "https://li/new"},
        },
    )
    assert card["years_of_experience"] == 11
    assert card["location"] == "Rome"
    assert card["linkedin_url"] == "https://li/new"
    assert card["current_position"] == "Engineer"


async def test_a_field_sent_with_the_resume_wins(db, tenant, user):
    candidate, _vacancy_id = await _listed(
        db, tenant, user, parsed_resume_jsonb=RESUME, **FROM_RESUME
    )
    card = await _patch(
        db,
        tenant,
        candidate,
        parsed_resume_jsonb=ROLE_EDITED,
        current_position="Lead",
    )
    assert card["current_position"] == "Lead"


async def test_a_legacy_key_renamed_by_the_card_is_not_an_edit(db, tenant, user):
    """The card reads ``role`` as ``position`` and sends that back."""
    candidate, _vacancy_id = await _listed(
        db,
        tenant,
        user,
        parsed_resume_jsonb={"experience": [{"role": "Engineer"}]},
        current_position="Lead",
    )
    card = await _patch(
        db,
        tenant,
        candidate,
        parsed_resume_jsonb={
            "experience": [{"role": "Engineer", "position": "Engineer"}],
            "skills": ["SQL"],
        },
    )
    assert card["current_position"] == "Lead"


@pytest.mark.parametrize("years", [-5, 81, 1.5])
async def test_years_out_of_range_are_refused(auth_client, db, tenant, user, years):
    candidate, _vacancy_id = await _listed(db, tenant, user)
    response = await auth_client.patch(
        f"/api/recruitment/candidates/{candidate.id}",
        json={"years_of_experience": years},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("newest", "expected"),
    [
        ({"position": "CTO", "title": "Boss"}, "CTO"),
        ({"position": "  ", "title": " CTO "}, "CTO"),
        ({"position": None, "company": "ACME"}, "Engineer"),
        (None, "Engineer"),
    ],
)
async def test_an_import_takes_the_newest_role_first(
    db, tenant, user, newest, expected
):
    """The parser disagrees with itself: two equal resumes, one imported before
    the upgrade and one after it, show the same position."""
    vacancy = await service.create_vacancy(
        db, tenant.id, user.id, VacancyCreate(title="V")
    )
    resume = {
        "first_name": "Ada",
        "last_name": "K",
        "current_position": "Engineer",
        "experience": [newest] if newest else [],
    }
    file = CandidateFile(
        tenant_id=tenant.id,
        original_filename="cv.pdf",
        mime_type="application/pdf",
        file_size=1,
        parse_status="completed",
        parsed_data=resume,
    )
    db.add(file)
    await db.commit()
    await service.finalize_candidates_from_parsed(
        db,
        tenant.id,
        user.id,
        vacancy["id"],
        BatchFinalizeRequest(files=[BatchFinalizeFile(file_id=file.id)]),
    )
    candidate = await db.scalar(
        select(Candidate).where(Candidate.tenant_id == tenant.id)
    )
    assert candidate.current_position == expected
    assert (await _row(db, tenant, vacancy["id"]))[0] == expected


async def test_an_emptied_experience_does_not_bring_the_parsers_position_back(
    db, tenant, user
):
    candidate, _vacancy_id = await _listed(
        db,
        tenant,
        user,
        parsed_resume_jsonb={**ROLE_EDITED},
        current_position="CTO",
    )
    card = await _patch(
        db, tenant, candidate, parsed_resume_jsonb={**ROLE_EDITED, "experience": []}
    )
    assert card["current_position"] == "CTO"
