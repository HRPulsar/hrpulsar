"""HRP-746 / W6 — the demo seed's work containers and competence mapping.

Coverage was the one demo surface that opened on its cold-start screen.
What matters is not that rows exist but that the screen they produce says
something true about the seeded company: agents cover the coordination,
people cover the judgement, and the two unclosed steps are real gaps with
the right label. Anything less and the demo would have been better off
empty.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from app.modules.ai_workforce import service as agents_service
from app.modules.ai_workforce.models import AIAgent
from app.modules.company.subject_areas import SUBJECT_AREAS
from app.modules.competence.models import Competence
from app.modules.demo import seed_i18n
from app.modules.demo.seed import clone_seed_into_demo_tenant
from app.modules.demo.seed_data_company import DIVISIONS
from app.modules.demo.seed_data_work import (
    COMPETENCE_PRIMITIVES,
    DEMO_AGENTS,
    WORK_CONTAINERS,
    preset_breakdown,
)
from app.modules.demo.seed_i18n import localize
from app.modules.primitives import catalog_data
from app.modules.primitives.catalog_data import PRIMITIVES
from app.modules.primitives.models import CompetenceMappingState, CompetencePrimitive
from app.modules.work import coverage as coverage_service
from app.modules.work import service as work_service
from app.modules.work.models import WorkContainer, WorkStep, WorkStepPrimitive
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

_CATALOG_CODES = {p["code"] for p in PRIMITIVES}


def _all_steps():
    """The seeded steps and the onboarding preset (HRP-1208): the preset
    is applied as a breakdown, so it answers to the same rules."""
    for spec in WORK_CONTAINERS:
        yield from spec["steps"]
        yield from spec.get("preset_steps", [])


@pytest.fixture(autouse=True)
def _seed_origin_levels(skill_levels):
    """Same precondition as every other demo-seed module: without the
    origin SkillLevels ``_seed_competences`` raises before we get here."""
    return skill_levels


@pytest.fixture(autouse=True)
def _assessments(assessment_statuses, assessment_types, default_answer_scale):
    """HRP-913: the match names only people whose completed assessments
    confirm the step, so the seed has to lay its assessments down - it
    skips them on a database without the migration-shipped statuses, types
    and default scale, and the demo would then name nobody."""


@pytest.fixture(autouse=True)
async def _catalog(db: AsyncSession):
    """The primitive catalog and the built-in packs are migration-seeded
    platform reference data; the test schema is built from metadata, so
    they have to be laid down by hand. Without them the seeder skips the
    work fixtures whole, which is the branch this module must not hit."""
    await db.execute(catalog_data.seed_insert())
    await db.commit()
    await agents_service.seed_packs(db)


@pytest.fixture(autouse=True)
def _no_mapping_enqueue():
    """Coverage enqueues a mapping run for anything unmapped. These
    fixtures map everything, but the guard keeps a stray competence from
    reaching for Redis in a unit test."""
    with patch.object(
        coverage_service, "_schedule_mapping", new=AsyncMock(return_value=False)
    ):
        yield


async def _seed(db: AsyncSession, tenant, user) -> dict:
    tenant.is_demo = True
    await db.commit()
    result = await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()
    return result


def test_fixture_codes_exist_in_the_catalog():
    """A typo in a code would be silently dropped by the seeder — the
    links are written ``if code in primitives``. Catch it here instead."""
    used = {code for codes in COMPETENCE_PRIMITIVES.values() for code in codes}
    for step in _all_steps():
        used |= set(step["primitives"])
    assert used <= _CATALOG_CODES, sorted(used - _CATALOG_CODES)


@pytest.mark.parametrize("locale", ["en", "de", "ru"])
def test_every_step_names_its_phase_in_every_locale(locale):
    """HRP-1280: the process screen groups the steps by phase - a demo step
    without one would read as a breakdown made before phases, and one the
    catalog misses would stay English beside a translated title."""
    catalog = seed_i18n._load_catalog(locale) if locale != "en" else {}
    if locale != "en" and not catalog:
        pytest.skip(f"no {locale} seed catalog in this build")
    for spec in WORK_CONTAINERS:
        local = localize(spec, locale)
        steps = [*spec["steps"], *spec.get("preset_steps", [])]
        local_steps = [*local["steps"], *local.get("preset_steps", [])]
        for step, local_step in zip(steps, local_steps, strict=True):
            assert step["phase"], step["title"]
            if locale != "en":
                assert step["phase"] in catalog, (locale, step["phase"])
                assert local_step["phase"] == catalog[step["phase"]]


def test_every_step_names_a_known_area_or_none():
    """HRP-1281: the area the breakdown would name - written out on every
    step, None where any department could do it."""
    for step in _all_steps():
        assert "subject_area" in step, step["title"]
        area = step["subject_area"]
        assert area is None or area in SUBJECT_AREAS, step["title"]
    for division in DIVISIONS:
        area = division.get("subject_area")
        assert area is None or area in SUBJECT_AREAS, division["key"]


async def test_the_area_keeps_a_stranger_off_a_demo_step(
    db: AsyncSession, tenant, user
):
    """HRP-1281 on the demo: the areas take someone off a step who was
    offered for it without them - the filter shows."""
    await _seed(db, tenant, user)
    containers = (
        (
            await db.execute(
                select(WorkContainer).where(WorkContainer.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )

    async def offered() -> dict:
        out = {}
        for container in containers:
            report = await coverage_service.compute(
                db, tenant.id, container.id, user_id=user.id
            )
            for row in report["steps"]:
                out[row["step_id"]] = len(row["candidates"])
        return out

    with_areas = await offered()
    await db.execute(
        update(WorkStep)
        .where(WorkStep.tenant_id == tenant.id)
        .values(subject_area=None)
    )
    await db.commit()
    without = await offered()
    assert any(without[step] > n for step, n in with_areas.items())


def test_every_step_is_estimated():
    """A step without both numbers falls out of the shares and the ROI
    panel (``coverage.step_hours``), which is the panel these fixtures
    exist to fill."""
    for step in _all_steps():
        assert step["hours_per_run"] > 0, step["title"]
        assert step["runs_per_year"] >= 1, step["title"]


@pytest.mark.asyncio
async def test_seed_creates_the_containers_and_the_mapping(
    db: AsyncSession, demo_world
):
    tenant = demo_world.tenant
    result = demo_world.seeded

    assert result["work_containers"] == len(WORK_CONTAINERS)
    assert result["mapped_competences"] > 0

    containers = (
        (
            await db.execute(
                select(WorkContainer).where(WorkContainer.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(containers) == len(WORK_CONTAINERS)
    # One initiative among the processes: the demo shows both container
    # types, and a project is where the ``agency`` label comes from.
    assert {c.type for c in containers} == {"process", "initiative"}
    # HRP-810: the demo personas find Coverage in the menu only because the
    # seeded breakdowns are open to the whole company.
    assert {c.visibility for c in containers} == {"company"}

    by_title = {c.title: c for c in containers}
    for spec in WORK_CONTAINERS:
        container = by_title[spec["title"]]
        steps = (
            (
                await db.execute(
                    select(WorkStep)
                    .where(WorkStep.container_id == container.id)
                    .order_by(WorkStep.position)
                )
            )
            .scalars()
            .all()
        )
        assert [s.title for s in steps] == [s["title"] for s in spec["steps"]]
        assert [s.phase for s in steps] == [s["phase"] for s in spec["steps"]]
        assert [s.position for s in steps] == list(range(1, len(spec["steps"]) + 1))
        expected_state = (
            "accepted" if spec["status"] == "active" else "system_suggested"
        )
        assert {s.state for s in steps} == ({expected_state} if steps else set())

    # Every declared code made it to a link row.
    declared = sum(
        len(step["primitives"]) for spec in WORK_CONTAINERS for step in spec["steps"]
    )
    linked = (
        await db.execute(
            select(func.count())
            .select_from(WorkStepPrimitive)
            .where(WorkStepPrimitive.tenant_id == tenant.id)
        )
    ).scalar_one()
    assert linked == declared

    # The mapping is ``reviewed``, not ``ai_suggested``: coverage must not
    # schedule an LLM run the moment a demo visitor opens the page.
    states = (
        (
            await db.execute(
                select(CompetenceMappingState).where(
                    CompetenceMappingState.tenant_id == tenant.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert states
    assert {s.status for s in states} == {"reviewed"}


@pytest.mark.asyncio
async def test_the_seed_stores_the_summary_the_list_reads(db: AsyncSession, demo_world):
    """HRP-862: the list column reads ``coverage_summary``; a seeded
    process nobody has opened yet would otherwise show a dash where the
    demo means to show the figures."""
    tenant = demo_world.tenant

    containers = (
        (
            await db.execute(
                select(WorkContainer).where(WorkContainer.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    not_broken_down = {spec["title"] for spec in WORK_CONTAINERS if not spec["steps"]}
    for container in containers:
        summary = container.coverage_summary
        if container.title in not_broken_down:
            # HRP-1176: no steps, no figures - as after ``/coverage/new``.
            assert summary is None, container.title
            continue
        assert summary is not None, container.title
        assert summary["hours"]["total"] > 0, container.title


async def test_mapping_matches_the_fixture_per_competence(db: AsyncSession, demo_world):
    tenant = demo_world.tenant

    rows = (
        await db.execute(
            select(Competence.title, CompetencePrimitive.primitive_id)
            .join(
                CompetencePrimitive,
                CompetencePrimitive.competence_id == Competence.id,
            )
            .where(CompetencePrimitive.tenant_id == tenant.id)
        )
    ).all()
    assert rows
    # Count rather than codes: the fixture is keyed by competence slug and
    # the DB by title, so the check that survives a title edit is that the
    # tenant got exactly as many links as the fixture declares.
    declared_total = sum(len(codes) for codes in COMPETENCE_PRIMITIVES.values())
    assert len(rows) == declared_total


@pytest.mark.asyncio
async def test_coverage_answers_with_agents_people_and_gaps(
    db: AsyncSession, demo_world
):
    """The whole point of the fixtures: the Coverage tab of the demo has
    an answer of every kind, not a page of "nobody here can do this"."""
    tenant = demo_world.tenant

    containers = (
        (
            await db.execute(
                select(WorkContainer).where(WorkContainer.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    verdicts: set[str] = set()
    gap_labels: set[str] = set()
    named_people: set[str] = set()
    shares_seen = False
    for container in containers:
        report = await coverage_service.compute(
            db, tenant.id, container.id, user_id=demo_world.user_id
        )
        for row in report["steps"]:
            verdicts.add(row["verdict"])
            if row["verdict"] == "gap":
                gap_labels.add(row["gap_label"])
            if row["human"]:
                named_people.add(row["human"]["name"])
        if report.get("shares"):
            shares_seen = True

    assert "agent" in verdicts, "no step falls to an agent type"
    assert "human" in verdicts, "no step falls to a named person"
    assert "gap" in verdicts, "no step is left open"
    # The boundary step of the customer-requests process (B4, showing the
    # customer the fix hands on) carries no cognitive code: out of the match,
    # its hours people's (HRP-1280).
    assert "out_of_scope" in verdicts
    assert named_people, "the human layer named nobody — the mapping is dead"
    # ``hire`` from the legal judgement in the customer-requests process,
    # ``agency`` from the one-off initiative via the §5.1 suggestion.
    assert gap_labels == {"hire", "agency"}
    assert shares_seen, "no container produced percentage shares"


# HRP-870: the demo has to show the benefit. Both processes must put at
# least this share of their yearly hours into "moves to an agent".
MIN_MOVES_SHARE = 30
PROCESS_KEYS = ("customer_requests", "management_reporting")


@pytest.mark.asyncio
async def test_both_processes_move_a_third_of_their_hours_to_an_agent(
    db: AsyncSession, demo_world
):
    """Counted by ``coverage.compute`` on the seeded tenant - the number a
    demo visitor reads off the screen - not re-derived from the fixture."""
    tenant = demo_world.tenant
    title_of = {spec["key"]: spec["title"] for spec in WORK_CONTAINERS}
    assert set(PROCESS_KEYS) < set(title_of), "the agreed pair is gone"

    for key in PROCESS_KEYS:
        container = (
            await db.execute(
                select(WorkContainer).where(
                    WorkContainer.tenant_id == tenant.id,
                    WorkContainer.title == title_of[key],
                )
            )
        ).scalar_one()
        report = await coverage_service.compute(
            db, tenant.id, container.id, user_id=demo_world.user_id
        )
        assert report["shares"] is not None, key
        assert report["shares"]["moves"] >= MIN_MOVES_SHARE, (
            key,
            report["shares"],
        )
        # The same number from the hours the shares are made of: the share
        # must be of the whole estimated work, not of a flattering subset.
        hours = report["hours"]
        assert hours["unestimated"] == 0, key
        assert hours["moves"] * 100 / hours["total"] >= MIN_MOVES_SHARE, key
        # Not a process an agent does alone either: part of it is reviewed
        # and part of it stays with people.
        assert report["shares"]["to_review"] > 0, key
        assert report["shares"]["stays"] > 0, key


@pytest.mark.asyncio
async def test_the_demo_keeps_one_boundary_step_and_one_hire_gap(
    db: AsyncSession, demo_world
):
    """What the module docstring promises: exactly one step out of scope,
    exactly one ``hire`` gap, and the ``agency`` gaps all in the ISO
    project - the internal audit and, since HRP-1278 took the sellers off
    them, the two audit stages."""
    tenant = demo_world.tenant
    containers = (
        (
            await db.execute(
                select(WorkContainer).where(WorkContainer.tenant_id == tenant.id)
            )
        )
        .scalars()
        .all()
    )
    out_of_scope: list[str] = []
    gaps: dict[str, list[str]] = {"hire": [], "agency": []}
    for container in containers:
        report = await coverage_service.compute(
            db, tenant.id, container.id, user_id=demo_world.user_id
        )
        for row in report["steps"]:
            if row["verdict"] == "out_of_scope":
                out_of_scope.append(container.title)
            if row["verdict"] == "gap":
                gaps[row["gap_label"]].append(container.title)

    title_of = {spec["key"]: spec["title"] for spec in WORK_CONTAINERS}
    assert out_of_scope == [title_of["customer_requests"]]
    assert gaps["hire"] == [title_of["customer_requests"]]
    assert gaps["agency"] == [title_of["iso27001"]] * 3


def test_the_unfit_verdicts_name_mapped_competences():
    """A typo in a key would be silently dropped by the seeder - it writes
    ``if key in ctx.competences`` - and a competence with no code of the
    step's could never have been matched to it in the first place."""
    for step in _all_steps():
        for key in step.get("unfit", ()):
            assert key in COMPETENCE_PRIMITIVES, (step["title"], key)
            assert set(COMPETENCE_PRIMITIVES[key]) & set(step["primitives"]), (
                step["title"],
                key,
            )


