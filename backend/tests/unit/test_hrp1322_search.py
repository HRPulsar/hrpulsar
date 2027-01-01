"""HRP-1322: one search over vacancies, resumes and transcripts.

``GET /recruitment/search`` finds vacancies by title, position and
division and people by name, resume text and interview transcripts - and
only what the caller's own lists show: the tenant, the list scope with the
HRP-971 fence, live vacancies, candidates and interviews that are neither
archived nor erased.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.models import Person
from app.modules.company.models import Division, Tenant
from app.modules.position.models import Position
from app.modules.recruitment import gdpr_service, search_service
from app.modules.recruitment.gdpr_service import REDACTED_TEXT
from app.modules.recruitment.models import (
    Candidate,
    CandidateVacancy,
    InterviewSegment,
    Vacancy,
)
from app.modules.recruitment.search_service import _snippet
from sqlalchemy import select, text, update

from tests.unit.test_hrp971_own_candidacy_scope import (
    seat,  # noqa: F401 - a fixture
)
from tests.unit.test_hrp1322_decisions import _funnel, _interview, _resume_file
from tests.unit.test_recruitment_manager_scope import (
    _headers,
    _user,
    hiring,  # noqa: F401 - a fixture
)

EMPTY = {
    "vacancies": [],
    "vacancies_truncated": False,
    "people": [],
    "people_truncated": False,
}


async def _search(client, q, headers=None) -> dict:
    resp = await client.get("/api/recruitment/search", params={"q": q}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _names(found: dict) -> set[str]:
    return {p["candidate_name"] for p in found["people"]}


async def _person(db, tenant, vacancy, name, **candidate) -> tuple:
    cand = Candidate(tenant_id=tenant.id, full_name=name, **candidate)
    db.add(cand)
    await db.flush()
    cv = CandidateVacancy(
        tenant_id=tenant.id, candidate_id=cand.id, vacancy_id=vacancy.id
    )
    db.add(cv)
    await db.commit()
    return cand, cv


# ---------------------------------------------------------------------------
# What is found
# ---------------------------------------------------------------------------


async def test_a_vacancy_is_found_by_title_position_and_division(
    auth_client, db, tenant, user
):
    position = Position(tenant_id=tenant.id, title="Backend Developer")
    division = Division(tenant_id=tenant.id, name="Platform Core")
    db.add_all([position, division])
    await db.flush()
    db.add_all(
        [
            Vacancy(
                tenant_id=tenant.id,
                title="Golang Developer",
                owner_id=user.id,
                status="open",
            ),
            Vacancy(
                tenant_id=tenant.id,
                title="Role A",
                owner_id=user.id,
                position_id=position.id,
            ),
            Vacancy(
                tenant_id=tenant.id,
                title="Role B",
                owner_id=user.id,
                division_id=division.id,
            ),
        ]
    )
    await db.commit()

    by_title = (await _search(auth_client, "golang"))["vacancies"]
    assert [(v["title"], v["status"]) for v in by_title] == [
        ("Golang Developer", "open")
    ]
    by_position = (await _search(auth_client, "backend dev"))["vacancies"]
    assert [(v["title"], v["position_title"]) for v in by_position] == [
        ("Role A", "Backend Developer")
    ]
    by_division = (await _search(auth_client, "platform"))["vacancies"]
    assert [(v["title"], v["division_name"]) for v in by_division] == [
        ("Role B", "Platform Core")
    ]


async def test_a_person_is_found_by_name_resume_and_transcript_with_a_snippet(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    await _resume_file(
        db,
        tenant,
        fx["bare"],
        "Four years of Go at a marketplace. "
        + "Filler. " * 40
        + "Prometheus and Jaeger in production.",
    )
    await db.execute(
        update(Candidate)
        .where(Candidate.id == fx["filed"].id)
        .values(
            parsed_resume_jsonb={
                "experience": [{"position": "Product analyst", "company": "Cohortly"}]
            }
        )
    )
    await _interview(
        db,
        tenant,
        fx["scored_cv"],
        transcript="We built an internal API in Python and FastAPI.",
    )
    await _interview(
        db,
        tenant,
        fx["scored_cv"],
        segment="Mostly manually. We added logs when something broke.",
    )

    by_name = (await _search(auth_client, "filed per"))["people"]
    assert [(p["candidate_name"], p["source"], p["snippet"]) for p in by_name] == [
        ("filed person", "name", None)
    ]
    # A name match opens in the person's vacancy too.
    assert by_name[0]["vacancy_id"] == str(fx["vacancy"].id)
    assert by_name[0]["vacancy_title"] == fx["vacancy"].title

    (by_file,) = (await _search(auth_client, "jaeger"))["people"]
    assert (by_file["candidate_name"], by_file["source"]) == ("bare person", "resume")
    # A window around the match, not the whole text.
    assert "Prometheus and Jaeger in production." in by_file["snippet"]
    assert by_file["snippet"].startswith("…") and len(by_file["snippet"]) < 200

    (by_parsed,) = (await _search(auth_client, "cohortly"))["people"]
    assert (by_parsed["candidate_name"], by_parsed["source"]) == (
        "filed person",
        "resume",
    )
    assert "Cohortly" in by_parsed["snippet"]
    # Values are searched, keys are not: every payload has "experience".
    assert (await _search(auth_client, "experience"))["people"] == []

    (by_transcript,) = (await _search(auth_client, "fastapi"))["people"]
    assert (by_transcript["candidate_name"], by_transcript["source"]) == (
        "scored person",
        "transcript",
    )
    assert by_transcript["snippet"] == "We built an internal API in Python and FastAPI."
    assert by_transcript["vacancy_id"] == str(fx["vacancy"].id)
    (by_segment,) = (await _search(auth_client, "added logs"))["people"]
    assert (by_segment["candidate_name"], by_segment["source"]) == (
        "scored person",
        "transcript",
    )


async def test_a_phrase_is_found_across_a_line_break_or_a_run_of_spaces(
    auth_client, db, tenant, user
):
    """Text taken out of a PDF breaks lines where the page did."""
    fx = await _funnel(db, tenant, user)
    await _resume_file(db, tenant, fx["bare"], "2019-2024\nSenior\nDeveloper\nat Acme")
    await db.execute(
        update(Candidate)
        .where(Candidate.id == fx["filed"].id)
        .values(parsed_resume_jsonb={"summary": "Author of a Kubernetes\toperator"})
    )
    await _interview(
        db,
        tenant,
        fx["scored_cv"],
        transcript="The text is double    spaced here.",
        segment="Terraform\r\n  modules for the platform.",
    )

    assert _names(await _search(auth_client, "senior developer")) == {"bare person"}
    assert _names(await _search(auth_client, "double spaced")) == {"scored person"}
    assert _names(await _search(auth_client, "kubernetes operator")) == {"filed person"}
    assert _names(await _search(auth_client, "terraform modules")) == {"scored person"}
    # The no-break and thin spaces a PDF puts between words are spaces too.
    spaced, _ = await _person(db, tenant, fx["vacancy"], "Spaced Out")
    await _resume_file(
        db, tenant, spaced, "Staff\xa0Engineer, then Head\u202fof\u2009Platform"
    )
    assert _names(await _search(auth_client, "staff engineer")) == {"Spaced Out"}
    assert _names(await _search(auth_client, "head of platform")) == {"Spaced Out"}
    # The snippet is the readable text, one space between the words.
    (hit,) = (await _search(auth_client, "senior developer"))["people"]
    assert hit["snippet"] == "2019-2024 Senior Developer at Acme"


async def test_a_quote_or_a_backslash_in_the_query_meets_the_character_itself(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    await db.execute(
        update(Candidate)
        .where(Candidate.id == fx["filed"].id)
        .values(
            parsed_resume_jsonb={
                "summary": 'Ran the "team lead" forum; kept scripts in C:\\tools\\ci.'
            }
        )
    )
    await db.commit()
    assert _names(await _search(auth_client, '"team lead"')) == {"filed person"}
    assert _names(await _search(auth_client, "C:\\tools")) == {"filed person"}


async def test_the_query_is_literal_and_cleaned_before_its_length_is_judged(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    await _resume_file(db, tenant, fx["bare"], "Cut latency by 100% on a_b tests")
    await _resume_file(db, tenant, fx["filed"], "Cut latency by 1000 on axb tests")

    assert _names(await _search(auth_client, "100%")) == {"bare person"}
    assert _names(await _search(auth_client, "a_b")) == {"bare person"}
    # ``%`` and ``_`` alone match themselves, not everything.
    assert _names(await _search(auth_client, "%%")) == set()
    assert _names(await _search(auth_client, "__")) == set()
    # A NUL byte is dropped, not handed to Postgres.
    assert _names(await _search(auth_client, "laten\x00cy by 100%")) == {"bare person"}

    # One length rule, applied to the query as it is matched: a lone
    # character is too short with or without spaces around it.
    for short in ("a", " a", "a ", "   ", "\x00a"):
        refused = await auth_client.get("/api/recruitment/search", params={"q": short})
        assert refused.status_code == 422, short
        assert refused.json() == {
            "code": "search_query_too_short",
            "detail": "Type at least 2 characters to search.",
        }
    # Not hex digits: the fixtures put a random hex suffix into their titles.
    assert (await _search(auth_client, " zq ")) == EMPTY
    # And a ceiling: the field stops at 200 characters, so does the API.
    assert (await _search(auth_client, "x" * 200)) == EMPTY
    too_long = await auth_client.get("/api/recruitment/search", params={"q": "x" * 201})
    assert too_long.status_code == 422


# ---------------------------------------------------------------------------
# How much is returned
# ---------------------------------------------------------------------------


async def test_a_person_is_one_result_however_many_times_they_match(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    interview = await _interview(db, tenant, fx["scored_cv"], transcript="quorum talk")
    db.add_all(
        InterviewSegment(
            tenant_id=tenant.id,
            interview_id=interview.id,
            speaker="candidate",
            start_sec=n,
            end_sec=n + 1,
            text=f"quorum point {n:02d}",
        )
        for n in range(30)
    )
    await db.commit()
    await _resume_file(db, tenant, fx["scored"], "quorum in the resume as well")

    found = await _search(auth_client, "quorum")
    assert [p["candidate_name"] for p in found["people"]] == ["scored person"]
    assert found["people_truncated"] is False


async def test_a_page_of_namesakes_does_not_push_out_what_the_texts_say(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    # One person says "raft" in a resume; twenty-five are merely called Raft.
    await _resume_file(db, tenant, fx["bare"], "Implemented Raft consensus in Go")
    for n in range(25):
        await _person(db, tenant, fx["vacancy"], f"Raft Namesake {n:02d}")

    found = await _search(auth_client, "raft")
    assert len(found["people"]) == search_service.SEARCH_LIMIT
    assert found["people_truncated"] is True
    first = found["people"][0]
    assert (first["candidate_name"], first["source"]) == ("bare person", "resume")
    assert {p["source"] for p in found["people"][1:]} == {"name"}
    # A narrower query is whole again.
    narrow = await _search(auth_client, "raft namesake 0")
    assert (len(narrow["people"]), narrow["people_truncated"]) == (10, False)


async def test_the_vacancy_group_says_when_it_was_cut(auth_client, db, tenant, user):
    db.add_all(
        Vacancy(tenant_id=tenant.id, title=f"Zeta role {n:02d}", owner_id=user.id)
        for n in range(search_service.SEARCH_LIMIT + 1)
    )
    await db.commit()
    found = await _search(auth_client, "zeta role")
    assert len(found["vacancies"]) == search_service.SEARCH_LIMIT
    assert (found["vacancies_truncated"], found["people_truncated"]) == (True, False)
    assert (await _search(auth_client, "zeta role 1"))["vacancies_truncated"] is False


async def test_a_search_that_takes_too_long_is_refused(
    auth_client, db, tenant, user, monkeypatch
):
    fx = await _funnel(db, tenant, user)

    async def slow(db, *_args):
        await db.execute(text("SELECT pg_sleep(0.5)"))
        return EMPTY

    before = (await db.execute(text("SHOW statement_timeout"))).scalar()
    assert before != f"{search_service.STATEMENT_TIMEOUT_MS // 1000}s"
    monkeypatch.setattr(search_service, "STATEMENT_TIMEOUT_MS", 50)
    monkeypatch.setattr(search_service, "_search", slow)
    refused = await auth_client.get("/api/recruitment/search", params={"q": "golang"})
    assert refused.status_code == 503, refused.text
    assert refused.json() == {
        "code": "search_timed_out",
        "detail": "The search took too long. Narrow the query and try again.",
    }
    # The connection is usable again, with its own timeout back.
    monkeypatch.undo()
    assert _names(await _search(auth_client, "filed person")) == {"filed person"}
    assert (await db.execute(text("SHOW statement_timeout"))).scalar() == before
    assert fx["vacancy"].id is not None


# ---------------------------------------------------------------------------
# What is not searched
# ---------------------------------------------------------------------------


async def test_another_workspace_is_never_searched(auth_client, db, tenant, user):
    other = Tenant(name="Other Corp", slug=f"other-{uuid.uuid4().hex[:8]}")
    db.add(other)
    await db.flush()
    vacancy = Vacancy(tenant_id=other.id, title="Zebra Keeper")
    db.add(vacancy)
    await db.flush()
    cand, cv = await _person(
        db,
        other,
        vacancy,
        "Zebra Person",
        parsed_resume_jsonb={"summary": "zebra care"},
    )
    await _resume_file(db, other, cand, "zebra handling")
    await _interview(db, other, cv, transcript="zebra talk", segment="zebra segment")

    assert await _search(auth_client, "zebra") == EMPTY


async def test_nothing_is_found_through_an_archived_vacancy(
    client,
    db,
    tenant,
    hiring,  # noqa: F811
):
    """Archived vacancies are out of the list, so they are out of the
    search: not the vacancy, not what was said in its interviews, and no
    result opens in one."""
    await _resume_file(db, tenant, hiring["mine_candidate"], "erlang in the resume")
    await _interview(
        db, tenant, hiring["mine_cv"], transcript="erlang in the interview"
    )
    await db.execute(
        update(Vacancy)
        .where(Vacancy.id == hiring["mine_vacancy"].id)
        .values(archived_at=datetime.now(UTC))
    )
    await db.commit()
    manager, recruiter = _headers(hiring["mgr_user"]), _headers(hiring["rec_user"])

    # The division head reaches people through their vacancies: none left.
    assert await _search(client, "erlang", manager) == EMPTY
    assert await _search(client, "mine candidate", manager) == EMPTY
    assert (await _search(client, "mine role", recruiter))["vacancies"] == []
    # Whoever sees all of hiring still finds the person by resume - they
    # are in the Candidates list - but not the interview, and the result
    # opens the candidate page on its own, not inside the archived vacancy.
    (hit,) = (await _search(client, "erlang", recruiter))["people"]
    assert (hit["source"], hit["vacancy_id"], hit["vacancy_title"]) == (
        "resume",
        None,
        None,
    )
    assert "interview" not in hit["snippet"]

    # A second, live application: that is where the person opens.
    db.add(
        CandidateVacancy(
            tenant_id=tenant.id,
            candidate_id=hiring["mine_candidate"].id,
            vacancy_id=hiring["theirs_vacancy"].id,
        )
    )
    await db.commit()
    (hit,) = (await _search(client, "erlang", recruiter))["people"]
    assert hit["vacancy_id"] == str(hiring["theirs_vacancy"].id)


async def test_archived_and_erased_things_are_not_searched(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    now = datetime.now(UTC)
    # An archived candidate, by any route.
    await _resume_file(db, tenant, fx["bare"], "haskell compiler work")
    await db.execute(
        update(Candidate)
        .where(Candidate.id == fx["bare"].id)
        .values(archived_at=now, full_name="Gone Person")
    )
    # An archived interview of a live candidate.
    await _interview(
        db,
        tenant,
        fx["filed_cv"],
        transcript="haskell in the interview",
        segment="haskell segment",
        archived_at=now,
    )
    # An archived vacancy.
    db.add(
        Vacancy(
            tenant_id=tenant.id,
            title="Haskell Engineer",
            owner_id=user.id,
            archived_at=now,
        )
    )
    await db.commit()

    assert await _search(auth_client, "haskell") == EMPTY
    assert _names(await _search(auth_client, "gone person")) == set()


async def test_an_erased_candidate_is_not_found_by_anything(
    auth_client, db, tenant, user
):
    """Through the real erasure: it leaves the row, named "redacted", with
    its texts replaced by the erasure's own words."""
    fx = await _funnel(db, tenant, user)
    await _resume_file(db, tenant, fx["scored"], "ocaml compiler work")
    await _interview(
        db, tenant, fx["scored_cv"], transcript="ocaml talk", segment="ocaml segment"
    )
    assert _names(await _search(auth_client, "ocaml")) == {"scored person"}

    await gdpr_service.gdpr_erase(db, tenant.id, user.id, fx["scored"].id)

    erased = await db.get(Candidate, fx["scored"].id, populate_existing=True)
    assert erased.full_name == "redacted"
    segments = (
        await db.execute(
            select(InterviewSegment.text).where(InterviewSegment.text != "")
        )
    ).scalars()
    assert REDACTED_TEXT in set(segments)
    # Not by what they wrote or said, not by the name the erasure gave
    # them, not by the word it put in place of their texts.
    for query in ("ocaml", "redacted", "scored person"):
        assert await _search(auth_client, query) == EMPTY, query


