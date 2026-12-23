import { describe, expect, it } from "vitest";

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

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return {
    step_id: "s1",
    position: 1,
    title: "Step",
    state: "accepted",
    codes: ["c1"],
    required_codes: ["c1"],
    in_scope: true,
    mode: "automatable",
    quality: "strong",
    verdict: "agent",
    agent: { pack_id: "p1", pack_code: "triage", agent_id: null, agent_name: null },
    human: null,
    human_backup: false,
    executors: [],
    accountable: null,
    needs_accountable: false,
    gap_label: null,
    hours_per_year: 100,
    hire_need: null,
    skill_status: "none",
    tentative: false,
    review_human_share: null,
    todo: null,
    // The backend's word (HRP-1323): an AI step with no ready instruction
    // whose bot has reported no run.
    needs_instruction: true,
    ...over,
  };
}

const person = (id: string, label: CoverageHuman["label"] = "assessed"): CoverageHuman => ({
  employee_id: id,
  name: `Person ${id}`,
  position: null,
  label,
  missing_codes: [],
});

const ctx = (botsRequired = true) => ({ botsRequired });

describe("laneOf", () => {
  it("follows the bucket of the mode", () => {
    expect(laneOf(step())).toBe("ai");
    expect(laneOf(step({ mode: "draft_then_review" }))).toBe("review");
    expect(laneOf(step({ mode: "review_required" }))).toBe("review");
    expect(laneOf(step({ mode: "blocked_judgment" }))).toBe("people");
  });

  it("puts out-of-scope and unclassified steps with people", () => {
    expect(laneOf(step({ in_scope: false, mode: "blocked_physical", verdict: "out_of_scope" }))).toBe(
      "people",
    );
    expect(laneOf(step({ in_scope: false, mode: null, verdict: "unclassified" }))).toBe("people");
  });
});