@pytest.mark.asyncio
async def test_no_seller_checks_the_figures(
    db: AsyncSession, tenant, user, monkeypatch
):
    """HRP-1278 on the demo: a seller's product knowledge checks a
    customer's case, not the month's figures - the reporting checks are
    an agent's with no person behind it, and nothing asks a model."""
    from app.modules.work import fit_service

    # The suite-wide stub answers False whatever happens; this one would
    # report a run, so not being awaited is the proof.
    schedule = AsyncMock(return_value=True)
    monkeypatch.setattr(fit_service, "schedule", schedule)
    await _seed(db, tenant, user)
    title = next(
        s["title"] for s in WORK_CONTAINERS if s["key"] == "management_reporting"
    )
    container = (
        await db.execute(
            select(WorkContainer).where(
                WorkContainer.tenant_id == tenant.id, WorkContainer.title == title
            )
        )
    ).scalar_one()
    report = await coverage_service.compute(
        db, tenant.id, container.id, user_id=user.id
    )
    reconcile = next(
        r for r in report["steps"] if r["title"].startswith("Reconcile the figures")
    )
    assert reconcile["verdict"] == "agent"
    assert reconcile["candidates"] == []
    schedule.assert_not_awaited()
    assert report["mapping_pending"] is False


def test_one_process_is_left_for_the_visitor_to_break_down():
    """HRP-1176: the Coverage start route says "Generate steps", and only a
    described process with no steps shows that button - a broken-down one
    says "Regenerate steps" and asks to confirm the replacement."""
    empty = [spec for spec in WORK_CONTAINERS if not spec["steps"]]
    assert [spec["key"] for spec in empty] == ["customer_onboarding"]
    (spec,) = empty
    assert spec["type"] == "process" and spec["description"].strip()
    # What ``work.service.create_container`` writes before a breakdown.
    assert spec["status"] == "draft" and spec["source"] == "manual"


