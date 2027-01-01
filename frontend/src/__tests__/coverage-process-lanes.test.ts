import { describe, expect, it } from "vitest";

import { makeAgent, makeHuman, makeStep, realStep as real } from "./coverage-step-factory";
import {
  botNames,
  hoursAfter,
  hoursSummary,
  laneOf,
  nextAction,
  phaseGroups,
  stepTodos,
  toFinish,
  whoOf,
} from "@/components/coverage/process-lanes";
import type { CoverageHours, CoverageHuman, CoverageStep } from "@/lib/api/work";

// HRP-1396: a step's lane, what is open on it and whether AI does it are the
// backend's words. Where a test is about one of those rules it takes a real
// row of `coverage.compute` (`realStep`: a state of the backend's table, on
// a company or on a demo); where it is about what this module makes of the
// words, it builds a row and says them itself.

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return makeStep({
    codes: ["c1"],
    required_codes: ["c1"],
    mode: "automatable",
    lane: "ai",
    hours_lane: "ai",
    ai_step: true,
    agent: makeAgent({ pack_id: "p1", pack_code: "triage" }),
    hours_per_year: 100,
    // The backend's words: an AI step with no ready instruction whose bot
    // has reported no run (HRP-1323), and no bot on it yet.
    needs_instruction: true,
    open_items: ["bots", "instructions"],
  }, over);
}

const person = (id: string, label: CoverageHuman["label"] = "assessed"): CoverageHuman => makeHuman({
  employee_id: id,
  name: `Person ${id}`,
  position: null,
  label,
  missing_codes: [],
});

const ctx = (botsRequired = true) => ({ botsRequired });

describe("laneOf", () => {
  it.each([
    ["ai/role/no-bot/no-code/free", "automatable", "ai"],
    ["review/role/no-bot/no-code/free", "draft_then_review", "review"],
    ["review-required/role/no-bot/no-code/free", "review_required", "review"],
    ["people/no-role/no-bot/no-code/free", "blocked_judgment", "people"],
  ])("follows the bucket of the mode (%s)", (state, mode, lane) => {
    expect(real(state).mode).toBe(mode);
    expect(laneOf(real(state))).toBe(lane);
  });

  it("puts out-of-scope and unclassified steps with people", () => {
    const outOfScope = real("out-of-scope/no-role/no-bot/no-code/free");
    expect([outOfScope.in_scope, outOfScope.verdict]).toEqual([false, "out_of_scope"]);
    expect(laneOf(outOfScope)).toBe("people");
    // Nobody classified it: the backend names no lane, and it is drawn here.
    const unclassified = real("unclassified/no-role/no-bot/no-code/free");
    expect([unclassified.verdict, unclassified.lane]).toEqual(["unclassified", null]);
    expect(laneOf(unclassified)).toBe("people");
  });
});