async def test_texts_the_retention_emptied_are_not_searched(
    auth_client, db, tenant, user
):
    """The nightly retention empties an old interview and resume and leaves
    the candidate: found by name, by nothing the texts said, and not by
    the word that took their place."""
    from datetime import timedelta

    from app.modules.recruitment.models import (
        CandidateFile,
        Interview,
        RecruitmentRetentionConfig,
    )

    fx = await _funnel(db, tenant, user)
    await _resume_file(db, tenant, fx["scored"], "ocaml compiler work")
    interview = await _interview(
        db, tenant, fx["scored_cv"], transcript="ocaml talk", segment="ocaml segment"
    )
    old = datetime.now(UTC) - timedelta(days=40)
    await db.execute(
        update(Interview).where(Interview.id == interview.id).values(created_at=old)
    )
    await db.execute(
        update(CandidateFile)
        .where(CandidateFile.candidate_id == fx["scored"].id)
        .values(created_at=old)
    )
    db.add(
        RecruitmentRetentionConfig(
            tenant_id=tenant.id,
            interviews_days=30,
            resumes_days=30,
            consents_days=30,
            reports_days=30,
        )
    )
    await db.commit()
    assert _names(await _search(auth_client, "ocaml")) == {"scored person"}

    await gdpr_service.apply_retention(db)

    emptied = await db.get(Interview, interview.id, populate_existing=True)
    assert emptied.transcript == REDACTED_TEXT
    segments = await db.execute(
        select(InterviewSegment.text).where(
            InterviewSegment.interview_id == interview.id
        )
    )
    assert set(segments.scalars()) == {REDACTED_TEXT}
    for query in ("ocaml", "redacted", "[redacted]"):
        assert await _search(auth_client, query) == EMPTY, query
    (hit,) = (await _search(auth_client, "scored person"))["people"]
    assert (hit["source"], hit["snippet"]) == ("name", None)