def test_the_iso_project_follows_its_description():
    """HRP-1193: the steps follow the description, from the boundaries of
    the system to the surveillance audits that keep the certificate."""
    iso = next(spec for spec in WORK_CONTAINERS if spec["key"] == "iso27001")
    assert iso["title"] == "Getting ISO 27001 certified"
    assert iso["type"] == "initiative" and iso["status"] == "draft"
    assert len(iso["steps"]) == 13
    assert iso["steps"][0]["title"] == "Define the boundaries of the security system"
    assert (
        iso["steps"][-1]["title"]
        == "Plan the annual surveillance audits and the renewal"
    )


@pytest.mark.asyncio
async def test_the_seeded_agents_automate_part_of_both_processes(
    db: AsyncSession, demo_world
):
    """HRP-1194: "Already automated" read 0 % - no step had an agent the
    company runs. Seeded ones take part of each process, not all of it: the
    demo shows the benefit and still leaves work on To do."""
    tenant = demo_world.tenant
    agents = (
        (await db.execute(select(AIAgent).where(AIAgent.tenant_id == tenant.id)))
        .scalars()
        .all()
    )
    assert sorted(a.name for a in agents) == sorted(a["name"] for a in DEMO_AGENTS)
    assert all(a.pack_id is not None and a.is_active for a in agents)

    title_of = {spec["key"]: spec["title"] for spec in WORK_CONTAINERS}
    # HRP-1324: the Scheduler is a script - code does its steps.
    scheduler = next(a.id for a in agents if a.category == "code")
    model_bot_waits = False
    for key in PROCESS_KEYS:
        container = (
            await db.execute(
                select(WorkContainer).where(
                    WorkContainer.tenant_id == tenant.id,
                    WorkContainer.title == title_of[key],
                )
            )
        ).scalar_one()
        report = await coverage_service.compute(
            db, tenant.id, container.id, user_id=demo_world.user_id
        )
        hours = report["hours"]
        assert 0 < hours["automated"] < hours["moves"] + hours["to_review"], (
            key,
            hours,
        )
        # The list column reads the summary stored at seed time.
        assert container.coverage_summary["automated_share"] > 0, key
        # A step a seeded model bot covers still waits for its instruction,
        # like every other agent step of the demo (HRP-1201); HRP-1324: one
        # the Scheduler does is code's and waits for none.
        todo = await coverage_service.gaps(db, tenant.id, container.id)
        waiting = {
            g["agent"]["agent_id"] for g in todo if g["kind"] == "not_automated_yet"
        }
        assert None in waiting and scheduler not in waiting, key
        model_bot_waits |= bool(waiting - {None})
        coded = [
            r
            for r in report["steps"]
            if r["agent"] and r["agent"]["agent_id"] == scheduler
        ]
        assert coded and all(r["code_does"] for r in coded), key
    assert model_bot_waits


