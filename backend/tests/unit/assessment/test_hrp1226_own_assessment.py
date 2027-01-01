"""HRP-1226: the assessee of an assessment somebody else started reads it
and nothing more - whatever their role. Before Done they see no results,
once Done the results alone; the detailed ones and every write stay closed.

``scope.assessment_access`` holds the rule; the routes are walked here
through HTTP, one row of the state table per parameter.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from app.core.errors import AppError
from app.modules.assessment.models import (
    CPA,
    Assessment,
    AssessmentCompetence,
    AssessmentGroup,
    AssessmentParticipant,
    AssessmentResult,
)
from app.modules.assessment.scope import (
    AssessmentFacts,
    AssessmentViewer,
    assessment_access,
)
from app.modules.company.models import Division, Tenant
from app.modules.competence.models import (
    Competence,
    CompetenceGroup,
    Indicator,
    SkillLevel,
)
from app.modules.employee.models import Employee
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.unit.test_assessment_hrp154_detailed_results import _make_scale
from tests.unit.test_exams_section_access import _employee_for
from tests.unit.test_section_gate import _save
from tests.unit.test_work_containers import _user_with_role

STATUSES = ("draft", "sent", "in_progress", "on_review", "done", "cancelled")
WITH_DETAILS = {"on_review", "done", "cancelled"}
GATE = "auth_insufficient_permissions"
OWN = "own_assessment_read_only"
#: Roles that read the section's list: by default, or raised to ``manage``.
READERS = ("admin", "platform_admin", "manager", "hr", "recruiter:manage")
RESPONDENTS = ("employee", "recruiter", "hiring_manager")


async def _person(db, tenant, code, *, card=True):
    user, token = await _user_with_role(db, tenant, code)
    emp = await _employee_for(db, tenant, user) if card else None
    return SimpleNamespace(
        user=user, emp=emp, h={"Authorization": f"Bearer {token}"}, code=code
    )


@pytest_asyncio.fixture
async def world(
    client, auth_client, db, tenant, user, assessment_statuses, assessment_types
):
    """``make()`` puts an assessment with a scored competence into a status;
    ``person()`` signs somebody in, ``"role:level"`` setting the matrix."""
    group = CompetenceGroup(title="G", tenant_id=tenant.id)
    level = SkillLevel(title="Basic", sort_index=1)
    db.add_all([group, level])
    await db.flush()
    comp = Competence(title="Negotiation", group_id=group.id, tenant_id=tenant.id)
    db.add(comp)
    await db.commit()
    admin_headers = {"Authorization": auth_client.headers.pop("Authorization")}

    async def person(spec, *, card=True):
        code, _, lvl = spec.partition(":")
        p = await _person(db, tenant, code, card=card)
        if lvl:
            await _save(
                client, levels={"assessments": {code: lvl}}, headers=admin_headers
            )
        return p

    async def make(emp, status, author, *, score=2.0, participants=(), **extra):
        a = Assessment(
            tenant_id=emp.tenant_id,
            title=f"{status} assessment",
            employee_id=emp.id,
            type_id=assessment_types["360"].id,
            status_id=assessment_statuses[status].id,
            initiator_id=author.id,
            recommendation_payload={
                "grades": [],
                "passing_score": 75,
                "recommended_grade_id": None,
                "recommended_grade_title": None,
                "recommended_grade_passed": False,
            },
            participants=[
                AssessmentParticipant(user_id=emp.user_id, role="self"),
                *(
                    AssessmentParticipant(user_id=u.id, role=role)
                    for u, role in participants
                ),
            ],
            competences=[
                AssessmentCompetence(competence_id=comp.id, skill_level_id=level.id)
            ],
            results=[
                AssessmentResult(competence_id=comp.id, avg_score=score, percent=50)
            ],
            **extra,
        )
        db.add(a)
        await db.commit()
        aid = a.id
        # Every request reads in a fresh session in production.
        db.expunge_all()
        return aid

    return SimpleNamespace(
        client=client,
        db=db,
        tenant=tenant,
        admin=user,
        admin_headers=admin_headers,
        comp=comp.id,
        level=level.id,
        type_id=assessment_types["360"].id,
        person=person,
        make=make,
    )


async def _check(
    world, who, aid, *, results, detailed, manage, draft_visible=True, details_code=None
):
    """One assessment through every read, and one write. ``details_code``:
    what ``/detailed-results`` answers when it is not simply 200 with the
    flag set and 403 without."""
    get = world.client.get
    flags = {
        "can_view_results": results,
        "can_view_detailed_results": detailed,
        "can_manage": manage,
    }

    detail = await get(f"/api/assessments/{aid}", headers=who.h)
    rows = await get(f"/api/assessments/{aid}/results", headers=who.h)
    if draft_visible:
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert {k: body[k] for k in flags} == flags
        assert bool(body["results"]) is results
        assert (body["overall_percent"] is not None) is results
        assert (body["recommendation"] is not None) is results
        assert rows.status_code == 200 and bool(rows.json()) is results

        listed = await get("/api/assessments?limit=100", headers=who.h)
        row = next(i for i in listed.json()["items"] if i["id"] == str(aid))
        assert {k: row[k] for k in flags} == flags
        grouped = await get("/api/assessments-grouped?limit=100", headers=who.h)
        row = next(
            i["assessment"]
            for i in grouped.json()["items"]
            if i["assessment"] and i["assessment"]["id"] == str(aid)
        )
        assert {k: row[k] for k in flags} == flags
    else:
        assert detail.status_code == rows.status_code == 404

    details = await get(f"/api/assessments/{aid}/detailed-results", headers=who.h)
    expected = details_code or (200 if detailed else 403)
    assert details.status_code == expected, details.text
    if expected == 200:
        assert bool(details.json()["competences"]) is detailed
    return await world.client.patch(
        f"/api/assessments/{aid}", json={"title": "Renamed"}, headers=who.h
    )


# --- the rule itself ---


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("author", [True, False])
@pytest.mark.parametrize("level", ["manage", "reads", "respondent"])
@pytest.mark.parametrize("scope", ["all", "inside", "outside"])
def test_the_rule(status, own, author, level, scope):
    me, emp = uuid.uuid4(), uuid.uuid4()
    reads = level != "respondent"
    viewer = AssessmentViewer(
        user_id=me,
        reads=reads,
        manages=level == "manage",
        visible={"all": None, "inside": {emp}, "outside": set()}[scope],
    )
    access = assessment_access(
        viewer,
        AssessmentFacts(
            id=uuid.uuid4(),
            employee_id=emp,
            assessee_user_id=me if own else uuid.uuid4(),
            initiator_id=me if author else uuid.uuid4(),
            status_code=status,
        ),
    )
    in_scope = scope != "outside"
    if own and not (author and reads):
        assert access.restricted
        assert access.results is (status == "done")
        assert not access.detailed_results and not access.manage
    else:
        assert not access.restricted
        assert access.results is reads
        assert access.detailed_results is (
            reads and in_scope and status in WITH_DETAILS
        )
        assert access.manage is (level == "manage" and in_scope)


# --- the table over HTTP ---


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("role", READERS)
async def test_own_started_by_somebody_else_is_read_only(world, role, status):
    me = await world.person(role)
    aid = await world.make(me.emp, status, world.admin)
    done = status == "done"
    write = await _check(world, me, aid, results=done, detailed=False, manage=False)
    # ``hr`` sits at ``view``: the level answers before the rule does.
    code = GATE if role == "hr" else OWN
    assert write.status_code == 403 and write.json()["code"] == code
    again = await world.client.patch(
        f"/api/assessments/{aid}", json={"title": "Renamed"}, headers=me.h
    )
    assert again.status_code == 403
    details = await world.client.get(
        f"/api/assessments/{aid}/detailed-results", headers=me.h
    )
    assert details.status_code == 403 and details.json()["code"] == GATE


@pytest.mark.parametrize("role", READERS)
async def test_own_started_by_oneself_stays_as_it_was(world, role):
    me = await world.person(role)
    for status in STATUSES:
        aid = await world.make(me.emp, status, me.user)
        write = await _check(
            world,
            me,
            aid,
            results=True,
            detailed=status in WITH_DETAILS,
            details_code=200,  # empty before the review, not refused
            manage=role != "hr",
        )
        if role == "hr":
            assert write.status_code == 403
        elif status in ("done", "cancelled"):
            assert write.status_code == 400  # terminal, not the rule
        else:
            assert write.status_code == 200, write.text
            assert write.json()["can_manage"] is True


@pytest.mark.parametrize("role", ["admin", "platform_admin", "hr"])
async def test_somebody_elses_stays_as_it_was(world, role):
    me = await world.person(role)
    other = await world.person("employee")
    for status in STATUSES:
        aid = await world.make(other.emp, status, world.admin)
        write = await _check(
            world,
            me,
            aid,
            results=True,
            detailed=status in WITH_DETAILS,
            details_code=200,  # empty before the review, not refused
            manage=role != "hr",
        )
        expected = (
            403 if role == "hr" else 400 if status in ("done", "cancelled") else 200
        )
        assert write.status_code == expected, write.text


@pytest.mark.parametrize("by_me", [True, False])
@pytest.mark.parametrize("role", RESPONDENTS)
async def test_a_respondent_sees_their_own_once_done(world, role, by_me):
    me = await world.person(role)
    for status in STATUSES:
        aid = await world.make(me.emp, status, me.user if by_me else world.admin)
        write = await _check(
            world,
            me,
            aid,
            results=status == "done",
            detailed=False,
            manage=False,
            draft_visible=status != "draft",
        )
        assert write.status_code == 403 and write.json()["code"] == GATE
        details = await world.client.get(
            f"/api/assessments/{aid}/detailed-results", headers=me.h
        )
        assert details.status_code == 403


@pytest.mark.parametrize("taking_part_as", ["peer", "subordinate", "manager"])
@pytest.mark.parametrize("status", ["on_review", "done", "cancelled"])
async def test_a_colleague_taking_part_never_sees_results(
    world, status, taking_part_as
):
    me = await world.person("employee")
    other = await world.person("employee")
    aid = await world.make(
        other.emp, status, world.admin, participants=[(me.user, taking_part_as)]
    )
    write = await _check(world, me, aid, results=False, detailed=False, manage=False)
    assert write.status_code == 403


@pytest.mark.parametrize("status", ["on_review", "done"])
async def test_a_reader_taking_part_outside_their_subtree(world, status):
    # A manager of nobody: results yes, as before; the detailed ones are
    # the subtree's (404) and so is the write.
    me = await world.person("manager")
    other = await world.person("employee")
    aid = await world.make(
        other.emp, status, world.admin, participants=[(me.user, "manager")]
    )
    detail = await world.client.get(f"/api/assessments/{aid}", headers=me.h)
    body = detail.json()
    assert body["can_view_results"] is True and body["results"]
    assert body["can_view_detailed_results"] is body["can_manage"] is False
    details = await world.client.get(
        f"/api/assessments/{aid}/detailed-results", headers=me.h
    )
    assert details.status_code == 404
    write = await world.client.patch(
        f"/api/assessments/{aid}", json={"title": "x"}, headers=me.h
    )
    assert write.status_code == 403
    assert write.json()["code"] == "outside_division_scope"


@pytest.mark.parametrize("role", ["manager", "recruiter:manage"])
async def test_a_division_head_runs_their_subtree(world, role):
    me = await world.person(role)
    member = await world.person("employee")
    division = Division(tenant_id=world.tenant.id, name="Mine", manager_id=me.emp.id)
    world.db.add(division)
    await world.db.flush()
    row = await world.db.get(Employee, member.emp.id)
    row.division_id = division.id
    await world.db.commit()
    for status in STATUSES:
        aid = await world.make(member.emp, status, world.admin)
        write = await _check(
            world,
            me,
            aid,
            results=True,
            detailed=status in WITH_DETAILS,
            details_code=200,
            manage=True,
        )
        if status in ("done", "cancelled"):
            assert write.status_code == 400
        else:
            assert write.status_code == 200 and write.json()["can_manage"] is True


async def test_a_closed_section_answers_403(world):
    me = await world.person("employee:none")
    aid = await world.make(me.emp, "done", world.admin)
    for path in ("", "/results", "/detailed-results"):
        r = await world.client.get(f"/api/assessments/{aid}{path}", headers=me.h)
        assert r.status_code == 403 and r.json()["code"] == GATE, path
    r = await world.client.patch(
        f"/api/assessments/{aid}", json={"title": "x"}, headers=me.h
    )
    assert r.status_code == 403


async def test_a_foreign_tenant_or_a_missing_row(world):
    other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:6]}")
    world.db.add(other)
    await world.db.commit()
    stranger = await _person(world.db, other, "admin")
    foreign = await world.make(stranger.emp, "on_review", stranger.user)
    unseen_owner = await world.person("employee")
    unseen = await world.make(unseen_owner.emp, "on_review", world.admin)

    admin = await world.person("admin")
    manager = await world.person("manager")
    for who, aid, on_write in (
        (admin, foreign, 404),
        (admin, uuid.uuid4(), 404),
        (manager, foreign, 403),
        (manager, uuid.uuid4(), 403),
        (manager, unseen, 403),
    ):
        for path in ("", "/results", "/detailed-results"):
            r = await world.client.get(f"/api/assessments/{aid}{path}", headers=who.h)
            assert r.status_code == 404, (who.code, path)
        r = await world.client.patch(
            f"/api/assessments/{aid}", json={"title": "x"}, headers=who.h
        )
        assert r.status_code == on_write, who.code


async def test_without_an_employee_card_nothing_is_ones_own(world):
    me = await world.person("admin", card=False)
    other = await world.person("employee")
    aid = await world.make(
        other.emp, "on_review", world.admin, participants=[(me.user, "self")]
    )
    write = await _check(world, me, aid, results=True, detailed=True, manage=True)
    assert write.status_code == 200


async def test_own_goes_by_the_card_not_by_a_self_participant(world):
    # An assessment made through the public API may carry no ``self`` row.
    me = await world.person("admin")
    aid = await world.make(me.emp, "on_review", world.admin)
    for p in await world.db.scalars(
        select(AssessmentParticipant).where(AssessmentParticipant.assessment_id == aid)
    ):
        await world.db.delete(p)
    await world.db.commit()
    world.db.expunge_all()
    write = await _check(world, me, aid, results=False, detailed=False, manage=False)
    assert write.status_code == 403


async def test_a_running_calibration_changes_nothing(world):
    me = await world.person("admin")
    aid = await world.make(
        me.emp, "on_review", world.admin, calibration_in_progress=True
    )
    write = await _check(world, me, aid, results=False, detailed=False, manage=False)
    assert write.status_code == 403


async def test_every_write_under_the_guard_refuses_ones_own(world):
    me = await world.person("admin")
    aid = await world.make(me.emp, "on_review", world.admin)
    missing = str(uuid.uuid4())
    base = f"/api/assessments/{aid}"
    calls = (
        ("post", "/status", {"status_code": "done"}),
        ("patch", "", {"title": "x"}),
        ("post", "/participants", {"user_id": missing, "role": "peer"}),
        ("post", "/competences", {"competences": []}),
        ("put", "/criteria", {"criteria_type": "current_positions"}),
        ("post", "/calibrate", {"results": []}),
        ("post", "/calibration/start", None),
        ("post", "/calibration/save", {"totals": []}),
        ("post", "/calibration/cancel", None),
        ("put", "/scale", {"scale_id": None}),
        ("post", "/external-reviewers", {"name": "E", "email": "e@x.com"}),
        ("get", "/external-reviewers", None),
        ("delete", f"/external-reviewers/{missing}", None),
    )
    for method, path, body in calls:
        r = await world.client.request(method, base + path, json=body, headers=me.h)
        assert r.status_code == 403 and r.json()["code"] == OWN, (method, path, r.text)


async def test_ones_own_questionnaire_stays_open(world):
    # Answering is not a write on the assessment.
    me = await world.person("admin")
    question = Indicator(
        title="Listens",
        weight=1,
        sort_index=0,
        skill_level_id=world.level,
        competence_id=world.comp,
        tenant_id=world.tenant.id,
    )
    world.db.add(question)
    await world.db.commit()
    indicator_id = str(question.id)
    aid = await world.make(me.emp, "sent", world.admin)
    base = f"/api/assessments/{aid}"
    mine = await world.client.get(f"{base}/my-answers", headers=me.h)
    assert mine.status_code == 200, mine.text
    answer = {
        "participant_id": mine.json()["participant_id"],
        "indicator_id": indicator_id,
        "score": 3,
    }
    saved = await world.client.post(f"{base}/answers", json=answer, headers=me.h)
    assert saved.status_code == 201, saved.text
    mine = await world.client.get(f"{base}/my-answers", headers=me.h)
    assert [a["indicator_id"] for a in mine.json()["answers"]] == [indicator_id]


async def test_write_answers_carry_the_callers_flags(world):
    me = await world.person("admin")
    other = await world.person("employee")
    created = await world.client.post(
        "/api/assessments",
        json={"employee_id": str(me.emp.id), "type_code": "self"},
        headers=me.h,
    )
    assert created.status_code == 201, created.text
    aid = await world.make(other.emp, "on_review", world.admin)
    base = f"/api/assessments/{aid}"
    answers = [created]
    for method, path, body in (
        ("post", "/calibration/start", None),
        ("post", "/calibration/save", {"totals": []}),
        ("post", "/calibration/cancel", None),
        ("put", "/scale", {"scale_id": None}),
        ("patch", "", {"title": "x"}),
        ("post", "/status", {"status_code": "cancelled"}),
    ):
        r = await world.client.request(method, base + path, json=body, headers=me.h)
        assert r.status_code == 200, (path, r.text)
        answers.append(r)
    draft = await world.make(other.emp, "draft", world.admin)
    r = await world.client.put(
        f"/api/assessments/{draft}/criteria", json=_criteria(world), headers=me.h
    )
    assert r.status_code == 200, r.text
    answers.append(r)
    for r in answers:
        assert r.json()["can_manage"] is True, r.request.url
        assert r.json()["can_view_results"] is True, r.request.url


def _criteria(world):
    return {
        "criteria_type": "competences",
        "competences": [
            {"competence_id": str(world.comp), "skill_level_id": str(world.level)}
        ],
    }


# --- the author's name ---


@pytest.mark.parametrize(
    ("first", "last", "shown"),
    [
        ("Ann", "Lee", "Ann Lee"),
        ("Ann", "", "Ann"),
        ("", "", None),
        (" ", " ", None),
    ],
)
async def test_the_detail_names_the_author(world, first, last, shown):
    author = await world.person("admin")
    author.user.first_name, author.user.last_name = first, last
    world.db.add(author.user)
    await world.db.commit()
    email = author.user.email
    me = await world.person("employee")
    aid = await world.make(me.emp, "sent", author.user)
    detail = await world.client.get(f"/api/assessments/{aid}", headers=me.h)
    assert detail.json()["initiator_name"] == (shown or email)


# --- a mass assessment ---


@pytest_asyncio.fixture
async def mass(world):
    """Somebody else's run over the caller and a colleague; the caller's
    own row comes first."""
    me = await world.person("admin")
    other = await world.person("employee")
    group = AssessmentGroup(
        tenant_id=world.tenant.id, title="Mass", initiator_id=world.admin.id
    )
    world.db.add(group)
    await world.db.commit()
    gid = group.id

    async def fill(status, **extra):
        mine = await world.make(me.emp, status, world.admin, group_id=gid, **extra)
        theirs = await world.make(other.emp, status, world.admin, group_id=gid, **extra)
        return mine, theirs

    return SimpleNamespace(
        me=me, gid=gid, fill=fill, url=f"/api/assessment-groups/{gid}"
    )


async def test_the_group_flags_each_child(world, mass):
    mine, theirs = await mass.fill("on_review")
    renamed = await world.client.patch(
        mass.url, json={"title": "Renamed"}, headers=mass.me.h
    )
    read = await world.client.get(mass.url, headers=mass.me.h)
    for r in (renamed, read):
        assert r.status_code == 200, r.text
        rows = {a["id"]: a for a in r.json()["assessments"]}
        for key in ("can_manage", "can_view_results", "can_view_detailed_results"):
            assert rows[str(mine)][key] is False
            assert rows[str(theirs)][key] is True


@pytest.mark.parametrize(
    ("status", "target"),
    [("on_review", "done"), ("sent", "cancelled"), ("done", "cancelled")],
)
async def test_the_bulk_status_change_passes_over_ones_own(world, mass, status, target):
    mine, theirs = await mass.fill(status)
    r = await world.client.post(
        f"{mass.url}/status", json={"status_code": target}, headers=mass.me.h
    )
    assert r.status_code == 200, r.text
    body = r.json()
    moved = status != "done"
    assert body["total"] == 2
    assert body["changed"] == int(moved)
    assert body["skipped"] == 2 - int(moved)
    assert body["skipped_reasons"]["own_assessment"] == 1
    assert body["skipped_reasons"]["terminal"] == int(not moved)
    world.db.expunge_all()
    assert (await world.db.get(Assessment, mine)).status.code == status
    assert (await world.db.get(Assessment, theirs)).status.code == (
        target if moved else status
    )


async def _group_levels(world, mass, headers):
    r = await world.client.get(mass.url, headers=headers)
    assert r.status_code == 200, r.text
    return [c["skill_level_id"] for c in r.json()["competences"]]


async def test_the_group_criteria_pass_over_ones_own(world, mass):
    mine, theirs = await mass.fill(
        "draft", passing_score=80, criteria_type="competences"
    )
    second = SkillLevel(title="Advanced", sort_index=2)
    world.db.add(second)
    await world.db.commit()
    level = second.id
    body = _criteria(world)
    body["competences"][0]["skill_level_id"] = str(level)
    r = await world.client.put(f"{mass.url}/criteria", json=body, headers=mass.me.h)
    assert r.status_code == 200, r.text
    # The group shows what was just set, not the row that was passed over.
    assert [c["skill_level_id"] for c in r.json()["competences"]] == [str(level)]
    world.db.expunge_all()
    for aid, passing, skill_level in (
        (mine, 80, world.level),
        (theirs, None, level),
    ):
        assert (await world.db.get(Assessment, aid)).passing_score == passing
        levels = await world.db.scalars(
            select(AssessmentCompetence.skill_level_id).where(
                AssessmentCompetence.assessment_id == aid
            )
        )
        assert list(levels) == [skill_level]
    # Nor does the author get the passed-over row's set back: their dialog
    # opens on it, and saving would undo what was just set.
    assert await _group_levels(world, mass, world.admin_headers) == [str(level)]

    # The author's own save rewrites every child.
    r = await world.client.put(
        f"{mass.url}/criteria", json=_criteria(world), headers=world.admin_headers
    )
    assert r.status_code == 200, r.text
    for headers in (world.admin_headers, mass.me.h):
        assert await _group_levels(world, mass, headers) == [str(world.level)]


async def _put_criteria(world, gid, headers):
    """What the save answers, and whether the group and each child took it.
    The payload says "competences"; every row starts on something else."""
    url = f"/api/assessment-groups/{gid}/criteria"
    r = await world.client.put(url, json=_criteria(world), headers=headers)
    world.db.expunge_all()
    group = await world.db.get(AssessmentGroup, gid)
    rows = await world.db.scalars(select(Assessment).where(Assessment.group_id == gid))
    return (
        r,
        group.criteria_type == "competences",
        {a.id: a.criteria_type == "competences" for a in rows},
    )


async def test_the_group_criteria_are_refused_with_only_ones_own_open(world, mass):
    # The colleague's row is finished, so nothing would hold the competences.
    mine = await world.make(mass.me.emp, "draft", world.admin, group_id=mass.gid)
    other = await world.person("employee")
    done = await world.make(other.emp, "done", world.admin, group_id=mass.gid)
    r, group, rows = await _put_criteria(world, mass.gid, mass.me.h)
    assert (r.status_code, r.json()["code"]) == (403, OWN), r.text
    assert not group
    assert rows == {mine: False, done: False}


async def test_the_group_criteria_with_somebody_elses_open(world, mass):
    mine, theirs = await mass.fill("draft")
    r, group, rows = await _put_criteria(world, mass.gid, mass.me.h)
    assert r.status_code == 200, r.text
    assert group
    assert rows == {mine: False, theirs: True}


@pytest.mark.parametrize("status", ["done", "cancelled", None])
async def test_the_group_criteria_with_nothing_open(world, mass, status):
    if status:
        await mass.fill(status)
    r, group, rows = await _put_criteria(world, mass.gid, mass.me.h)
    assert r.status_code == 200, r.text
    assert group
    assert not any(rows.values())


async def test_the_group_criteria_with_only_ones_own_in_ones_own_run(world):
    me = await world.person("admin")
    group = AssessmentGroup(
        tenant_id=world.tenant.id, title="Mine", initiator_id=me.user.id
    )
    world.db.add(group)
    await world.db.commit()
    gid = group.id
    mine = await world.make(me.emp, "draft", me.user, group_id=gid)
    r, saved, rows = await _put_criteria(world, gid, me.h)
    assert r.status_code == 200, r.text
    assert saved
    assert rows == {mine: True}


async def test_a_row_with_other_criteria_does_not_speak_for_the_group(world, mass):
    # The colleague has no position, so "current positions" gives them no
    # competences; the passed-over row still holds the old set.
    await mass.fill("draft", criteria_type="competences")
    r = await world.client.put(
        f"{mass.url}/criteria",
        json={"criteria_type": "current_positions"},
        headers=mass.me.h,
    )
    assert r.status_code == 200, r.text
    assert await _group_levels(world, mass, world.admin_headers) == []


async def test_a_respondents_group_shows_their_first_row_as_before(world):
    # The assessee and a colleague's peer, criteria written together, a set
    # of one's own for each: the first row stands for the group.
    me = await world.person("employee")
    other = await world.person("employee")
    group = AssessmentGroup(
        tenant_id=world.tenant.id, title="Mass", initiator_id=world.admin.id
    )
    second = SkillLevel(title="Advanced", sort_index=2)
    world.db.add_all([group, second])
    await world.db.commit()
    gid, level = group.id, second.id
    await world.make(me.emp, "sent", world.admin, group_id=gid)
    theirs = await world.make(
        other.emp, "sent", world.admin, group_id=gid, participants=[(me.user, "peer")]
    )
    rows = (await world.db.scalars(select(AssessmentCompetence))).all()
    for row in rows:
        row.created_at = rows[0].created_at
        if row.assessment_id == theirs:
            row.skill_level_id = level
    await world.db.commit()
    world.db.expunge_all()
    r = await world.client.get(f"/api/assessment-groups/{gid}", headers=me.h)
    assert r.status_code == 200, r.text
    assert len(r.json()["assessments"]) == 2
    assert [c["skill_level_id"] for c in r.json()["competences"]] == [str(world.level)]


async def test_the_group_scale_reaches_ones_own_too(world, mass):
    rows = await mass.fill("draft")
    scale_id = (await _make_scale(world.db, world.tenant)).id
    r = await world.client.put(
        f"{mass.url}/scale", json={"scale_id": str(scale_id)}, headers=mass.me.h
    )
    assert r.status_code == 200, r.text
    world.db.expunge_all()
    for aid in rows:
        assert (await world.db.get(Assessment, aid)).scale_id == scale_id


async def test_the_authors_own_row_moves_with_the_rest(world):
    me = await world.person("admin")
    created = await world.client.post(
        "/api/assessment-groups",
        json={"title": "Run", "type_code": "self", "employee_ids": [str(me.emp.id)]},
        headers=me.h,
    )
    assert created.status_code == 201, created.text
    assert created.json()["assessments"][0]["can_manage"] is True
    r = await world.client.post(
        f"/api/assessment-groups/{created.json()['id']}/status",
        json={"status_code": "cancelled"},
        headers=me.h,
    )
    assert r.json()["changed"] == 1
    assert r.json()["skipped_reasons"]["own_assessment"] == 0


async def test_the_group_analytics_keep_ones_own_done_row(world, mass):
    mine, theirs = await mass.fill("done")
    r = await world.client.get(f"{mass.url}/analytics", headers=mass.me.h)
    assert r.status_code == 200, r.text
    assert r.json()["done_count"] == 2


# --- reports over many assessments ---


@pytest.mark.parametrize("by_me", [True, False])
@pytest.mark.parametrize("status", ["on_review", "done", "cancelled"])
async def test_the_cpa_reports_leave_out_ones_own_until_done(world, status, by_me):
    me = await world.person("admin")
    other = await world.person("employee")
    rounds = [
        CPA(
            tenant_id=world.tenant.id,
            title=f"R{i}",
            author_id=world.admin.id,
            type_id=world.type_id,
        )
        for i in (1, 2)
    ]
    world.db.add_all(rounds)
    await world.db.commit()
    first, second = (c.id for c in rounds)
    author = me.user if by_me else world.admin
    await world.make(me.emp, status, author, score=4.0, cpa_id=first)
    await world.make(me.emp, "done", world.admin, score=2.0, cpa_id=first)
    await world.make(other.emp, status, world.admin, score=1.0, cpa_id=first)
    await world.make(me.emp, status, author, score=4.0, cpa_id=second)
    shown = by_me or status == "done"

    r = await world.client.get(f"/api/cpa/{first}/analytics", headers=me.h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_assessments"] == 3
    assert body["completed_assessments"] == (3 if status == "done" else 1)
    scores = sorted(row["avg_score"] for row in body["ranking"])
    assert scores == ([1.0, 2.0, 4.0] if shown else [1.0, 2.0])
    assert ("4" in body["score_distribution"]) is shown

    r = await world.client.get(
        "/api/analytics/cpa-comparison",
        params={"cpa_id_1": str(first), "cpa_id_2": str(second)},
        headers=me.h,
    )
    assert r.status_code == 200, r.text
    rows = {c["employee_id"]: c for c in r.json()["comparisons"]}
    assert rows[str(other.emp.id)]["round_1_score"] == 1.0
    mine = rows[str(me.emp.id)]
    assert mine["round_1_score"] == (3.0 if shown else 2.0)
    assert mine["round_2_score"] == (4.0 if shown else None)


@pytest.mark.parametrize("by_me", [True, False])
@pytest.mark.parametrize("status", ["on_review", "done"])
async def test_the_round_comparison_for_a_respondent(world, status, by_me):
    # Reads analytics, not assessments: authorship lifts nothing for them.
    me = await world.person("recruiter")
    await _save(
        world.client,
        levels={"analytics": {"recruiter": "view"}},
        headers=world.admin_headers,
    )
    cpa = CPA(
        tenant_id=world.tenant.id,
        title="R",
        author_id=world.admin.id,
        type_id=world.type_id,
    )
    world.db.add(cpa)
    await world.db.commit()
    cpa_id = str(cpa.id)
    author = me.user if by_me else world.admin
    await world.make(me.emp, status, author, score=4.0, cpa_id=cpa.id)
    r = await world.client.get(
        "/api/analytics/cpa-comparison",
        params={"cpa_id_1": cpa_id, "cpa_id_2": cpa_id},
        headers=me.h,
    )
    assert r.status_code == 200, r.text
    scores = [c["round_1_score"] for c in r.json()["comparisons"]]
    assert scores == ([4.0] if status == "done" else [])


# --- the plan the model drafts from the results ---


@pytest.fixture
def drafted(monkeypatch):
    from app.modules.ai import service as ai_service

    async def _draft(*_args, **_kwargs):
        return [{"title": "Practise"}]

    monkeypatch.setattr(ai_service, "suggest_pdp", _draft)


async def _suggest(world, who, aid):
    return await world.client.post(
        "/api/ai/suggest-pdp?sync=true", json={"assessment_id": str(aid)}, headers=who.h
    )


@pytest.mark.parametrize("by_me", [True, False])
@pytest.mark.parametrize("status", STATUSES)
async def test_a_plan_is_drafted_only_from_results_one_may_see(
    world, drafted, status, by_me
):
    me = await world.person("admin")
    aid = await world.make(me.emp, status, me.user if by_me else world.admin)
    r = await _suggest(world, me, aid)
    allowed = by_me or status == "done"
    assert r.status_code == (200 if allowed else 403), r.text
    if not allowed:
        assert r.json()["code"] == GATE


@pytest.fixture
def spending(monkeypatch):
    """Every way a draft costs something, recorded."""
    from app.core import billing_hooks
    from app.modules.ai import llm_client
    from app.modules.ai.tasks import suggest_pdp_task

    spent = []

    def _record(name, result=None):
        async def _call(*_args, **_kwargs):
            spent.append(name)
            return result

        return _call

    def _enqueue(*_args, **_kwargs):
        spent.append("task")
        return SimpleNamespace(id="t")

    monkeypatch.setattr(llm_client, "generate_json", _record("model", [{}]))
    monkeypatch.setattr(billing_hooks, "consume_action", _record("credits"))
    monkeypatch.setattr(suggest_pdp_task, "apply_async", _enqueue)
    return spent


async def _foreign_assessment(world):
    other = Tenant(name="Other", slug=f"other-{uuid.uuid4().hex[:6]}")
    world.db.add(other)
    await world.db.commit()
    stranger = await _person(world.db, other, "admin")
    return await world.make(stranger.emp, "done", stranger.user)


@pytest.mark.parametrize("sync", ["true", "false"])
async def test_a_plan_is_not_drafted_from_a_foreign_tenant(world, spending, sync):
    me = await world.person("admin")
    url = f"/api/ai/suggest-pdp?sync={sync}"
    for aid in (await _foreign_assessment(world), uuid.uuid4()):
        r = await world.client.post(url, json={"assessment_id": str(aid)}, headers=me.h)
        assert r.status_code == 404, r.text
        assert r.json()["code"] == "assessment_not_found"
    assert spending == []
    # The same call on the tenant's own assessment does go through.
    own = await world.make(me.emp, "done", world.admin)
    r = await world.client.post(url, json={"assessment_id": str(own)}, headers=me.h)
    assert r.status_code == (200 if sync == "true" else 202), r.text
    assert ("model" if sync == "true" else "task") in spending


async def test_the_draft_itself_reads_the_tenants_results_only(
    world, spending, monkeypatch
):
    """Past the route: the service and the background task."""
    from app.modules.ai import service as ai_service
    from app.modules.ai import tasks as ai_tasks

    foreign = await _foreign_assessment(world)
    tenant_id = world.tenant.id
    with pytest.raises(AppError) as refused:
        await ai_service.suggest_pdp(world.db, tenant_id, None, foreign)
    assert refused.value.code == "no_assessment_results_found"

    runs = []
    monkeypatch.setattr(ai_tasks, "_run_with_async_session", runs.append)

    async def _dispatch(*_args):
        return None, None

    monkeypatch.setattr(ai_tasks, "_load_dispatch", _dispatch)
    ai_tasks.suggest_pdp_task.run(str(tenant_id), None, str(foreign))
    with pytest.raises(AppError) as refused:
        await runs[0](async_sessionmaker(world.db.bind, expire_on_commit=False))
    assert refused.value.code == "no_assessment_results_found"
    assert spending == []


@pytest.mark.parametrize(
    ("assessments", "own", "status", "allowed"),
    [
        ("view", False, "done", False),
        ("view", True, "on_review", False),
        ("view", True, "done", True),
        ("none", True, "done", False),
    ],
)
async def test_running_plans_is_not_reading_assessments(
    world, drafted, assessments, own, status, allowed
):
    # ``manage`` on development, no reading of the assessments section, a
    # division of their own: the subtree alone used to be enough.
    me = await world.person("recruiter")
    member = await world.person("employee")
    await _save(
        world.client,
        levels={
            "development": {"recruiter": "manage"},
            "assessments": {"recruiter": assessments},
        },
        headers=world.admin_headers,
    )
    division = Division(tenant_id=world.tenant.id, name="Mine", manager_id=me.emp.id)
    world.db.add(division)
    await world.db.flush()
    (await world.db.get(Employee, member.emp.id)).division_id = division.id
    await world.db.commit()
    aid = await world.make((me if own else member).emp, status, world.admin)
    r = await _suggest(world, me, aid)
    assert r.status_code == (200 if allowed else 403), r.text


# --- nobody forgets who is asking ---


APP = Path(__file__).resolve().parents[3] / "app"
#: Where the functions that answer for a caller live.
VIEWED = ("modules/assessment/service.py", "modules/analytics/service.py")
#: Calls made on nobody's behalf, as ``"file::enclosing function -> callee"``.
#: There are none: without a viewer the results come out in full, so an entry
#: here has to say why no person ever sees that answer.
INTERNAL: set[str] = set()


def _functions(tree):
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    ]


def _imported(tree) -> set[str]:
    """Everything a file imports, by its full dotted name."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