async def test_a_snippet_is_redacted_like_the_transcript_it_comes_from(
    auth_client, db, tenant, user
):
    """A transcript stored before redaction on write still reaches the
    reader redacted - the snippet is cut after the same filter, and a query
    for the number itself finds nothing."""
    fx = await _funnel(db, tenant, user)
    await _interview(
        db,
        tenant,
        fx["scored_cv"],
        transcript="My card is 4111 1111 1111 1111 and I know Rust.",
    )

    (hit,) = (await _search(auth_client, "rust"))["people"]
    assert hit["snippet"] == "My card is [REDACTED:credit_card] and I know Rust."
    assert (await _search(auth_client, "4111 1111"))["people"] == []


async def test_a_redaction_label_is_not_a_match(auth_client, db, tenant, user):
    """ "inn", "ssn", "iban" are also what the redaction writes in place of
    a number - a reader looking for the word is not looking for the label."""
    assert _snippet("Tax number [REDACTED:inn] on file.", "inn") is None
    assert _snippet(f"Before {REDACTED_TEXT} after.", "redacted") is None
    assert (
        _snippet("Number [REDACTED:inn]; we met at an inn nearby.", "inn")
        == "Number [REDACTED:inn]; we met at an inn nearby."
    )

    fx = await _funnel(db, tenant, user)
    await _interview(
        db, tenant, fx["scored_cv"], transcript="My tax number is [REDACTED:inn]."
    )
    await _interview(
        db,
        tenant,
        fx["filed_cv"],
        transcript="SSN [REDACTED:ssn]; we stayed at an inn.",
    )
    found = await _search(auth_client, "inn")
    assert [(p["candidate_name"], p["snippet"]) for p in found["people"]] == [
        ("filed person", "SSN [REDACTED:ssn]; we stayed at an inn.")
    ]
    assert (await _search(auth_client, "ssn"))["people"][0]["snippet"].startswith(
        "SSN "
    )