describe("stepTodos and nextAction", () => {
  it("orders people, checkers, bots, instructions", () => {
    const row = step({ todo: "unassigned", verdict: "human", needs_accountable: true, needs_instruction: false });
    expect(stepTodos(row, ctx())).toEqual(["people", "checkers"]);
    expect(nextAction(row, ctx())).toBe("assign");
  });

  it("offers hire on a step nobody covers", () => {
    expect(nextAction(step({ verdict: "gap", todo: "no_owner", agent: null }), ctx())).toBe(
      "assign_or_hire",
    );
  });

  it("names a checker in the review lane and an owner elsewhere", () => {
    expect(nextAction(step({ mode: "draft_then_review", needs_accountable: true }), ctx())).toBe(
      "name_checker",
    );
    expect(nextAction(step({ needs_accountable: true }), ctx())).toBe("name_owner");
  });

  it("asks for a bot, then for the instruction", () => {
    expect(nextAction(step(), ctx())).toBe("connect_bot");
    const withBot = step({ agent: { pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Bot" } });
    expect(nextAction(withBot, ctx())).toBe("create_instruction");
    expect(nextAction({ ...withBot, skill_status: "ready", needs_instruction: false }, ctx())).toBeNull();
  });

  it("asks for no instruction where the backend does not: the step's bot reports its runs", () => {
    // HRP-1323: no file, and nothing to do - the rule is not repeated here.
    const reporting = step({
      agent: { pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Bot" },
      needs_instruction: false,
    });
    expect(stepTodos(reporting, ctx())).toEqual([]);
    expect(nextAction(reporting, ctx())).toBeNull();
    expect(toFinish([reporting], ctx()).find((i) => i.key === "instructions")!.stepIds).toEqual([]);
  });

  it("asks for no bot on a step code does (HRP-1324)", () => {
    // The backend's word, the instruction's too: code needs neither.
    const coded = step({ code_name: "Python", code_does: true, needs_instruction: false });
    expect(stepTodos(coded, ctx())).toEqual([]);
    expect(toFinish([coded, step({ step_id: "s2" })], ctx()).find((i) => i.key === "bots")!.stepIds).toEqual(["s2"]);
  });

  it("names a code step among the bots at work as its card does (HRP-1324)", () => {
    const bot = { pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Claude" };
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
        step({ step_id: "s6", code_name: "Rust", mode: "blocked_judgment" }),
        step({ step_id: "s7" }),
      ]),
    ).toEqual(["Claude", "Python", "Go", "sync.py"]);
  });

  it("does not ask a demo visitor for a bot", () => {
    expect(stepTodos(step(), ctx(false))).toEqual(["instructions"]);
  });

  it("asks for no instruction on a step a person was given", () => {
    expect(
      stepTodos(step({ verdict: "human", executors: [person("e1", "assigned")], needs_instruction: false }), ctx()),
    ).toEqual([]);
  });

  it("puts an out-of-scope step nobody is on into people", () => {
    const row = step({
      in_scope: false,
      verdict: "out_of_scope",
      mode: "blocked_physical",
      agent: null,
      todo: "unassigned",
      needs_instruction: false,
    });
    expect(stepTodos(row, ctx())).toEqual(["people"]);
    expect(whoOf(row)).toEqual({ kind: "nobody" });
  });
});

describe("toFinish", () => {
  it("counts steps per item and distinct AI roles for bots", () => {
    const rows = [
      step({ step_id: "a" }),
      step({ step_id: "b" }),
      step({ step_id: "c", agent: { pack_id: "p2", pack_code: "x", agent_id: null, agent_name: null } }),
      step({ step_id: "d", mode: "draft_then_review", needs_accountable: true }),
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
      agent: { pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Bot" },
      skill_status: "ready",
      needs_instruction: false,
    });
    expect(toFinish([done], ctx()).every((i) => i.stepIds.length === 0)).toBe(true);
  });
});

describe("whoOf", () => {
  it("names the assigned people first", () => {
    expect(whoOf(step({ executors: [person("e1", "assigned")], verdict: "human" })).kind).toBe("assigned");
  });

  it("tells a connected bot from an AI role without one", () => {
    expect(whoOf(step())).toEqual({ kind: "role", packCode: "triage" });
    expect(
      whoOf(step({ agent: { pack_id: "p1", pack_code: "triage", agent_id: "a", agent_name: "Chatbot" } })),
    ).toEqual({ kind: "bot", name: "Chatbot" });
  });

  it("suggests the matched person, else nobody", () => {
    const matched = step({ verdict: "human", agent: null, human: person("m1") });
    expect(whoOf(matched)).toEqual({ kind: "suggested", person: person("m1") });
    const listed = step({ verdict: "human", agent: null, candidates: [person("c1"), person("c2")] });
    expect(whoOf(listed)).toEqual({ kind: "suggested", person: person("c1") });
    expect(whoOf(step({ verdict: "gap", agent: null }))).toEqual({ kind: "nobody" });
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
    expect(hoursAfter(step({ mode: "draft_then_review", review_human_share: 50 }))).toBe(50);
    expect(hoursAfter(step({ mode: "blocked_judgment" }))).toBe(100);
    expect(hoursAfter(step({ hours_per_year: null }))).toBeNull();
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
    const items = toFinish([step()], { botsRequired: false });
    expect(items.map((i) => i.key)).toEqual(["checkers", "people", "instructions"]);
  });
});

describe("a step put in an AI lane by hand with no AI role yet (HRP-863)", () => {
  const manual = step({
    mode_manual: true,
    mode: "automatable",
    verdict: "gap",
    agent: null,
    todo: "no_owner",
    needs_instruction: false,
  });

  it("asks for the role, not for a person", () => {
    expect(whoOf(manual)).toEqual({ kind: "awaiting_role" });
    expect(nextAction(manual, ctx())).toBe("choose_role");
  });

  it("waits with the people on a demo, which has no bots item", () => {
    expect(stepTodos(manual, ctx(false))).toEqual(["people"]);
    expect(nextAction(manual, ctx(false))).toBe("choose_role");
  });

  it("is an ordinary step once a role is named or someone is assigned", () => {
    const named = { ...manual, agent: { pack_id: "p", pack_code: "x", pack_manual: true, agent_id: null, agent_name: null } };
    expect(whoOf(named).kind).not.toBe("awaiting_role");
    const assigned = { ...manual, executors: [person("e1", "assigned")] };
    expect(whoOf(assigned).kind).toBe("assigned");
  });
});