describe("stepTodos and nextAction", () => {
  it("orders people, checkers, bots, instructions", () => {
    expect(stepTodos(real("review-required/no-role/no-bot/no-code/free"))).toEqual(["people", "checkers"]);
    expect(stepTodos(real("review/role/no-bot/no-code/free"))).toEqual(["checkers", "bots", "instructions"]);
    const row = step({
      todo: "unassigned",
      verdict: "human",
      ai_step: false,
      needs_accountable: true,
      needs_instruction: false,
      open_items: ["people", "checkers"],
    });
    expect(stepTodos(row)).toEqual(["people", "checkers"]);
    expect(nextAction(row)).toBe("assign");
  });

  it("offers hire on a step nobody covers", () => {
    const gap = step({
      verdict: "gap",
      ai_step: false,
      todo: "no_owner",
      agent: null,
      hours_lane: "people",
      needs_instruction: false,
      open_items: ["people"],
    });
    expect(nextAction(gap)).toBe("assign_or_hire");
  });

  it("names a checker in the review lane and an owner elsewhere", () => {
    const open_items: CoverageStep["open_items"] = ["checkers", "bots", "instructions"];
    const drafted = step({ mode: "draft_then_review", lane: "review", hours_lane: "review", ai_step: true, needs_accountable: true, open_items });
    expect(nextAction(drafted)).toBe("name_checker");
    expect(nextAction(step({ needs_accountable: true, open_items }))).toBe("name_owner");
  });

  it("asks for a bot, then for the instruction", () => {
    expect(nextAction(step())).toBe("connect_bot");
    const withBot = step({
      agent: makeAgent({ pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Bot" }),
      open_items: ["instructions"],
    });
    expect(nextAction(withBot)).toBe("create_instruction");
    expect(nextAction({ ...withBot, skill_status: "ready", needs_instruction: false, open_items: [] })).toBeNull();
  });

  it("asks for no instruction where the backend does not: the step's bot reports its runs", () => {
    // HRP-1323: no file, and nothing to do - the rule is not repeated here.
    const reporting = step({
      agent: makeAgent({ pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Bot" }),
      needs_instruction: false,
      open_items: [],
    });
    expect(stepTodos(reporting)).toEqual([]);
    expect(nextAction(reporting)).toBeNull();
    expect(toFinish([reporting], ctx()).find((i) => i.key === "instructions")!.stepIds).toEqual([]);
  });

  it("asks for no bot on a step code does (HRP-1324)", () => {
    // The backend's word, the instruction's too: code needs neither.
    const coded = step({ code_name: "Python", code_does: true, needs_instruction: false, open_items: [] });
    expect(stepTodos(coded)).toEqual([]);
    expect(toFinish([coded, step({ step_id: "s2" })], ctx()).find((i) => i.key === "bots")!.stepIds).toEqual(["s2"]);
  });

  it("names a code step among the bots at work as its card does (HRP-1324)", () => {
    const bot = makeAgent({ pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Claude" });
    const script = { ...bot, agent_id: "b", agent_name: "sync.py", agent_category: "code" as const };
    expect(
      botNames([
        step({ agent: bot }),
        step({ step_id: "s2", by_code: true, code_name: "Python", code_does: true }),
        // The name typed, not its code bot's; the code bot's where none is.
        step({ step_id: "s3", agent: script, code_name: "Go", code_does: true }),
        step({ step_id: "s4", agent: script, code_does: true }),
        // No name at all: nothing to list.
        step({ step_id: "s5", by_code: true, code_does: true }),
        // A name on a step moved to people is not at work.
        step({ step_id: "s6", code_name: "Rust", mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false }),
        step({ step_id: "s7" }),
      ]),
    ).toEqual(["Claude", "Python", "Go", "sync.py"]);
  });

  it("does not ask a demo visitor for a bot", () => {
    // The same step of the backend's table, on a company and on a demo.
    expect(stepTodos(real("ai/role/no-bot/no-code/free"))).toEqual(["bots", "instructions"]);
    expect(stepTodos(real("ai/role/no-bot/no-code/free", "demo"))).toEqual(["instructions"]);
  });

  it("asks for no instruction on a step a person was given", () => {
    const given = real("ai/role/no-bot/no-code/assigned");
    expect([given.verdict, given.executors.length]).toEqual(["human", 1]);
    expect(stepTodos(given)).toEqual([]);
  });

  it("puts an out-of-scope step nobody is on into people", () => {
    const row = real("out-of-scope/no-role/no-bot/no-code/free");
    expect(stepTodos(row)).toEqual(["people"]);
    expect(whoOf(row)).toEqual({ kind: "nobody" });
  });
});

describe("toFinish", () => {
  it("counts steps per item and distinct AI roles for bots", () => {
    const rows = [
      step({ step_id: "a" }),
      step({ step_id: "b" }),
      step({ step_id: "c", agent: makeAgent({ pack_id: "p2", pack_code: "x" }) }),
      step({
        step_id: "d",
        mode: "draft_then_review",
        lane: "review",
        hours_lane: "review",
        ai_step: true,
        needs_accountable: true,
        open_items: ["checkers", "bots", "instructions"],
      }),
    ];
    const items = toFinish(rows, ctx());
    expect(items.map((i) => [i.key, i.stepIds.length])).toEqual([
      ["checkers", 1],
      ["people", 0],
      ["bots", 4],
      ["instructions", 4],
    ]);
    expect(items[2].roles).toBe(2);
  });

  it("can close every item", () => {
    const done = step({
      agent: makeAgent({ pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Bot" }),
      skill_status: "ready",
      needs_instruction: false,
      open_items: [],
    });
    expect(toFinish([done], ctx()).every((i) => i.stepIds.length === 0)).toBe(true);
  });
});

describe("whoOf", () => {
  it("names the assigned people first", () => {
    expect(whoOf(real("ai/role/no-bot/no-code/assigned")).kind).toBe("assigned");
  });

  it("tells a connected bot from an AI role without one", () => {
    expect(whoOf(step())).toEqual({ kind: "role", packCode: "triage" });
    expect(
      whoOf(step({ agent: makeAgent({ pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Chatbot" }) })),
    ).toEqual({ kind: "bot", name: "Chatbot" });
  });

  it("suggests the matched person, else nobody", () => {
    const matched = step({ verdict: "human", ai_step: false, hours_lane: "people", agent: null, human: person("m1") });
    expect(whoOf(matched)).toEqual({ kind: "suggested", person: person("m1") });
    const listed = step({ verdict: "human", ai_step: false, hours_lane: "people", agent: null, candidates: [person("c1"), person("c2")] });
    expect(whoOf(listed)).toEqual({ kind: "suggested", person: person("c1") });
    expect(whoOf(step({ verdict: "gap", ai_step: false, hours_lane: "people", agent: null }))).toEqual({ kind: "nobody" });
  });
});

describe("hours", () => {
  const hours = (over: Partial<CoverageHours> = {}): CoverageHours => ({
    total: 2376,
    moves: 1308,
    to_review: 888,
    stays: 180,
    unestimated: 0,
    to_review_after: 444,
    freed: 1752,
    automated: 468,
    fact_30d: null,
    ...over,
  });

  it("reads people's time before and after", () => {
    expect(hoursSummary(hours())).toEqual({
      before: 2376,
      after: 624,
      checking: 444,
      peopleOnly: 180,
      freedPercent: 74,
    });
  });

  it("has no percent without hours", () => {
    const zero = hours({ total: 0, moves: 0, to_review: 0, stays: 0, to_review_after: 0, freed: 0 });
    expect(hoursSummary(zero).freedPercent).toBeNull();
  });

  it("gives a step's hours after AI by lane", () => {
    expect(hoursAfter(step())).toBe(0);
    expect(hoursAfter(step({ mode: "draft_then_review", lane: "review", hours_lane: "review", ai_step: true, review_human_share: 50 }))).toBe(
      50,
    );
    expect(hoursAfter(step({ mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false }))).toBe(100);
    expect(hoursAfter(step({ hours_per_year: null }))).toBeNull();
  });

  it("frees nothing of a step of an AI lane no AI role takes (HRP-1416)", () => {
    const waiting = real("ai/no-role/no-bot/no-code/free");
    expect([laneOf(waiting), hoursAfter(waiting)]).toEqual(["ai", 100]);
    expect(hoursAfter(real("review/no-role/no-bot/no-code/assigned"))).toBe(100);
    expect(hoursAfter(real("ai/role/no-bot/no-code/free"))).toBe(0);
    // A process of that step alone, as `coverage.compute` sums it.
    const alone = hours({ total: 100, moves: 0, to_review: 0, stays: 100, to_review_after: 0, freed: 0 });
    expect(hoursSummary(alone)).toMatchObject({ before: 100, after: 100, freedPercent: 0 });
  });
});

describe("phaseGroups", () => {
  it("groups consecutive steps and lets a step without a phase join the run before", () => {
    const rows = [
      step({ step_id: "1", phase: "Intake" }),
      step({ step_id: "2", phase: null }),
      step({ step_id: "3", phase: "Close" }),
    ];
    expect(phaseGroups(rows).map((g) => [g.phase, g.rows.length])).toEqual([
      ["Intake", 2],
      ["Close", 1],
    ]);
  });

  it("is one unnamed group for a breakdown without phases", () => {
    const groups = phaseGroups([step({ step_id: "1" }), step({ step_id: "2", phase: "  " })]);
    expect(groups).toHaveLength(1);
    expect(groups[0].phase).toBeNull();
  });
});

describe("toFinish on a demo", () => {
  it("does not list connecting a bot", () => {
    const items = toFinish([real("ai/role/no-bot/no-code/free", "demo")], { botsRequired: false });
    expect(items.map((i) => i.key)).toEqual(["checkers", "people", "instructions"]);
  });
});

describe("a step put in an AI lane by hand with no AI role yet (HRP-863)", () => {
  const manual = real("ai-by-hand/no-role/no-bot/no-code/free");
  const onDemo = real("ai-by-hand/no-role/no-bot/no-code/free", "demo");

  it("is such a step: the lane set by hand, nobody on it, no role", () => {
    for (const row of [manual, onDemo])
      expect([row.mode_manual, row.mode, row.verdict, row.agent, row.executors]).toEqual([true, "automatable", "gap", null, []]);
    expect([manual.awaits_role, onDemo.awaits_role]).toEqual([true, true]);
  });

  it("asks for the role, not for a person", () => {
    expect(stepTodos(manual)).toEqual(["bots"]);
    expect(whoOf(manual)).toEqual({ kind: "awaiting_role" });
    expect(nextAction(manual)).toBe("choose_role");
  });

  it("waits with the people on a demo, which has no bots item", () => {
    expect(stepTodos(onDemo)).toEqual(["people"]);
    expect(nextAction(onDemo)).toBe("choose_role");
  });

  it("names the role the codes found, though the company picked none (HRP-1417)", () => {
    const matched = step({ mode_manual: true, awaits_role: true });
    expect(whoOf(matched)).toEqual({ kind: "role", packCode: "triage" });
    expect(nextAction(matched)).toBe("connect_bot");
  });

  it("reads the backend's word, and works nothing out of the row's other fields (HRP-1417)", () => {
    expect(whoOf({ ...manual, awaits_role: false }).kind).toBe("nobody");
    expect(nextAction({ ...manual, awaits_role: false })).toBe("connect_bot");
    expect(nextAction({ ...onDemo, awaits_role: false })).toBe("assign_or_hire");
  });

  it("is an ordinary step once a role is named or someone is assigned", () => {
    const named = step({ mode_manual: true, awaits_role: false, agent: makeAgent({ pack_manual: true }) });
    expect(whoOf(named)).toEqual({ kind: "role", packCode: "drafting" });
    expect(nextAction(named)).toBe("connect_bot");
    expect(whoOf(real("ai-by-hand/no-role/no-bot/no-code/assigned")).kind).toBe("assigned");
  });
});