async def test_a_match_inside_a_label_takes_no_place_among_the_results(
    auth_client, db, tenant, user
):
    """Twenty-one transcripts say "passport" only as the label on a removed
    number, one resume says the word. The labels are not matched at all,
    so they cannot fill the group ahead of it and mark it cut."""
    fx = await _funnel(db, tenant, user)
    await _resume_file(db, tenant, fx["bare"], "Renewed my passport to relocate")
    for n in range(search_service.SEARCH_LIMIT + 1):
        _, cv = await _person(db, tenant, fx["vacancy"], f"Label Holder {n:02d}")
        await _interview(
            db, tenant, cv, transcript="Series and number: [REDACTED:passport]."
        )

    found = await _search(auth_client, "passport")
    assert [(p["candidate_name"], p["source"]) for p in found["people"]] == [
        ("bare person", "resume")
    ]
    assert found["people_truncated"] is False
    # A piece of a label, or a query that reaches into one, is not a match.
    for query in ("REDACTED:pass", "number: [red", "port]."):
        assert (await _search(auth_client, query))["people"] == [], query
    # The words around a label are text like any other: the twenty newest.
    around = await _search(auth_client, "series and number")
    assert _names(around) == {f"Label Holder {n:02d}" for n in range(1, 21)}
    assert around["people_truncated"] is True