def _calls_without_a_viewer(sources: dict[str, str]) -> set[str]:
    """Calls to a function that takes ``viewer``, made without the caller's."""
    trees = {path: ast.parse(text) for path, text in sources.items()}
    takes = {
        path: {
            f.name: [a.arg for a in f.args.posonlyargs + f.args.args]
            for f in _functions(trees[path])
            if any(
                a.arg == "viewer"
                for a in f.args.posonlyargs + f.args.args + f.args.kwonlyargs
            )
        }
        for path in VIEWED
    }
    found = set()
    for path, tree in trees.items():
        # Same package, or an import of it; "service" alone names a dozen.
        imported = _imported(tree)
        names: dict[str, list[str]] = {}
        for home, functions in takes.items():
            package = home.removesuffix("/service.py")
            dotted = "app." + package.replace("/", ".")
            if path.startswith(package + "/") or any(
                name == dotted or f"{name}.".startswith(f"{dotted}.service.")
                for name in imported
            ):
                names |= functions
        for f in _functions(tree):
            for call in ast.walk(f):
                if not isinstance(call, ast.Call):
                    continue
                callee = getattr(call.func, "attr", getattr(call.func, "id", None))
                if callee not in names:
                    continue
                passed = [k.value for k in call.keywords if k.arg == "viewer"]
                if "viewer" in names[callee]:
                    at = names[callee].index("viewer")
                    passed += call.args[at : at + 1]
                if not passed or (
                    isinstance(passed[0], ast.Constant) and passed[0].value is None
                ):
                    found.add(f"{path}::{f.name} -> {callee}")
    return found


