"""HRP-1397: the coverage row and the totals worked out with no database.

``coverage.compute`` loads and then asks three pure functions: who does the
step (``_who_does``), its row (``_row_of``) and what the process adds up to
(``_totals_of``). Here they are asked directly, on steps, roles and people
made in memory - no ``db`` fixture, nothing awaited - so a broken rule shows
in milliseconds and without Postgres.

The answers are not a second etalon. A state is one of the table of
``test_coverage_step_states.py``, and its row is held to the line that table
stores in ``snapshots/coverage_step_states.json``; the whole table, through
the service and Postgres, stays there.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.modules.ai_workforce import pack_data
from app.modules.primitives import catalog_data
from app.modules.primitives.models import Primitive
from app.modules.work import coverage
from app.modules.work.models import RUN_STATUSES, WorkContainer, WorkStep
from app.modules.work.schemas import CoverageStep

from tests.unit.test_coverage_snapshot import SNAPSHOTS
from tests.unit.test_coverage_step_states import BOT_PACK, STEP_OF, TABLE, _row

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
CATALOG = {
    p["code"]: Primitive(code=p["code"], kind=p["kind"], ai_verdict=p["ai_verdict"])
    for p in catalog_data.PRIMITIVES
}
PACKS: list[dict[str, Any]] = [
    {
        "id": uuid.uuid4(),
        "code": pack["code"],
        "title": pack["code"],
        "own": False,
        "codes": set(pack["primitives"]),
    }
    for pack in pack_data.PACKS
]


def _step(codes: list[str], **attrs: Any) -> tuple[WorkStep, list[Primitive]]:
    """A classified step of 100 hours a year, as the table's are."""
    step = WorkStep(
        **{
            "id": uuid.uuid4(),
            "position": 1,
            "title": "The step",
            "state": "accepted",
            "responsibility": "none",
            "output_type": "draft",
            "by_code": False,
            "hours_per_run": Decimal(1),
            "runs_per_year": 100,
            "classified_at": NOW,
            **attrs,
        }
    )
    return step, [CATALOG[code] for code in codes]


def _bot(pack_code: str) -> dict[str, Any]:
    pack = next(p for p in PACKS if p["code"] == pack_code)
    return {
        "id": uuid.uuid4(),
        "name": "Cursor",
        "pack_id": pack["id"],
        "pack_code": pack_code,
        "category": "other",
        "codes": pack["codes"],
        "reporting": True,
    }


def _assessed(codes: list[str]) -> dict[str, Any]:
    """A person of the human layer whose one assessment confirms ``codes``."""
    ground = {
        "competence_id": uuid.uuid4(),
        "title": "The competence",
        "state": "assessed",
        "percent": 90,
        "passing_score": 75,
        "assessment_id": uuid.uuid4(),
        "codes": codes,
    }
    return {
        "id": uuid.uuid4(),
        "name": "Jane Doe",
        "position": None,
        "active": True,
        "subject_area": None,
        "codes": dict.fromkeys(codes, "assessed"),
        "grounds": [ground],
    }


def _computed(
    *steps: tuple[WorkStep, list[Primitive]],
    demo: bool = False,
    agents: list[dict[str, Any]] | None = None,
    people: list[dict[str, Any]] | None = None,
    executors: dict[uuid.UUID, list[uuid.UUID]] | None = None,
    skills: dict[uuid.UUID, str] | None = None,
    reported: dict[uuid.UUID, dict[str, Any]] | None = None,
    rate: Decimal | None = None,
    need_role: bool = True,
) -> dict[str, Any]:
    """The rows and the totals, as ``compute`` puts them together from what
    it loads; ``need_role=False`` as the public check asks for them."""
    executors = executors or {}
    named = {e for ids in executors.values() for e in ids}
    match_data = coverage.MatchData(
        packs=PACKS,
        agents=agents or [],
        executor_ids={step.id: executors.get(step.id, []) for step, _ in steps},
        assignees={
            e: {"employee_id": e, "name": "Al", "position": None, "status": "active"}
            for e in named
        },
        person_of={p["id"]: p for p in people or []},
        matchable=people or [],
        unfit={},
    )
    whos = [coverage._who_does(step, codes, match_data) for step, codes in steps]
    row_data = coverage.RowData(
        container=WorkContainer(gap_default_label="hire"),
        skill_status=skills or {},
        skill_pack={},
        unsure=set(),
        assigned={},
        matched=coverage._matched_alone(whos),
        reported=reported or {},
        now=NOW,
        hire_needs={},
        agent_required=not demo,
        hours_need_role=need_role,
    )
    rows = [
        coverage._row_of(step, codes, who, row_data)
        for (step, codes), who in zip(steps, whos, strict=True)
    ]
    totals = coverage._totals_of(rows, [step for step, _ in steps], rate)
    return {"steps": rows, **totals}


