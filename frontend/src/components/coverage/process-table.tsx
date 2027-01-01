"use client";

// HRP-1280: the process as a table - one row per step, one button with the
// step's next action, four tiles instead of the bucket cards, and filters by
// lane. A row or its button opens the same step panel as the map.

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { LANE_LOOK, LaneIcon } from "@/components/coverage/lane-look";
import { useProcess } from "@/components/coverage/process-context";
import {
  LANES,
  LANE_LABEL,
  type Lane,
  NEXT_ACTION_LABEL,
  botNames,
  hoursAfter,
  hoursSummary,
  laneOf,
  nextAction,
  phaseGroups,
  stepLaneLabel,
  stepTodos,
  whoOf,
} from "@/components/coverage/process-lanes";
import { META_TONE, type SecondPart, SecondLine, useStepMeta, useStepSecondLine } from "@/components/coverage/step-meta";
import type { Coverage, CoverageStep, TodoKey } from "@/lib/api/work";

type Filter = "all" | Lane | "needs_person";

/** What "needs a person from you" means: someone to do or to check a step. */
function needsPerson(todos: TodoKey[]): boolean {
  return todos.includes("people") || todos.includes("checkers");
}

export function ProcessTable({
  coverage,
  focus,
  selected,
  openItems,
  onSelect,
  onOpen = onSelect,
}: {
  coverage: Coverage;
  focus: TodoKey | null;
  selected: string | null;
  /** All open items of the process, To finish's sum. */
  openItems: number;
  /** A row's click or Enter - a second one on the open step closes it. */
  onSelect: (stepId: string) => void;
  /** The next-action button: always opens its step (HRP-1294). */
  onOpen?: (stepId: string) => void;
}) {
  const t = useTranslations("coverage");
  const locale = useLocale();
  // HRP-1286: an archived process is history - the next-action buttons are
  // off and say why; a row still opens its step.
  const { archived } = useProcess();
  const metaOf = useStepMeta();
  const secondOf = useStepSecondLine();
  const [filter, setFilter] = useState<Filter>("all");
  const round = (value: number) => Math.round(value).toLocaleString(locale);
  const h = hoursSummary(coverage.hours);
  const rows = coverage.steps.map((row) => ({ row, lane: laneOf(row), todos: stepTodos(row) }));
  const shown = (r: (typeof rows)[number]) =>
    filter === "all" ? true : filter === "needs_person" ? needsPerson(r.todos) : r.lane === filter;
  const people = rows.filter((r) => needsPerson(r.todos)).length;
  const bots = botNames(coverage.steps);
  const automatedShare =
    h.before > 0 ? Math.round((coverage.hours.automated * 100) / h.before) : 0;
  const filters: { key: Filter; label: string; count: number }[] = [
    { key: "all", label: t("filterAll"), count: rows.length },
    ...LANES.map((lane) => ({
      key: lane as Filter,
      label: t(LANE_LABEL[lane]),
      count: rows.filter((r) => r.lane === lane).length,
    })),
    // HRP-1286: an archived process asks nobody for anything - the same
    // steps, named for what they lack.
    { key: "needs_person", label: t(archived ? "filterNoPerson" : "filterNeedsPerson"), count: people },
  ];
  const visible = new Set(rows.filter(shown).map((r) => r.row.step_id));
  const byId = new Map(rows.map((r) => [r.row.step_id, r]));

  return (
    <div className="space-y-4" data-testid="coverage-process-table">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Tile testId="coverage-tile-today" label={t("tileToday")} value={t("hoursValue", { hours: round(h.before) })} sub={t("tileTodaySub", { count: rows.length })} />
        <Tile
          testId="coverage-tile-with-ai"
          label={t("hoursWithAi")}
          value={t("hoursValue", { hours: round(h.after) })}
          sub={
            h.freedPercent === null
              ? ""
              : h.freedPercent > 0
                ? t("tileWithAiSub", { percent: h.freedPercent, hours: round(h.checking) })
                : h.checking > 0
                  ? t("tileWithAiChecking", { hours: round(h.checking) })
                  : ""
          }
          tone="text-indigo-800 dark:text-indigo-300"
        />
        <Tile
          testId="coverage-tile-automated"
          label={t("tileAutomated")}
          value={t("hoursValue", { hours: round(coverage.hours.automated) })}
          // HRP-1324: hours a nameless code step frees have no name to list.
          sub={
            bots.length
              ? t("tileAutomatedSub", { percent: automatedShare, bots: bots.join(", ") })
              : coverage.hours.automated > 0
                ? t("tileAutomatedShare", { percent: automatedShare })
                : t("tileAutomatedNone")
          }
        />
        <Tile
          testId="coverage-tile-open"
          label={t("tileOpen")}
          value={t("tileOpenValue", { count: openItems })}
          // "N need a person from you" is a request; the archive makes none.
          sub={archived ? "" : t("tileOpenSub", { count: people })}
          tone={openItems > 0 ? "text-orange-700 dark:text-orange-400" : undefined}
        />
      </div>

      <div className="flex flex-wrap gap-2" role="group" aria-label={t("filterLabel")}>
        {filters.map((f) => (
          <button
            key={f.key}
            type="button"
            aria-pressed={filter === f.key}
            onClick={() => setFilter(f.key)}
            className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
              filter === f.key ? "border-foreground bg-foreground text-background" : "bg-background hover:bg-muted"
            }`}
            data-testid={`coverage-filter-${f.key}`}
            data-count={f.count}
          >
            {f.label}
            <span className="opacity-70 tabular-nums">{f.count}</span>
          </button>
        ))}
      </div>

      <div className="overflow-x-auto rounded-xl border bg-card">
        <table className="w-full min-w-[44rem] border-collapse text-sm" data-testid="coverage-match-list">
          <thead>
            <tr className="border-b bg-muted/50 text-left text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
              <th className="w-8 px-3 py-2.5">{t("colNumber")}</th>
              <th className="px-3 py-2.5">{t("colStep")}</th>
              <th className="w-44 px-3 py-2.5">{t("colWhoDoes")}</th>
              <th className="w-28 px-3 py-2.5">{t("colWhoChecks")}</th>
              <th className="w-28 px-3 py-2.5">{t("colTime")}</th>
              <th className="w-40 px-3 py-2.5 text-right">{t("colNext")}</th>
            </tr>
          </thead>
          <tbody>
            {phaseGroups(coverage.steps).map((group, gi) => {
              const groupRows = group.rows.filter((r) => visible.has(r.step_id));
              if (groupRows.length === 0) return null;
              return [
                group.phase && (
                  <tr key={`phase-${gi}`} className="border-t">
                    <td colSpan={6} className="px-3 pb-1.5 pt-3 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                      {group.phase}
                    </td>
                  </tr>
                ),
                ...groupRows.map((row) => {
                  const r = byId.get(row.step_id)!;
                  return (
                    <StepRow
                      key={row.step_id}
                      row={row}
                      lane={r.lane}
                      todos={r.todos}
                      // The checker has a column of its own: the second line
                      // neither names them nor says they are missing.
                      meta={metaOf(row, r.todos)}
                      second={secondOf({ ...row, accountable: null, needs_accountable: false }, r.lane)}
                      dim={focus !== null && !r.todos.includes(focus)}
                      selected={row.step_id === selected}
                      action={nextAction(row)}
                      archived={archived}
                      round={round}
                      onSelect={() => onSelect(row.step_id)}
                      onOpen={() => onOpen(row.step_id)}
                    />
                  );
                }),
              ];
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Tile({
  testId,
  label,
  value,
  sub,
  tone,
}: {
  testId: string;
  label: string;
  value: string;
  sub: string;
  tone?: string;
}) {
  return (
    <div className="rounded-xl border bg-card px-4 py-3" data-testid={testId}>
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <p className={`mt-0.5 text-2xl font-bold tracking-tight tabular-nums ${tone ?? ""}`}>{value}</p>
      {sub && <p className="text-xs text-muted-foreground">{sub}</p>}
    </div>
  );
}

function StepRow({
  row,
  lane,
  todos,
  meta,
  second,
  dim,
  selected,
  action,
  archived,
  round,
  onSelect,
  onOpen,
}: {
  row: CoverageStep;
  lane: Lane;
  todos: TodoKey[];
  meta: { text: string; tone: keyof typeof META_TONE };
  second: SecondPart[];
  dim: boolean;
  selected: boolean;
  action: ReturnType<typeof nextAction>;
  archived: boolean;
  round: (value: number) => string;
  onSelect: () => void;
  onOpen: () => void;
}) {
  const t = useTranslations("coverage");
  const after = hoursAfter(row);
  const who = whoOf(row);
  // A step AI drafts always needs a checker, so "not needed" is the rest.
  const checker = row.accountable?.name ?? (row.needs_accountable ? null : undefined);
  return (
    <tr
      className={`cursor-pointer border-t align-top transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring ${selected ? "bg-muted" : ""} ${dim ? "opacity-30" : ""}`}
      onClick={onSelect}
      // A row without a next action still opens its step from the keyboard.
      tabIndex={0}
      onKeyDown={(e) => {
        if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) {
          e.preventDefault();
          onSelect();
        }
      }}
      data-testid={`coverage-match-row-${row.step_id}`}
      data-lane={lane}
      data-verdict={row.verdict}
      data-todo={todos.join(" ")}
      data-hire-need={row.hire_need ? "" : undefined}
    >
      <td className="px-3 py-2.5 text-muted-foreground tabular-nums">{row.position}</td>
      <td className="px-3 py-2.5 font-medium leading-snug">{row.title}</td>
      <td className="px-3 py-2.5">
        <span className="flex items-start gap-1.5">
          <span className={`mt-0.5 ${LANE_LOOK[lane].fg}`} title={t(stepLaneLabel(row, lane))}>
            <LaneIcon lane={lane} />
          </span>
          <span className="min-w-0 text-xs">
            <span className={who.kind === "assigned" ? "text-foreground" : META_TONE[meta.tone]}>{meta.text}</span>
            <SecondLine row={row} parts={second} className="block max-w-40 text-muted-foreground" />
          </span>
        </span>
      </td>
      <td className="px-3 py-2.5 text-xs">
        {checker === null ? (
          <span className="text-orange-700 dark:text-orange-400">{t("notSet")}</span>
        ) : checker === undefined ? (
          <span className="text-muted-foreground">{t("notNeeded")}</span>
        ) : (
          checker
        )}
      </td>
      <td className="whitespace-nowrap px-3 py-2.5 text-xs tabular-nums">
        {row.hours_per_year === null
          ? <span className="text-muted-foreground">{t("noHours")}</span>
          : (row.hours_lane ?? "people") === "people"
            ? t("hoursValue", { hours: round(row.hours_per_year) })
            : t("hoursBeforeAfter", { before: round(row.hours_per_year), after: round(after ?? 0) })}
      </td>
      {/* A disabled button takes no pointer: the hover - and the click, which
          opens the step - go to the cell under it, so the cell carries the
          reason for the mouse. The button carries it too, for a screen
          reader, as the other disabled buttons of the section do. */}
      <td className="px-3 py-2 text-right" title={archived && action ? t("archivedReadOnly") : undefined}>
        {action && (
          <Button
            size="sm"
            variant={todos[0] === "people" || todos[0] === "checkers" ? "default" : "outline"}
            disabled={archived}
            title={archived ? t("archivedReadOnly") : undefined}
            onClick={(e) => {
              e.stopPropagation();
              onOpen();
            }}
            data-testid={`coverage-btn-next-${row.step_id}`}
            data-action={action}
          >
            {t(NEXT_ACTION_LABEL[action])}
          </Button>
        )}
      </td>
    </tr>
  );
}
