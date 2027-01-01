// HRP-1280: the one place the process screen reads a step through - which
// lane it is in, who is on it, what is still open on it, and what the four
// To finish items count. The map, the table, the step panel and To finish
// all go through here, so they cannot disagree. HRP-1396: the lane, the open
// items, whether AI does the step and whether it waits for its AI role are the
// backend's words, on the row (`lane`, `open_items`, `ai_step`,
// `awaits_role`) - read here, not worked out again; the list page's counts
// (`coverage.summary_of`) come off the same rows.

import {
  TODO_KEYS,
  type AutomationMode,
  type Coverage,
  type CoverageListSummary,
  type CoverageHuman,
  type CoverageStep,
  type Lane,
  type TodoKey,
} from "@/lib/api/work";

/** The three lanes; the type is the wire's (`CoverageStep.lane`). */
export type { Lane };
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

/** A step's lane is the backend's word (`coverage.lane_of`): where its mode
 * puts it - a blocked step and one only a person can be on (out of scope)
 * are people's. Its hours may count in another (`hours_lane`, HRP-1416). A
 * step not classified yet has no lane; it is drawn with people, who do it
 * today, and counts in no lane's figures. */
export function laneOf(row: Pick<CoverageStep, "lane">): Lane {
  return row.lane ?? "people";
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

/** What is still open on a step, in the order the next action is picked -
 * the backend's word (`coverage.open_items`), which knows the demo: a step
 * waiting for its AI role asks for the role - a bot's item, or the people's
 * on a demo, which has no bots item - not for a person, and code needs no
 * bot (HRP-1324). */
export function stepTodos(row: CoverageStep): TodoKey[] {
  return row.open_items;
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
export function nextAction(row: CoverageStep): NextAction | null {
  const first = stepTodos(row)[0];
  if (first === "people" && row.awaits_role && !row.agent) return "choose_role";
  if (first === "people") return row.verdict === "gap" ? "assign_or_hire" : "assign";
  if (first === "checkers") return laneOf(row) === "review" ? "name_checker" : "name_owner";
  if (first === "bots") return row.awaits_role && !row.agent ? "choose_role" : "connect_bot";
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
    for (const key of stepTodos(row)) {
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
  return row.code_does;
}

/** A model of an AI role does the step: the backend's word (`ai_step`), and
 * not code (HRP-1324). Its steps are the role's - in the AI roles guide and in
 * a series of a bot put on them. */
export function roleStep(row: CoverageStep): boolean {
  return row.ai_step && !!row.agent?.pack_code && !codeDoes(row);
}

/** A step of the role `packId` no bot stands on: the ones a bot of the role is
 * offered to (the AI roles guide, HRP-1407's question). */
export function wantsBot(row: CoverageStep, packId: string | null): boolean {
  return roleStep(row) && row.agent?.pack_id === packId && !row.agent?.agent_id;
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
  return row.candidates[0] ?? null;
}

export function whoOf(row: CoverageStep): Who {
  if (row.executors.length > 0) return { kind: "assigned", people: row.executors };
  if (row.verdict === "unclassified") return { kind: "unclassified" };
  if (row.awaits_role && !row.agent) return { kind: "awaiting_role" };
  // An AI role that matches a step people do (set by hand) does not do it.
  const lane = laneOf(row);
  if (row.ai_step && row.agent)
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
  /** What stays with people once AI takes its part: checking, and the
   * steps people do - one of an AI lane with no AI role too (HRP-1416). */
  after: number;
  checking: number;
  peopleOnly: number;
  /** Whole percent of `before` that AI frees; null without hours. */
  freedPercent: number | null;
}

export function hoursSummary(h: CoverageListSummary["hours"]): HoursSummary {
  const after = h.to_review_after + h.stays;
  return {
    before: h.total,
    after,
    checking: h.to_review_after,
    peopleOnly: h.stays,
    freedPercent: h.total > 0 ? Math.round(((h.total - after) * 100) / h.total) : null,
  };
}

/** A step's yearly hours after AI takes its part, by the lane they count in
 * (`hours_lane`); null without an estimate and for a step not classified
 * yet, which no figure counts. */
export function hoursAfter(row: CoverageStep): number | null {
  if (row.hours_per_year === null || row.verdict === "unclassified") return null;
  if (row.hours_lane === "ai") return 0;
  if (row.hours_lane === "review") return (row.hours_per_year * (row.review_human_share ?? 0)) / 100;
  return row.hours_per_year;
}

/** Lane totals for the map's lane heads: steps, and hours before → after. A
 * step of an AI lane with no AI role is one of its steps, and its hours are
 * among the people's (HRP-1416). */
export function laneTotals(coverage: Coverage): Record<Lane, { steps: number; before: number; after: number }> {
  const h = coverage.hours;
  // The steps drawn in the lane; one not classified yet is not counted.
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
        .filter((s) => s.ai_step)
        .flatMap((s) => {
          const name = codeDoes(s) ? codeName(s) : s.agent?.agent_id ? s.agent.agent_name : null;
          return name ? [name] : [];
        }),
    ),
  ];
}