@pytest.mark.parametrize("tenant", ["company", "demo"])
@pytest.mark.parametrize(
    "state",
    [
        "ai/role/no-bot/no-code/free",
        "ai/role/bot/no-code/free/instruction",
        "ai/role/no-bot/code/free",
        "ai/role/no-bot/no-code/matched",
        "ai/no-role/no-bot/no-code/free",
        "ai/no-role/no-bot/no-code/matched",
        "ai/no-role/no-bot/code/free",
        "ai-by-hand/no-role/no-bot/no-code/free",
        "review-by-hand/no-role/no-bot/no-code/free",
        "review-required/no-role/no-bot/no-code/free",
        "review/role/no-bot/no-code/free",
        "review/no-role/no-bot/no-code/assigned",
        "people/role/no-bot/no-code/free",
        "out-of-scope/no-role/no-bot/no-code/free",
        "unclassified/no-role/no-bot/no-code/free",
    ],
)
def test_a_row_made_in_memory_reads_as_the_table_of_states(state, tenant):
    lane, role, bot, code, executor, *more = state.split("/")
    spec = dict(STEP_OF[lane, role])
    codes = spec.pop("primitive_codes", None)
    step, primitives = _step(
        codes or [],
        classified_at=None if codes is None else NOW,
        by_code=code == "code",
        **spec,
    )
    agents = []
    if bot == "bot":
        agents = [_bot(BOT_PACK[lane])]
        step.manual_agent_id = agents[0]["id"]

    result = _computed(
        (step, primitives),
        demo=tenant == "demo",
        agents=agents,
        people=[_assessed(codes)] if executor == "matched" else [],
        executors={step.id: [uuid.uuid4()]} if executor == "assigned" else {},
        skills={step.id: "ready"} if "instruction" in more else {},
    )

    table = json.loads((SNAPSHOTS / TABLE).read_text("utf-8"))
    assert _row(result) == table[state][f"{tenant}/active"]


def test_the_totals_of_a_process_made_in_memory():
    ai = _step(["P1"])
    review = _step(["P1", "P5"])
    # Priced at its own rate, twice the company's.
    judgement = _step(["P6"], runs_per_year=200, hourly_rate=Decimal(20))
    # On site and not estimated: counted, and in no figure.
    on_site = _step(["B1"], hours_per_run=None)
    # Typed in and never classified: in no bucket, its hours in no figure.
    unclassified = _step([], classified_at=None)

    result = _computed(ai, review, judgement, on_site, unclassified, rate=Decimal(10))

    assert result["candidate_step_ids"] == [ai[0].id, review[0].id]
    assert result["hours"] == {
        "total": 400,
        "moves": 100,
        "to_review": 100,
        "stays": 200,
        # Half of a reviewed step stays with its checker by default.
        "to_review_after": 50,
        "freed": 150,
        "automated": 0,
        "unestimated": 1,
        "fact_30d": None,
    }
    assert result["shares"] == {"moves": 25, "to_review": 25, "stays": 50}
    assert result["quality"] == {
        "no": 1,
        "draft": 1,
        "strong": 1,
        "better_than_human": 0,
    }
    assert result["money"] == {
        "total": 6000,
        "moves": 1000,
        "to_review": 1000,
        "to_review_after": 500,
        "stays": 4000,
        "freed": 1500,
        "unpriced": 0,
    }


# HRP-1416. The codes: P1 is AI's and P1+P5 is to review, each with a role;
# P11+P12 is AI's and P13 to review, and no role takes either; P6 is people's.
AI, REVIEW = ["P1"], ["P1", "P5"]
AI_NO_ROLE, REVIEW_NO_ROLE = ["P11", "P12"], ["P13"]