async def test_a_candidate_without_a_name_of_their_own_shows_the_persons(
    auth_client, db, tenant, user
):
    fx = await _funnel(db, tenant, user)
    person = Person(first_name="Ann", last_name="Leeward")
    db.add(person)
    await db.flush()
    await _person(db, tenant, fx["vacancy"], "", person_id=person.id)
    (hit,) = (await _search(auth_client, "leeward"))["people"]
    assert hit["candidate_name"] == "Ann Leeward"


# ---------------------------------------------------------------------------
# Who finds what
# ---------------------------------------------------------------------------


async def test_a_division_head_finds_only_what_their_lists_show(
    client,
    db,
    tenant,
    hiring,  # noqa: F811
):
    for key in ("mine", "theirs"):
        candidate = hiring[f"{key}_candidate"]
        await _resume_file(db, tenant, candidate, f"kubernetes operator for {key}")
        await db.execute(
            update(Candidate)
            .where(Candidate.id == candidate.id)
            .values(parsed_resume_jsonb={"skills": [f"clickhouse of {key}"]})
        )
        await _interview(
            db,
            tenant,
            hiring[f"{key}_cv"],
            transcript=f"terraform modules of {key}",
            segment=f"ansible roles of {key}",
        )

    manager, recruiter = _headers(hiring["mgr_user"]), _headers(hiring["rec_user"])
    for query in ("candidate", "kubernetes", "clickhouse", "terraform", "ansible"):
        assert _names(await _search(client, query, manager)) == {"mine candidate"}, (
            query
        )
        assert _names(await _search(client, query, recruiter)) == {
            "mine candidate",
            "theirs candidate",
        }, query
    assert {
        v["id"] for v in (await _search(client, " role ", manager))["vacancies"]
    } == {str(hiring["mine_vacancy"].id)}
    assert len((await _search(client, " role ", recruiter))["vacancies"]) == 2

    # Someone on both vacancies is found through the manager's own, and
    # opens there - never in the neighbouring division's.
    db.add(
        CandidateVacancy(
            tenant_id=tenant.id,
            candidate_id=hiring["theirs_candidate"].id,
            vacancy_id=hiring["mine_vacancy"].id,
        )
    )
    await db.commit()
    shared = {
        p["candidate_name"]: p
        for p in (await _search(client, "candidate", manager))["people"]
    }
    assert shared["theirs candidate"]["vacancy_id"] == str(hiring["mine_vacancy"].id)
    # Their interview on the other vacancy stays out of reach.
    assert _names(await _search(client, "terraform", manager)) == {"mine candidate"}