def test_the_onboarding_preset_answers_its_own_text_only():
    """HRP-1208: the prepared steps go to the seeded description and goal
    in the content language, whatever the spacing - not to an edit, not to
    another language's text, not to another seeded process."""
    spec = next(s for s in WORK_CONTAINERS if s["key"] == "customer_onboarding")
    text = {"description": spec["description"], "goal": spec["goal"]}
    payload = preset_breakdown(text, "en")
    assert payload is not None
    assert [s["title"] for s in payload["steps"]] == [
        s["title"] for s in spec["preset_steps"]
    ]
    spaced = {"description": f"  {spec['description']}\n", "goal": spec["goal"]}
    assert preset_breakdown(spaced, "en") is not None
    edited = {"description": f"{spec['description']} Edited.", "goal": spec["goal"]}
    assert preset_breakdown(edited, "en") is None
    assert preset_breakdown({**text, "goal": "Another goal."}, "en") is None

    local = localize(spec, "de")
    de_text = {"description": local["description"], "goal": local["goal"]}
    de_payload = preset_breakdown(de_text, "de")
    assert de_payload is not None
    assert [s["title"] for s in de_payload["steps"]] == [
        s["title"] for s in local["preset_steps"]
    ]
    assert preset_breakdown(text, "de") is None

    requests = next(s for s in WORK_CONTAINERS if s["key"] == "customer_requests")
    assert (
        preset_breakdown(
            {"description": requests["description"], "goal": requests["goal"]}, "en"
        )
        is None
    )


