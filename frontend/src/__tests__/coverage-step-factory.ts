// HRP-1391: the step factories of the Coverage tests - a step as the
// coverage answers it (`CoverageStep`) and as the Steps tab stores it
// (`WorkStep`). A field added to either type is added here once; a test
// names only what it is about. Not a test: vitest collects `*.test.ts(x)`.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import type { CoverageAgent, CoverageHuman, CoverageStep, WorkStep } from "@/lib/api/work";

/** An AI role on a step, found by its codes, with no bot. */
export function makeAgent(over: Partial<CoverageAgent> = {}): CoverageAgent {
  return {
    pack_id: "p1",
    pack_code: "drafting",
    pack_manual: false,
    agent_id: null,
    agent_name: null,
    agent_manual: false,
    agent_category: null,
    reporting: false,
    ...over,
  };
}

/** A person at work the match found, with no figures behind it. */
export function makeHuman(over: Partial<CoverageHuman> = {}): CoverageHuman {
  return {
    employee_id: "e1",
    name: "Person",
    position: null,
    status: "active",
    label: "assessed",
    missing_codes: [],
    grounds: [],
    score: null,
    load_assigned: null,
    load_matched: null,
    ...over,
  };
}

/** An accepted step in scope that AI drafts for a role: no bot, no people,
 * no hours. The defaults are the values the hand-built fixtures used most,
 * with the derived flags neutral - not a row `coverage.compute` answers; a
 * test that needs a real row sets the derived fields itself. A count goes
 * with its list: override `candidates_count` / `developable_count` together
 * with `candidates`, `human` or `developable` - the panel reads the count,
 * not the length. `Required<>` holds every field of the type here, one
 * made optional later included. HRP-1396: `lane`, `hours_lane`, `open_items`,
 * `ai_step` and `awaits_role` are the backend's words and the screen reads
 * them: a test whose step is in another lane, has something open on it or is
 * not AI's says so itself - or takes a row the backend computed (`realStep`).
 *
 * The overrides come in layers, each held to that on its own
 * (`saysItsWords`): a test file's helper passes its own step first and what
 * a test changes in it second - `makeStep(base, over)`, not one object the
 * two are spread into, where the helper's word would stand in for the one
 * the test left out. */
export function makeStep(...layers: Partial<CoverageStep>[]): CoverageStep {
  const step: Required<CoverageStep> = {
    step_id: "s1",
    position: 1,
    title: "Step",
    description: null,
    phase: null,
    subject_area: null,
    state: "accepted",
    codes: ["P1"],
    required_codes: ["P1"],
    in_scope: true,
    mode: "draft_then_review",
    mode_manual: false,
    quality: "strong",
    verdict: "agent",
    agent: makeAgent(),
    fitting_bot_ids: [],
    human: null,
    human_backup: false,
    candidates: [],
    candidates_count: 0,
    developable: [],
    developable_count: 0,
    executors: [],
    accountable: null,
    needs_accountable: false,
    gap_label: null,
    hours_per_year: null,
    hire_need: null,
    skill_status: "none",
    bot_skill_id: null,
    tentative: false,
    review_human_share: null,
    todo: null,
    runs: null,
    needs_instruction: false,
    by_code: false,
    code_name: null,
    code_does: false,
    lane: "review",
    hours_lane: "review",
    open_items: [],
    ai_step: true,
    awaits_role: false,
  };
  layers.forEach(saysItsWords);
  return layers.reduce<CoverageStep>((made, layer) => ({ ...made, ...layer }), step);
}

/** HRP-1396: the lane of a step, the lane its hours count in, whether AI
 * does it and whether it waits for its role are the backend's words, worked
 * out of the step's mode, scope, AI role and verdict (`coverage.lane_of`,
 * `coverage.hours_lane_of`, `coverage.ai_step`, `coverage.awaits_role`) - and
 * nothing here works them out again. So a layer that sets one of those says
 * the word that goes with it: the lane with a mode or a scope, `hours_lane`
 * with those or an AI role taken off, `ai_step` with a verdict or a mode,
 * `awaits_role` (HRP-1417) with a mode set by hand. Left out, the default
 * would stand - `lane: "review"`, `ai_step: true` under a mode of the People
 * lane - and the row would contradict itself unseen. */
function saysItsWords(layer: Partial<CoverageStep>): void {
  const sets = (...keys: (keyof CoverageStep)[]) => keys.some((key) => key in layer);
  const unsaid = [
    sets("mode", "in_scope") && !sets("lane") ? "lane" : null,
    (sets("mode", "in_scope", "lane") || layer.agent === null) && !sets("hours_lane") ? "hours_lane" : null,
    sets("verdict", "mode") && !sets("ai_step") ? "ai_step" : null,
    layer.mode_manual && !sets("awaits_role") ? "awaits_role" : null,
  ].filter((word) => word !== null);
  if (unsaid.length === 0) return;
  throw new Error(
    `makeStep: a step with its mode, mode_manual, in_scope, lane, agent or verdict set says its ${unsaid.join(" and ")} too. ` +
      "They are the backend's words (coverage.lane_of, coverage.hours_lane_of, coverage.ai_step, coverage.awaits_role) and the factory does not work them out: " +
      "give what the backend would answer for this step, or take a row it computed (realStep).",
  );
}

const ROWS = resolve(__dirname, "../../../backend/tests/unit/snapshots/coverage_step_rows.json");
let rows: Record<string, { row: CoverageStep }> | undefined;

/** HRP-1396: a row `coverage.compute` answered, out of the rows both sides
 * read (`coverage_step_rows.json`): a state of the backend's table of step
 * states (`ai/role/no-bot/no-code/free`) or a step of its made-up process
 * (`synthetic/03`), on a company or on a demo. For a test about a rule the
 * backend holds - the lane, what is open on a step, whether AI does it. */
export function realStep(name: string, tenant: "company" | "demo" = "company"): CoverageStep {
  rows ??= JSON.parse(readFileSync(ROWS, "utf-8")).rows as Record<string, { row: CoverageStep }>;
  const found = rows[`${name} | ${tenant}`];
  if (!found) throw new Error(`coverage_step_rows.json has no row "${name} | ${tenant}"`);
  return structuredClone(found.row);
}

/** A step the breakdown suggested, as stored: no estimate, nobody named,
 * nothing overridden. */
export function makeWorkStep(overrides: Partial<WorkStep> = {}): WorkStep {
  const step: Required<WorkStep> = {
    id: "s-1",
    container_id: "c-1",
    position: 1,
    title: "Draft the offer",
    description: null,
    phase: null,
    subject_area: null,
    responsibility: "none",
    reversibility: null,
    hours_per_run: null,
    runs_per_year: null,
    output_type: "draft",
    state: "system_suggested",
    gap_label: null,
    notes: null,
    executor_employee_ids: [],
    accountable_employee_id: null,
    review_human_share: null,
    manual_mode: null,
    manual_pack_id: null,
    manual_agent_id: null,
    by_code: false,
    code_name: null,
    hourly_rate: null,
    primitive_codes: [],
    capabilities: [],
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  };
  return { ...step, ...overrides };
}
