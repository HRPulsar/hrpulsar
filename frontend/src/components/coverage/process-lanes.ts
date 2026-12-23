// HRP-1280: the one rule the process screen reads - which lane a step is in,
// who is on it, what is still open on it, and what the four To finish items
// count. The map, the table, the step panel and To finish all go through
// here, so they cannot disagree; the backend's `coverage.summary_of` counts
// the same four items for the list page.

import {
  CANDIDATE_MODES,
  TODO_KEYS,
  type AutomationMode,
  type Coverage,
  type CoverageHours,
  type CoverageHuman,
  type CoverageStep,
  type TodoKey,
} from "@/lib/api/work";

/** The three lanes: AI does it, AI drafts and a person checks, people do it. */
export type Lane = "ai" | "review" | "people";
export const LANES: Lane[] = ["ai", "review", "people"];

/** Catalog keys, written out so the orphan-key guard sees them. */
export const LANE_LABEL: Record<Lane, string> = {
  ai: "laneAi",
  review: "laneReview",
  people: "lanePeople",
};
export const TODO_LABEL: Record<TodoKey, string> = {
  people: "todoPeople",
  checkers: "todoCheckers",
  bots: "todoBots",
  instructions: "todoInstructions",
};

/** HRP-1324: a step's own label where its bot is code - the lane is still
 * the AI one, its header and figures the lane's, but the step is not called
 * AI's. */
const LANE_LABEL_CODE: Record<Exclude<Lane, "people">, string> = {
  ai: "laneAiCode",
  review: "laneReviewCode",
};

/** A step's lane follows the bucket its hours go to (`coverage.bucket_of`):
 * a blocked step and one only a person can be on (out of scope) are
 * people's. A step not classified yet is in no bucket; it is drawn with
 * people, who do it today, and counts in no lane's figures. */
export function laneOf(row: Pick<CoverageStep, "mode" | "in_scope">): Lane {
  if (!row.in_scope) return "people";
  if (row.mode === "automatable") return "ai";
  if (row.mode === "draft_then_review" || row.mode === "review_required") return "review";
  return "people";
}

/** A hand override puts the step in a lane; one mode stands for each. */
export const LANE_MODE: Record<Lane, AutomationMode> = {
  ai: "automatable",
  review: "draft_then_review",
  people: "blocked_judgment",
};

/** HRP-1287: an editor drags a step to another lane. Not one out of scope -
 * it stays with people whatever its mode (`effective_mode`) - nor one not
 * split yet. */
export function canDrag(row: CoverageStep, canEdit: boolean): boolean {
  return canEdit && row.in_scope && row.verdict !== "unclassified";
}

export interface TodoContext {
  /** False on a demo sandbox (HRP-1201): a visitor has no bot to connect. */
  botsRequired: boolean;
}

function agentRow(row: CoverageStep): boolean {
  return row.verdict === "agent" && !!row.mode && CANDIDATE_MODES.includes(row.mode);
}

/** What is still open on a step, in the order the next action is picked. A
 * step waiting for its AI role asks for the role - a bot's item, or the
 * people's on a demo, which has no bots item - not for a person
 * (`coverage.summary_of` counts it the same way). HRP-1323: whether the bot
 * instruction is asked for is the backend's word (`needs_instruction`) - a
 * step whose bot already reports its runs does not ask. */
export function stepTodos(row: CoverageStep, ctx: TodoContext): TodoKey[] {
  const out: TodoKey[] = [];
  const noRole = awaitingRole(row) && !row.agent;
  const waits = row.todo === "no_owner" || row.todo === "unassigned";
  // On a demo there is no bots item: a step waiting for its role waits with
  // the people, so it is never open nowhere.
  if ((waits && !noRole) || (noRole && !ctx.botsRequired)) out.push("people");
  if (row.needs_accountable) out.push("checkers");
  // HRP-1324: code needs no bot.
  if (ctx.botsRequired && ((agentRow(row) && !row.agent?.agent_id && !codeDoes(row)) || noRole)) out.push("bots");
  if (row.needs_instruction) out.push("instructions");
  return out;
}