@pytest.mark.asyncio
async def test_only_the_seeded_onboarding_process_reads_as_the_preset(
    auth_client, db: AsyncSession, tenant, user
):
    """HRP-1313: of the work the seed writes, the onboarding process alone
    answers ``preset_breakdown`` on its own read - the page drops the price
    for it and for no other - and nothing of a company that is not a demo
    sandbox does. Read off the API, as the page reads it."""
    await _seed(db, tenant, user)
    key_of = {spec["title"]: spec["key"] for spec in WORK_CONTAINERS}
    rows = await db.execute(
        select(WorkContainer.id, WorkContainer.title).where(
            WorkContainer.tenant_id == tenant.id
        )
    )
    id_of = {key_of[title]: container_id for container_id, title in rows.tuples()}
    assert set(id_of) == set(key_of.values())

    async def preset_keys() -> set[str]:
        said = {}
        for key, container_id in id_of.items():
            read = await auth_client.get(f"/api/work/containers/{container_id}")
            assert read.status_code == 200, read.text
            said[key] = read.json()["preset_breakdown"]
        # A single read always answers: True or False, never the list's null.
        assert all(isinstance(value, bool) for value in said.values()), said
        return {key for key, value in said.items() if value}

    assert await preset_keys() == {"customer_onboarding"}
    tenant.is_demo = False
    await db.commit()
    assert await preset_keys() == set()


