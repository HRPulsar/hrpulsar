// HRP-822 (QA 22.10): whose figures the analytics hints describe - the scope
// the backend computed them over (`scope` on /analytics/hr-metrics), so a
// hint never promises a wider picture than the numbers under it.

export type HrScope = "workspace" | "subtree" | "own";

const SCOPES: readonly string[] = ["workspace", "subtree", "own"];
// Which scopes have a text of their own; any other scope reads the
// company-wide one. The talent-market match is reworded for one's own data
// only (QA 12.11) - a division head reads an average like everyone else.
const SCOPED_HINTS = new Map<string, readonly HrScope[]>([
  ["at_risk", ["subtree", "own"]],
  ["promoted", ["subtree", "own"]],
  ["engagement", ["subtree", "own"]],
  ["time_to_promote", ["subtree", "own"]],
  ["avg_match", ["own"]],
]);

/** The scope a response named; anything else (an older backend, a missing
 *  field) keeps today's company-wide texts. */
export function hrScope(raw: unknown): HrScope {
  return typeof raw === "string" && SCOPES.includes(raw) ? (raw as HrScope) : "workspace";
}

/** Key under `analytics` for a metric's hint at that scope. */
export function hrMetricHintKey(code: string, scope: HrScope): string {
  return SCOPED_HINTS.get(code)?.includes(scope)
    ? `hrMetricWhy_${code}_${scope}`
    : `hrMetricWhy_${code}`;
}
