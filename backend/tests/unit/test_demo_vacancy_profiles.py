"""HRP-1003: every demo vacancy opens on a full competency profile.

The "Competences and indicators" block of a demo vacancy was half empty:
every competence sat under "Other → General", all of them "Desirable",
with no "why it matters", no indicators and no interview questions. A
demo vacancy now carries the profile a real one gets from the AI
generator, and this guard keeps it that way down to the leaf (checklist
item 22): grouped by subject, critical / important / desirable on every
vacancy, and each competence with its reasons, three indicators and
three questions answered good / acceptable / weak — in every locale.
"""

from __future__ import annotations

import pytest
from app.modules.demo.seed_data import VACANCIES
from app.modules.demo.seed_data_recruitment_extras import EXTRA_VACANCIES
from app.modules.demo.seed_i18n import localize
from app.modules.recruitment.schemas import CompetenceItem

ALL = VACANCIES + EXTRA_VACANCIES
FALLBACK_BUCKETS = {"Other", "General"}


def assert_profile_is_full(vacancy: dict) -> None:
    comps = vacancy["profile"]["competences"]
    assert comps, vacancy["title"]
    assert {c["criticality"] for c in comps} == {"critical", "important", "desirable"}
    for c in comps:
        where = f"{vacancy['title']} / {c['name']}"
        CompetenceItem.model_validate(c)
        assert c["group"] and c["subgroup"], where
        assert {c["group"], c["subgroup"]}.isdisjoint(FALLBACK_BUCKETS), where
        assert c["group"] != c["subgroup"], where
        assert c["why_important"].strip() and c["how_manifests"].strip(), where
        assert len(c["indicators"]) >= 3 and all(i.strip() for i in c["indicators"])
        assert len(c["questions"]) >= 3, where
        for question in c["questions"]:
            for field in ("text", "good_answer", "acceptable_answer", "poor_answer"):
                assert question[field].strip(), f"{where}: {field}"
        first = c["questions"][0]
        assert c["indicator_question"] == first["text"], where
        assert c["good_answer"] == first["good_answer"], where


@pytest.mark.parametrize("locale", ["en", "de"])
@pytest.mark.parametrize("vacancy", ALL, ids=lambda v: v["key"])
def test_every_demo_vacancy_has_a_full_profile(vacancy: dict, locale: str):
    assert_profile_is_full(localize(vacancy, locale))


def test_the_ids_the_seeded_analyses_score_stay():
    """The headline vacancy's interview analyses score these slugs."""
    ids = {c["id"] for c in ALL[0]["profile"]["competences"]}
    assert {
        "python-advanced",
        "distributed-systems",
        "postgres-advanced",
        "system-design",
        "ownership",
        "mentorship",
    } <= ids


@pytest.mark.asyncio
async def test_the_seeded_vacancies_store_the_full_profile(
    db, tenant, user, skill_levels
):
    """The leaf the page renders: the stored VacancyProfile rows."""
    from app.modules.demo.seed import clone_seed_into_demo_tenant
    from app.modules.recruitment.models import Vacancy, VacancyProfile
    from sqlalchemy import select

    tenant.is_demo = True
    await db.commit()
    await clone_seed_into_demo_tenant(db, tenant.id, owner_user_id=user.id)
    await db.commit()

    rows = (
        await db.execute(
            select(Vacancy.title, VacancyProfile.profile_data)
            .join(VacancyProfile, VacancyProfile.vacancy_id == Vacancy.id)
            .where(Vacancy.tenant_id == tenant.id)
        )
    ).all()
    assert len(rows) >= len(ALL)
    for title, profile in rows:
        assert_profile_is_full({"title": title, "profile": profile})


# HRP-1003 review: a competence on the profile with no row in a seeded
# candidate analysis shows up unscored in the candidate's breakdown — the
# demo has to carry a verdict on every one (checklist item 22), even if
# the verdict is "the source does not cover it", with the reason.
def _seeded_analyses() -> list[tuple[str, str, list[dict]]]:
    from app.modules.demo.seed_data import (
        ELENA_INTERVIEW_ANALYSIS,
        PRIYA_RESUME_ANALYSIS,
        TOMAS_INTERVIEW_ANALYSIS,
        candidates,
    )
    from app.modules.demo.seed_data_recruitment_extras import EXTRA_CANDIDATES

    out = [
        (spec["email"], spec["vacancy_key"], spec["competence_notes"])
        for spec in candidates() + EXTRA_CANDIDATES
        if spec.get("competence_notes") is not None
    ]
    for name, payload in (
        ("elena", ELENA_INTERVIEW_ANALYSIS),
        ("tomas", TOMAS_INTERVIEW_ANALYSIS),
        ("priya", PRIYA_RESUME_ANALYSIS),
    ):
        out.append((name, "senior-backend", payload["competence_assessments"]))
    return out


@pytest.mark.parametrize(
    "who, vacancy_key, notes",
    _seeded_analyses(),
    ids=lambda x: x if isinstance(x, str) else "",
)
def test_every_seeded_analysis_has_a_verdict_per_profile_competence(
    who: str, vacancy_key: str, notes: list[dict]
):
    profile = {
        c["id"]
        for v in ALL
        if v["key"] == vacancy_key
        for c in v["profile"]["competences"]
    }
    ids = [n["competence_id"] for n in notes]
    assert set(ids) == profile, (
        f"{who}: missing {profile - set(ids)}, extra {set(ids) - profile}"
    )
    for n in notes:
        if n["status"] == "not_covered":
            assert (n.get("reasoning") or "").strip(), f"{who}: {n['competence_id']}"


# HRP-1003 review round 2: the candidate's AI score is the product's
# aggregate of the analysis rows (the seed computes it with
# ``aggregate_ai_score_sync``); within each funnel it must still tell the
# verdicts apart, or the list reads a "recommended" below a "needs check".
_VERDICT_RANK = {"recommended": 2, "needs_check": 1, "not_recommended": 0}


def _seeded_specs() -> list[dict]:
    from app.modules.demo.seed_data import candidates
    from app.modules.demo.seed_data_recruitment_extras import EXTRA_CANDIDATES

    return candidates() + EXTRA_CANDIDATES


def test_every_seeded_analysis_scores_something():
    from app.modules.demo.seed_data import analysis_scores

    for spec in _seeded_specs():
        assert analysis_scores(spec), spec["email"]
        assert "ai_score" not in spec, f"{spec['email']}: typed score, not derived"


def test_each_funnel_scores_its_verdicts_in_order():
    from collections import defaultdict

    from app.modules.demo.seed_data import analysis_scores

    by_vacancy: dict[str, list[tuple[int, float, str]]] = defaultdict(list)
    for spec in _seeded_specs():
        scores = analysis_scores(spec)
        by_vacancy[spec["vacancy_key"]].append(
            (
                _VERDICT_RANK[spec["ai_verdict"]],
                sum(scores) / len(scores),
                spec["email"],
            )
        )
    for vacancy, rows in by_vacancy.items():
        for rank_a, score_a, who_a in rows:
            for rank_b, score_b, who_b in rows:
                if rank_a > rank_b:
                    assert score_a > score_b, (vacancy, who_a, score_a, who_b, score_b)