@pytest.mark.asyncio
async def test_reseed_is_a_no_op(db: AsyncSession, tenant, user):
    await _seed(db, tenant, user)
    again = await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    assert again["skipped"] is True
    containers = (
        await db.execute(
            select(func.count())
            .select_from(WorkContainer)
            .where(WorkContainer.tenant_id == tenant.id)
        )
    ).scalar_one()
    assert containers == len(WORK_CONTAINERS)


@pytest.mark.asyncio
async def test_the_applied_onboarding_preset_gives_a_working_coverage(
    db: AsyncSession, tenant, user
):
    """HRP-1208: the steps the demo hands out at once are a breakdown the
    Coverage tab can answer for - shares, agent and person verdicts, one
    ``hire`` gap, nothing unclassified - as on the seeded processes."""
    await _seed(db, tenant, user)
    spec = next(s for s in WORK_CONTAINERS if s["key"] == "customer_onboarding")
    container = (
        await db.execute(
            select(WorkContainer).where(
                WorkContainer.tenant_id == tenant.id,
                WorkContainer.title == spec["title"],
            )
        )
    ).scalar_one()
    sess = await work_service.create_session(db, tenant.id, user.id, container.id)
    sess.status = "ready"
    sess.payload = preset_breakdown(
        {"description": container.description, "goal": container.goal}, "en"
    )
    await db.commit()
    await work_service.apply_session(
        db, tenant.id, sess.id, idempotency_key="demo-preset-apply"
    )

    report = await coverage_service.compute(
        db, tenant.id, container.id, user_id=user.id
    )
    verdicts = {row["verdict"] for row in report["steps"]}
    assert len(report["steps"]) == len(spec["preset_steps"])
    # HRP-1280: the preset's phases land with its steps.
    assert [row["phase"] for row in report["steps"]] == [
        s["phase"] for s in spec["preset_steps"]
    ]
    assert "unclassified" not in verdicts
    assert {"agent", "human", "gap"} <= verdicts, verdicts
    # HRP-1208 REDO: the route's hire step is done on these steps - one of
    # them is a gap a hire need can be opened for, as the guide looks for it.
    gaps = await coverage_service.gaps(
        db, tenant.id, container.id, user_id=user.id, schedule_mapping=False
    )
    no_owner = [g for g in gaps if g["kind"] == "no_owner" and not g["hire_need"]]
    assert [g["gap_label"] for g in no_owner] == ["hire"], gaps
    assert report["shares"] is not None
    assert report["shares"]["moves"] > 0 and report["shares"]["stays"] > 0