@pytest.mark.parametrize("demo", [False, True], ids=["company", "demo"])
@pytest.mark.parametrize("who", ["nobody", "matched", "assigned"])
@pytest.mark.parametrize(
    ("codes", "attrs", "lane", "hours_lane"),
    [
        (AI, {}, "ai", "ai"),
        (REVIEW, {}, "review", "review"),
        (AI, {"responsibility": "formal"}, "review", "review"),
        (AI, {"manual_mode": "blocked_judgment"}, "people", "people"),
        (["P6"], {}, "people", "people"),
        (AI_NO_ROLE, {}, "ai", "people"),
        (AI_NO_ROLE, {"by_code": True}, "ai", "people"),
        (REVIEW_NO_ROLE, {}, "review", "people"),
        (REVIEW_NO_ROLE, {"responsibility": "formal"}, "review", "people"),
        (["P6"], {"manual_mode": "automatable"}, "ai", "people"),
        (["P6"], {"manual_mode": "draft_then_review"}, "review", "people"),
        # A capability beside the boundary code, and a boundary code alone.
        (["P1", "B1"], {}, "people", "people"),
        (["B1"], {}, "people", "people"),
        ([], {"classified_at": None}, None, None),
    ],
    ids=lambda value: "+".join(value) or "none" if isinstance(value, list) else None,
)
def test_the_hours_of_a_step_no_ai_role_takes_are_peoples(
    codes, attrs, lane, hours_lane, who, demo
):
    """The lane is the mode's, the hours are people's until a role takes the
    step - whoever is matched or named on it, on a demo as well."""
    step = _step(codes, **attrs)
    result = _computed(
        step,
        demo=demo,
        people=[_assessed(codes)] if who == "matched" else [],
        executors={step[0].id: [uuid.uuid4()]} if who == "assigned" else {},
        rate=Decimal(10),
    )

    (row,) = result["steps"]
    assert (row["lane"], row["hours_lane"]) == (lane, hours_lane)
    hours, money = result["hours"], result["money"]
    split = {
        "ai": (100, 0, 0, 0, 100),
        "review": (0, 100, 0, 50, 50),
        "people": (0, 0, 100, 0, 0),
        None: (0, 0, 0, 0, 0),
    }[hours_lane]
    keys = ("moves", "to_review", "stays", "to_review_after", "freed")
    assert tuple(hours[k] for k in keys) == split
    if money is not None:
        assert tuple(money[k] for k in keys) == tuple(10 * h for h in split)
    assert coverage.freed_hours(row) == split[4]
    assert row["review_human_share"] == (50 if hours_lane == "review" else None)
    # The checker is asked for as before: of an AI's draft, and of whatever
    # answers for a formal signature.
    assert row["needs_accountable"] is (
        attrs.get("responsibility") == "formal"
        or (hours_lane == "review" and row["verdict"] == "agent")
    )
    # The mark waits for a role too.
    assert row["code_does"] is False


@pytest.mark.parametrize(
    ("codes", "kinds"),
    [
        # Who is free, matched, named: the open item of each, as before.
        (AI_NO_ROLE, ("no_owner", "unassigned", None)),
        (REVIEW_NO_ROLE, ("no_owner", "unassigned", None)),
    ],
)
def test_the_open_item_of_a_step_with_no_ai_role_is_as_it_was(codes, kinds):
    got = []
    for who in ("nobody", "matched", "assigned"):
        step = _step(codes)
        (row,) = _computed(
            step,
            people=[_assessed(codes)] if who == "matched" else [],
            executors={step[0].id: [uuid.uuid4()]} if who == "assigned" else {},
        )["steps"]
        got.append(coverage.gap_kind(row))
    assert tuple(got) == kinds


def test_a_step_put_to_ai_by_hand_moves_its_hours_once_it_has_a_role():
    waiting = _step(["P6"], manual_mode="automatable")
    drafting = next(p for p in PACKS if p["code"] == "drafting")
    chosen = _step(["P6"], manual_mode="automatable", manual_pack_id=drafting["id"])

    before, after = _computed(waiting), _computed(chosen)

    # The card stays in the lane it was put in either way.
    assert [r["steps"][0]["lane"] for r in (before, after)] == ["ai", "ai"]
    assert (before["hours"]["moves"], before["hours"]["stays"]) == (0, 100)
    assert (after["hours"]["moves"], after["hours"]["stays"]) == (100, 0)