/** HRP-863 (decision 2026-09-21): the company put the step in an AI lane
 * by hand, nobody is assigned, and it has named no AI role and no bot yet.
 * Until it does, the step makes no claim against its word - no AI quality,
 * no "Nobody yet" - and asks for the role. */
export function awaitingRole(row: CoverageStep): boolean {
  return (
    !!row.mode_manual &&
    !!row.mode &&
    CANDIDATE_MODES.includes(row.mode) &&
    row.executors.length === 0 &&
    !row.agent?.agent_id &&
    !row.agent?.pack_manual
  );
}

type NextAction =
  | "choose_role"
  | "assign"
  | "assign_or_hire"
  | "name_checker"
  | "name_owner"
  | "connect_bot"
  | "create_instruction";

/** Catalog keys of the next-action buttons. */
export const NEXT_ACTION_LABEL: Record<NextAction, string> = {
  choose_role: "nextChooseRole",
  assign: "nextAssign",
  assign_or_hire: "nextAssignOrHire",
  name_checker: "nextNameChecker",
  name_owner: "nextNameOwner",
  connect_bot: "nextConnectBot",
  create_instruction: "nextCreateInstruction",
};

/** The one button a step's row offers: its first open item. */
export function nextAction(row: CoverageStep, ctx: TodoContext): NextAction | null {
  const first = stepTodos(row, ctx)[0];
  if (first === "people" && awaitingRole(row) && !row.agent) return "choose_role";
  if (first === "people") return row.verdict === "gap" ? "assign_or_hire" : "assign";
  if (first === "checkers") return laneOf(row) === "review" ? "name_checker" : "name_owner";
  if (first === "bots") return awaitingRole(row) && !row.agent ? "choose_role" : "connect_bot";
  if (first === "instructions") return "create_instruction";
  return null;
}

export interface FinishItem {
  key: TodoKey;
  /** The steps the item is open on, in breakdown order. */
  stepIds: string[];
  /** `bots` only: how many distinct AI roles those steps need a bot for. */
  roles: number;
}

/** The To finish items in the order the screen lists them (`TODO_KEYS`),
 * closed ones included (they have no steps). On a demo there is no bot to
 * connect, so that item is not listed at all - shown ticked, it would claim
 * a bot the visitor never connected. */
export function toFinish(steps: CoverageStep[], ctx: TodoContext): FinishItem[] {
  const keys = TODO_KEYS;
  const items: FinishItem[] = keys
    .filter((key) => key !== "bots" || ctx.botsRequired)
    .map((key) => ({ key, stepIds: [], roles: 0 }));
  const packs = new Set<string>();
  for (const row of steps)
    for (const key of stepTodos(row, ctx)) {
      items.find((i) => i.key === key)?.stepIds.push(row.step_id);
      if (key === "bots") packs.add(row.agent?.pack_id ?? row.step_id);
    }
  const bots = items.find((i) => i.key === "bots");
  if (bots) bots.roles = packs.size;
  return items;
}

/** HRP-1324: code does the step, not a model - the backend's word: the
 * step is marked so, or its bot is code. The step's chip, card and panel
 * say "Code", not "AI". */
export function codeDoes(row: CoverageStep): boolean {
  return !!row.code_does;
}

/** HRP-1324: the name of the code bot on the step; null without one. */
export function codeBotName(row: CoverageStep): string | null {
  return row.agent?.agent_category === "code" ? row.agent.agent_name : null;
}

/** HRP-1324: the code's name as the step shows it - the one typed on it,
 * else its code bot's; null when there is neither. */
export function codeName(row: CoverageStep): string | null {
  return row.code_name || codeBotName(row);
}

/** Catalog key of the lane's name as this step wears it. */
export function stepLaneLabel(row: CoverageStep, lane: Lane): string {
  return lane !== "people" && codeDoes(row) ? LANE_LABEL_CODE[lane] : LANE_LABEL[lane];
}

/** Who is on a step, as the map card and the panel say it. */
export type Who =
  | { kind: "assigned"; people: CoverageHuman[] }
  | { kind: "suggested"; person: CoverageHuman }
  | { kind: "nobody" }
  | { kind: "bot"; name: string }
  | { kind: "role"; packCode: string | null }
  | { kind: "awaiting_role" }
  | { kind: "unclassified" };

