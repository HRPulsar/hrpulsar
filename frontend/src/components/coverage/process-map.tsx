"use client";

// HRP-1280: the process as a map - steps top to bottom, grouped by phase,
// each in the lane its hours go to. A card says who is on the step or what
// is missing; a click opens the step panel. With a To finish item on, the
// steps it is open on stay lit and the rest fade.

import { useLocale, useTranslations } from "next-intl";

import { ActionDot, LANE_LOOK, LaneIcon } from "@/components/coverage/lane-look";
import {
  LANES,
  LANE_LABEL,
  type Lane,
  type TodoContext,
  laneOf,
  laneTotals,
  phaseGroups,
  stepTodos,
} from "@/components/coverage/process-lanes";
import { META_TONE, useStepMeta } from "@/components/coverage/step-meta";
import type { Coverage, TodoKey } from "@/lib/api/work";

export function ProcessMap({
  coverage,
  ctx,
  focus,
  selected,
  onSelect,
}: {
  coverage: Coverage;
  ctx: TodoContext;
  focus: TodoKey | null;
  selected: string | null;
  onSelect: (stepId: string) => void;
}) {
  const t = useTranslations("coverage");
  const locale = useLocale();
  const metaOf = useStepMeta();
  const totals = laneTotals(coverage);
  const round = (value: number) => Math.round(value).toLocaleString(locale);
  const groups = phaseGroups(coverage.steps);
  const grid = "grid grid-cols-[2.25rem_repeat(3,minmax(11rem,1fr))]";

  const laneSub = (lane: Lane) => {
    const { steps, before, after } = totals[lane];
    if (lane === "people") return t("laneSubPeople", { count: steps, hours: round(before) });
    return t("laneSub", { count: steps, before: round(before), after: round(after) });
  };

  return (
    // Wide enough for three lanes; narrower screens scroll inside the card.
    <div className="overflow-x-auto rounded-xl border bg-card" data-testid="coverage-map">
      <div className="min-w-[38rem]" data-testid="coverage-match-list">
        <div className={`${grid} border-b`}>
          <div />
          {LANES.map((lane, i) => (
            <div
              key={lane}
              className={`px-3 py-2.5 ${LANE_LOOK[lane].stripe} ${i ? "border-l" : ""}`}
              data-testid={`coverage-lane-${lane}`}
              data-steps={totals[lane].steps}
            >
              <p className={`flex items-center gap-1.5 text-sm font-semibold ${LANE_LOOK[lane].fg}`}>
                <LaneIcon lane={lane} />
                {t(LANE_LABEL[lane])}
              </p>
              <p className="mt-0.5 text-xs text-muted-foreground tabular-nums">{laneSub(lane)}</p>
            </div>
          ))}
        </div>
        {groups.map((group, gi) => (
          <div key={`${gi}-${group.phase ?? ""}`} data-testid="coverage-map-phase" data-phase={group.phase ?? ""}>
            {group.phase && (
              <p className={`px-3.5 pb-1.5 pt-3 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground ${gi ? "border-t" : ""}`}>
                {group.rows.length === 1
                  ? t("phaseHeaderOne", { phase: group.phase, position: group.rows[0].position })
                  : t("phaseHeader", {
                      phase: group.phase,
                      from: group.rows[0].position,
                      to: group.rows[group.rows.length - 1].position,
                    })}
              </p>
            )}
            {group.rows.map((row) => {
              const lane = laneOf(row);
              const todos = stepTodos(row, ctx);
              const meta = metaOf(row, lane, todos);
              const dim = focus !== null && !todos.includes(focus);
              const isSelected = row.step_id === selected;
              const nobody = meta.tone === "nobody";
              return (
                <div key={row.step_id} className={grid}>
                  <div className="pr-1.5 pt-4 text-right text-xs text-muted-foreground tabular-nums">{row.position}</div>
                  {LANES.map((cell, i) => (
                    <div key={cell} className={`px-2 py-1 ${LANE_LOOK[cell].stripe} ${i ? "border-l" : ""}`}>
                      {cell === lane && (
                        <button
                          type="button"
                          onClick={() => onSelect(row.step_id)}
                          aria-pressed={isSelected}
                          className={`flex w-full flex-col gap-1.5 rounded-lg border px-3 py-2 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                            nobody
                              ? "border-dashed border-rose-300 bg-rose-50 dark:border-rose-800 dark:bg-rose-950/40"
                              : `${LANE_LOOK[lane].card} bg-background`
                          } ${isSelected ? "ring-2 ring-foreground" : "shadow-sm hover:shadow"} ${dim ? "opacity-30" : ""}`}
                          data-testid={`coverage-match-row-${row.step_id}`}
                          data-lane={lane}
                          data-verdict={row.verdict}
                          data-todo={todos.join(" ")}
                          data-hire-need={row.hire_need ? "" : undefined}
                        >
                          <span className="flex justify-between gap-2">
                            <span className="text-sm font-medium leading-snug">{row.title}</span>
                            {row.hours_per_year !== null && (
                              <span className="whitespace-nowrap pt-0.5 text-[11px] text-muted-foreground tabular-nums">
                                {t("hoursValue", { hours: round(row.hours_per_year) })}
                              </span>
                            )}
                          </span>
                          <span className={`flex items-center gap-1.5 text-xs ${META_TONE[meta.tone]}`}>
                            {todos.length > 0 && !nobody && <ActionDot />}
                            {meta.text}
                          </span>
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
}