def test_a_process_of_steps_with_and_without_an_ai_role():
    """400 h with a role, 200 h without one - both AI's by their codes - and
    300 h of people."""
    result = _computed(
        _step(AI, runs_per_year=400),
        _step(AI_NO_ROLE, runs_per_year=200),
        _step(["P6"], runs_per_year=150),
        _step(["P6"], runs_per_year=150),
    )
    hours = result["hours"]
    assert (hours["total"], hours["moves"], hours["stays"], hours["freed"]) == (
        900,
        400,
        500,
        400,
    )
    assert result["shares"] == {
        "moves": pytest.approx(400 / 9),
        "to_review": 0,
        "stays": pytest.approx(500 / 9),
    }
    # By the mode, as before: both are AI's to look at.
    assert len(result["candidate_step_ids"]) == 2


def test_the_only_step_with_no_ai_role_frees_nothing():
    hours = _computed(_step(AI_NO_ROLE))["hours"]
    assert (hours["total"], hours["stays"], hours["freed"]) == (100, 100, 0)


def test_a_process_with_no_hours_adds_up_to_zeros_and_no_shares():
    steps = [_step(codes, hours_per_run=None) for codes in (AI, AI_NO_ROLE) * 2]
    result = _computed(*steps)
    hours = result["hours"]
    assert result["shares"] is None and result["money"] is None
    assert hours.pop("unestimated") == 4
    assert hours.pop("fact_30d") is None
    assert set(hours.values()) == {0}


@pytest.mark.parametrize(
    ("last", "shown"),
    [(AI_NO_ROLE, False), (AI, True), (REVIEW, True)],
)
def test_the_shares_need_hours_an_ai_role_takes(last, shown):
    """Four estimated steps of the AI lanes: with no role on any there is
    nothing to split - one with a role is enough."""
    result = _computed(
        _step(AI_NO_ROLE), _step(REVIEW_NO_ROLE), _step(AI_NO_ROLE), _step(last)
    )
    assert (result["shares"] is not None) is shown


def test_the_public_check_counts_the_hours_by_the_mode_alone():
    """Nobody can pick an AI role there: the check says what AI could take."""
    steps = [
        _step(AI_NO_ROLE),
        _step(REVIEW_NO_ROLE),
        _step(["P6"]),
        _step(["B1"]),
        _step([], classified_at=None),
    ]
    result = _computed(*steps, need_role=False, rate=Decimal(10))

    assert [r["hours_lane"] for r in result["steps"]] == [
        r["lane"] for r in result["steps"]
    ]
    hours = result["hours"]
    assert (hours["moves"], hours["to_review"], hours["stays"]) == (100, 100, 200)
    assert (hours["to_review_after"], hours["freed"]) == (50, 150)
    assert result["shares"] == {"moves": 25, "to_review": 25, "stays": 50}
    assert result["money"]["freed"] == 1500


@pytest.mark.parametrize(("days_ago", "silent"), [(7, False), (8, True)])
def test_a_bot_goes_silent_by_the_clock_it_is_given(days_ago, silent):
    bot = _bot(BOT_PACK["ai"])
    step = _step(["P1"], manual_agent_id=bot["id"])
    report = {
        "by_status": {**dict.fromkeys(RUN_STATUSES, 0), "done": 5},
        "last_at": NOW - timedelta(days=days_ago),
        "bots": {bot["id"]: bot["name"]},
    }

    result = _computed(step, agents=[bot], reported={step[0].id: report})

    (row,) = result["steps"]
    assert row["runs"]["silent"] is silent
    # The bot works already: its instruction is not asked for.
    assert row["needs_instruction"] is False
    assert result["hours"]["fact_30d"] == {
        "freed": 5,
        "plan_freed": pytest.approx(100 * 30 / 365),
        "steps_reporting": 1,
        "ai_steps": 1,
    }