/** The person the match puts first: the sole one, else the best candidate. */
export function suggestionOf(row: CoverageStep): CoverageHuman | null {
  if (row.human && row.human.label !== "assigned") return row.human;
  return row.candidates?.[0] ?? null;
}

export function whoOf(row: CoverageStep): Who {
  if (row.executors.length > 0) return { kind: "assigned", people: row.executors };
  if (row.verdict === "unclassified") return { kind: "unclassified" };
  if (awaitingRole(row) && !row.agent) return { kind: "awaiting_role" };
  // An AI role that matches a step people do (set by hand) does not do it.
  const lane = laneOf(row);
  if (row.verdict === "agent" && row.agent && lane !== "people")
    return row.agent.agent_id && row.agent.agent_name
      ? { kind: "bot", name: row.agent.agent_name }
      : { kind: "role", packCode: row.agent.pack_code };
  const suggested = row.verdict === "human" || lane === "people" ? suggestionOf(row) : null;
  if (suggested) return { kind: "suggested", person: suggested };
  return { kind: "nobody" };
}

interface HoursSummary {
  /** People's yearly hours on the process today. */
  before: number;
  /** What stays with people once AI takes its part: checking + people-only. */
  after: number;
  checking: number;
  peopleOnly: number;
  /** Whole percent of `before` that AI frees; null without hours. */
  freedPercent: number | null;
}

export function hoursSummary(h: CoverageHours): HoursSummary {
  const after = h.to_review_after + h.stays;
  return {
    before: h.total,
    after,
    checking: h.to_review_after,
    peopleOnly: h.stays,
    freedPercent: h.total > 0 ? Math.round(((h.total - after) * 100) / h.total) : null,
  };
}

/** A step's yearly hours after AI takes its part; null without an estimate
 * and for a step not classified yet, which no figure counts. */
export function hoursAfter(row: CoverageStep): number | null {
  if (row.hours_per_year === null || row.verdict === "unclassified") return null;
  const lane = laneOf(row);
  if (lane === "ai") return 0;
  if (lane === "review") return (row.hours_per_year * (row.review_human_share ?? 0)) / 100;
  return row.hours_per_year;
}

/** Lane totals for the map's lane heads: steps, and hours before → after. */
export function laneTotals(coverage: Coverage): Record<Lane, { steps: number; before: number; after: number }> {
  const h = coverage.hours;
  // The steps behind the hours: a step not classified yet is in none.
  const count = (lane: Lane) =>
    coverage.steps.filter((s) => s.verdict !== "unclassified" && laneOf(s) === lane).length;
  return {
    ai: { steps: count("ai"), before: h.moves, after: 0 },
    review: { steps: count("review"), before: h.to_review, after: h.to_review_after },
    people: { steps: count("people"), before: h.stays, after: h.stays },
  };
}

interface PhaseGroup {
  phase: string | null;
  rows: CoverageStep[];
}

/** Consecutive steps of one phase, in breakdown order. A step without a
 * phase joins the run before it; a breakdown without phases is one group
 * with no name, which the map shows without a header. */
export function phaseGroups(rows: CoverageStep[]): PhaseGroup[] {
  const groups: PhaseGroup[] = [];
  for (const row of rows) {
    const phase = row.phase?.trim() || null;
    const last = groups.at(-1);
    if (last && (phase === null || phase === last.phase)) last.rows.push(row);
    else groups.push({ phase, rows: [row] });
  }
  return groups;
}

/** The company's bots on the steps they do today, by name, once each: the
 * bot of a step AI does or drafts (a step put with people by hand is not).
 * HRP-1324: a step code does goes by its code's name as its card shows it -
 * its hours are in the automated ones (`coverage.compute`), bot or not; a
 * code step with no name gives none, so the list may be empty while those
 * hours are not. */
export function botNames(steps: CoverageStep[]): string[] {
  return [
    ...new Set(
      steps
        .filter(agentRow)
        .flatMap((s) => {
          const name = codeDoes(s) ? codeName(s) : s.agent?.agent_id ? s.agent.agent_name : null;
          return name ? [name] : [];
        }),
    ),
  ];
}