async def test_a_hiring_manager_with_no_division_finds_the_vacancies_naming_them(
    client,
    db,
    tenant,
    hiring,  # noqa: F811
):
    named = await _user(db, tenant, "hiring_manager")
    await db.execute(
        update(Vacancy)
        .where(Vacancy.id == hiring["theirs_vacancy"].id)
        .values(hiring_manager_id=named.id)
    )
    await db.commit()
    for key in ("mine", "theirs"):
        await _interview(
            db, tenant, hiring[f"{key}_cv"], transcript=f"grafana boards of {key}"
        )

    h = _headers(named)
    assert _names(await _search(client, "grafana", h)) == {"theirs candidate"}
    assert _names(await _search(client, "candidate", h)) == {"theirs candidate"}
    assert [v["id"] for v in (await _search(client, "role", h))["vacancies"]] == [
        str(hiring["theirs_vacancy"].id)
    ]


async def test_the_fence_hides_ones_own_candidacy_and_the_vacancy_it_is_on(
    client,
    db,
    tenant,
    seat,  # noqa: F811
):
    await db.execute(
        update(Candidate)
        .where(Candidate.id == seat["own"].id)
        .values(full_name="Deputy Themself")
    )
    await db.execute(
        update(Candidate)
        .where(Candidate.id == seat["rival"].id)
        .values(full_name="Rival Applicant")
    )
    await db.commit()
    await _resume_file(db, tenant, seat["own"], "postgres tuning by the deputy")
    await _interview(
        db, tenant, seat["own_cv"], transcript="postgres talk of the deputy"
    )
    await _interview(
        db, tenant, seat["rival_cv"], transcript="postgres talk for the seat"
    )
    await _interview(
        db, tenant, seat["other_cv"], transcript="postgres talk for the analyst role"
    )

    deputy, head = _headers(seat["deputy"]), _headers(seat["head"])
    found = await _search(client, "postgres", deputy)
    # Not themselves, and of the rival only the candidacy they may read.
    assert [(p["candidate_name"], p["vacancy_id"]) for p in found["people"]] == [
        ("Rival Applicant", str(seat["other"].id))
    ]
    assert "analyst role" in found["people"][0]["snippet"]
    assert _names(await _search(client, "themself", deputy)) == set()
    assert (await _search(client, "head of mine", deputy))["vacancies"] == []
    # The head, who is no candidate there, finds all of it.
    assert _names(await _search(client, "postgres", head)) == {
        "Deputy Themself",
        "Rival Applicant",
    }
    assert len((await _search(client, "head of mine", head))["vacancies"]) == 1


def test_the_frontend_asks_the_search_route():
    """The URL the search field calls is the router's, with its limits."""
    from app.main import app

    component = (
        Path(__file__).resolve().parents[3]
        / "frontend/src/components/recruitment/recruitment-search.tsx"
    )
    if not component.exists():
        pytest.skip("frontend tree not present")
    source = component.read_text()
    assert "/api/recruitment/search" in {getattr(r, "path", "") for r in app.routes}
    assert "`/recruitment/search?q=${" in source
    assert f"MIN_QUERY_LENGTH = {search_service.MIN_QUERY_LENGTH}" in source
    assert f"MAX_QUERY_LENGTH = {search_service.MAX_QUERY_LENGTH}" in source