def test_the_row_types_have_the_keys_of_the_row():
    """mypy holds ``_row_of`` to ``CoverageRow``; the stored fields come in
    through a cast, and the schema is another file - both are held here."""
    (row,) = _computed(_step(["P1"]))["steps"]

    assert coverage.StepFields.__required_keys__ == set(coverage.ROW_STEP_FIELDS)
    assert coverage.CoverageRow.__required_keys__ == set(row)
    assert coverage.ServedRow.__required_keys__ == set(CoverageStep.model_fields)


@pytest.mark.parametrize("demo", [False, True], ids=["company", "demo"])
@pytest.mark.parametrize(
    ("codes", "attrs", "on_it", "awaits", "items", "items_on_demo"),
    [
        # Put to AI by hand, no role takes it: the role is asked for.
        (["P6"], {"manual_mode": "automatable"}, None, True, ["bots"], ["people"]),
        (
            ["P6"],
            {"manual_mode": "draft_then_review"},
            None,
            True,
            ["bots"],
            ["people"],
        ),
        # A role found by the codes is not the company's pick.
        (
            AI,
            {"manual_mode": "automatable"},
            None,
            True,
            ["bots", "instructions"],
            ["instructions"],
        ),
        # Code does it under that role: the word stands, nothing is asked for.
        (AI, {"manual_mode": "automatable", "by_code": True}, None, True, [], []),
        # The role named by hand, or a bot put on the step.
        (
            AI,
            {"manual_mode": "automatable"},
            "role",
            False,
            ["bots", "instructions"],
            ["instructions"],
        ),
        (
            AI,
            {"manual_mode": "automatable"},
            "bot",
            False,
            ["instructions"],
            ["instructions"],
        ),
        # Its bot is switched off, or was moved to another role.
        (
            AI,
            {"manual_mode": "automatable"},
            "bot off",
            True,
            ["bots", "instructions"],
            ["instructions"],
        ),
        (
            AI,
            {"manual_mode": "automatable"},
            "bot of another role",
            True,
            ["bots", "instructions"],
            ["instructions"],
        ),
        # The role named by hand is switched off or deleted: the codes find
        # another, which nobody picked, or none.
        (
            AI,
            {"manual_mode": "automatable"},
            "role gone",
            True,
            ["bots", "instructions"],
            ["instructions"],
        ),
        (
            ["P6"],
            {"manual_mode": "automatable"},
            "role gone",
            True,
            ["bots"],
            ["people"],
        ),
        # Somebody is named to do it, with a role and without one.
        (AI, {"manual_mode": "automatable"}, "person", False, [], []),
        (["P6"], {"manual_mode": "automatable"}, "person", False, [], []),
        # Kept with people by hand.
        (
            AI,
            {"manual_mode": "blocked_judgment"},
            None,
            False,
            ["people"],
            ["people"],
        ),
        # The mode is the codes' own.
        (AI_NO_ROLE, {}, None, False, ["people"], ["people"]),
        (AI, {}, None, False, ["bots", "instructions"], ["instructions"]),
        # Not classified, out of scope - the mode set by hand has no say.
        (
            [],
            {"classified_at": None, "manual_mode": "automatable"},
            None,
            False,
            [],
            [],
        ),
        (
            ["B1"],
            {"manual_mode": "automatable"},
            None,
            False,
            ["people"],
            ["people"],
        ),
    ],
)
def test_a_step_put_to_ai_by_hand_awaits_its_role(
    codes, attrs, on_it, awaits, items, items_on_demo, demo
):
    """HRP-1417, the table of ``awaits_role`` - and what is open on the step,
    which asks for a role only where there is none at all."""
    step, primitives = _step(codes, **attrs)
    agents = []
    if on_it == "role":
        step.manual_pack_id = next(p["id"] for p in PACKS if p["code"] == "extraction")
    if on_it == "role gone":
        step.manual_pack_id = uuid.uuid4()
    if on_it in ("bot", "bot of another role"):
        agents = [_bot("extraction" if on_it == "bot" else "coordinator")]
        step.manual_agent_id = agents[0]["id"]
    if on_it == "bot off":
        step.manual_agent_id = uuid.uuid4()

    (row,) = _computed(
        (step, primitives),
        demo=demo,
        agents=agents,
        executors={step.id: [uuid.uuid4()]} if on_it == "person" else {},
    )["steps"]

    assert row["awaits_role"] is awaits
    assert row["open_items"] == (items_on_demo if demo else items)