def test_every_call_says_who_is_asking():
    sources = {str(p.relative_to(APP)): p.read_text() for p in APP.rglob("*.py")}
    # Absent from the public tree, where there is nothing to add.
    ee = APP.parent / "ee"
    sources |= {f"ee/{p.relative_to(ee)}": p.read_text() for p in ee.rglob("*.py")}
    assert _calls_without_a_viewer(sources) == INTERNAL

    # And the check does see a caller that was dropped.
    router = "modules/assessment/router.py"
    sources[router] = sources[router].replace("viewer=viewer", "viewer=None", 1)
    assert _calls_without_a_viewer(sources) == {
        f"{router}::create_assessment -> create_assessment"
    }


@pytest.mark.parametrize(
    ("statement", "call"),
    [
        ("from app.modules.assessment import service", "service."),
        ("from app.modules.assessment import pdp_service, service", "service."),
        ("from app.modules.assessment import (\n    service as s,\n)", "s."),
        ("from app.modules.assessment.service import create_assessment", ""),
        ("from app.modules import assessment", "assessment.service."),
        ("import app.modules.assessment.service as s", "s."),
    ],
)
@pytest.mark.parametrize("path", ["modules/other/service.py", "ee/other.py"])
def test_the_check_sees_every_way_to_import(path, statement, call):
    sources = {home: (APP / home).read_text() for home in VIEWED}
    sources[path] = f"{statement}\n\ndef f(db):\n    {call}create_assessment(db)\n"
    assert _calls_without_a_viewer(sources) == {f"{path}::f -> create_assessment"}


def test_every_route_with_an_assessment_in_the_answer_knows_the_caller():
    """The route's half: whatever answers with an assessment or its results
    resolves ``assessment_viewer``, so there is a caller to pass on."""
    from app.main import app
    from app.modules.assessment import schemas

    flagged = {
        schemas.AssessmentRead,
        schemas.AssessmentDetail,
        schemas.AssessmentList,
        schemas.AssessmentGroupDetail,
        schemas.GroupedAssessmentList,
        list[schemas.AssessmentResultRead],
    }
    routes = [r for r in app.routes if getattr(r, "response_model", None) in flagged]
    assert len(routes) >= 15
    for route in routes:
        # ``calibrate`` answers with rows, not flags; its write guard asks
        # the same viewer.
        names = {d.call.__name__ for d in route.dependant.dependencies if d.call}
        assert names & {"assessment_viewer", "assessment_scope"}, route.path