@pytest.mark.asyncio
async def test_the_preset_gap_hires_for_what_it_is_about(
    db: AsyncSession, tenant, user
):
    """HRP-1278: the route's hire need is opened on the preset's gap, and
    it names only the competences about that decision - the preset carries
    its "does not fit" verdicts, the demo asks no model for them."""
    from app.modules.recruitment.models import VacancyCompetence
    from app.modules.work.models import WorkStepCompetenceFit
    from app.modules.work.schemas import HireNeedCreate

    await _seed(db, tenant, user)
    spec = next(s for s in WORK_CONTAINERS if s["key"] == "customer_onboarding")
    container = (
        await db.execute(
            select(WorkContainer).where(
                WorkContainer.tenant_id == tenant.id,
                WorkContainer.title == spec["title"],
            )
        )
    ).scalar_one()
    sess = await work_service.create_session(db, tenant.id, user.id, container.id)
    sess.status = "ready"
    sess.payload = preset_breakdown(
        {"description": container.description, "goal": container.goal}, "en"
    )
    await db.commit()
    await work_service.apply_session(
        db, tenant.id, sess.id, idempotency_key="demo-preset-fits"
    )
    gaps = await coverage_service.gaps(
        db, tenant.id, container.id, user_id=user.id, schedule_mapping=False
    )
    (gap,) = [g for g in gaps if g["kind"] == "no_owner"]
    authored = next(s for s in spec["preset_steps"] if s.get("unfit"))
    stored = (
        (
            await db.execute(
                select(WorkStepCompetenceFit).where(
                    WorkStepCompetenceFit.step_id == gap["step_id"]
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(stored) == len(authored["unfit"])
    assert not any(row.fits for row in stored)

    need = await work_service.create_hire_need(
        db,
        tenant.id,
        container.id,
        HireNeedCreate(step_ids=[gap["step_id"]], internal_search_allowed=False),
        user_id=user.id,
    )
    named = set(
        (
            await db.execute(
                select(Competence.title)
                .join(
                    VacancyCompetence, VacancyCompetence.competence_id == Competence.id
                )
                # The demo's own: shared-library rows other tests leave in
                # this database are read by every tenant, a hire need too.
                .where(
                    VacancyCompetence.vacancy_id == need.vacancy_id,
                    Competence.tenant_id == tenant.id,
                )
            )
        )
        .scalars()
        .all()
    )
    assert named == {"Product Knowledge"}, named
