"use client";

// HRP-1322: the Pipeline view - the people of the vacancy by funnel stage.
// It draws the rows the decisions table holds and moves them through the
// table's own handler, so the two views are one state and cannot drift.

import { useEffectEvent, useLayoutEffect, useMemo, useRef } from "react";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { Badge } from "@/components/ui/badge";
import { BADGE_OUTLINE } from "@/lib/badge-tones";
import { cn } from "@/lib/utils";
import type {
  CandidateVacancyEnrichedRow,
  VacancyStage,
} from "@/lib/recruitment-types";
import { ScoreAction, StageSelect, formatOnScale } from "./candidacy-actions";
import { DecisionMissingNote, DecisionStatusBadge } from "./decision-status";

interface FunnelKanbanProps {
  vacancyId: string;
  stages: VacancyStage[];
  rows: CandidateVacancyEnrichedRow[];
  /** Counts the picks of a status filter, the one already on included:
   * each pick brings the board to its first column with someone in it. */
  filterPicks: number;
  canMoveStage: boolean;
  disabledReason?: string | null;
  /** A save of this row is on its way: its controls wait for the answer. */
  isBusy: (rowId: string) => boolean;
  onStageSelected: (row: CandidateVacancyEnrichedRow, stageId: string) => void;
  onScore: (row: CandidateVacancyEnrichedRow) => void;
}

const UNASSIGNED = "__unassigned__";

export function FunnelKanban({
  vacancyId,
  stages,
  rows,
  filterPicks,
  canMoveStage,
  disabledReason,
  isBusy,
  onStageSelected,
  onScore,
}: FunnelKanbanProps) {
  const t = useTranslations("recruitment");
  const locale = useLocale();
  const sortedStages = useMemo(
    () => [...stages].sort((a, b) => a.sort_order - b.sort_order),
    [stages],
  );

  const rowsByStage = useMemo(() => {
    const map = new Map<string, CandidateVacancyEnrichedRow[]>(
      sortedStages.map((s) => [s.id, []]),
    );
    // Someone whose stage left the funnel still has to be on the board.
    map.set(UNASSIGNED, []);
    for (const row of rows) {
      const key = row.stage_id && map.has(row.stage_id) ? row.stage_id : UNASSIGNED;
      map.get(key)!.push(row);
    }
    return map;
  }, [sortedStages, rows]);

  const columns = useMemo(() => {
    const list = sortedStages.map((s) => ({
      id: s.id,
      name: s.name,
      rows: rowsByStage.get(s.id) ?? [],
    }));
    const unassigned = rowsByStage.get(UNASSIGNED) ?? [];
    if (unassigned.length > 0) {
      list.push({ id: UNASSIGNED, name: t("funnelUnassigned"), rows: unassigned });
    }
    return list;
  }, [sortedStages, rowsByStage, t]);

  // HRP-1322 (QA 21.12): the board is wider than the screen, and the people
  // can sit far to the right - "Closed" in Hired and Rejected, anyone past
  // the first stages under "All". The board opens at the first column with
  // a card - already there when first painted, no ride from the left - and
  // every pick of a filter, the same one again too, glides it there; with
  // no card it stays. Only the board scrolls, sideways.
  const boardRef = useRef<HTMLDivElement>(null);
  const columnEls = useRef(new Map<string, HTMLElement>());
  const opened = useRef(false);
  const scrollToPeople = useEffectEvent(() => {
    const glide = opened.current;
    opened.current = true;
    const board = boardRef.current;
    const first = columns.find((c) => c.rows.length > 0);
    const column = first && columnEls.current.get(first.id);
    if (!board || !column) return;
    const shift =
      column.getBoundingClientRect().left - board.getBoundingClientRect().left;
    if (shift === 0) return;
    const left = board.scrollLeft + shift;
    // `scroll-smooth` on the board animates a pick, unless motion is
    // reduced; "instant" overrides it for the opening.
    if (glide) board.scrollLeft = left;
    else board.scrollTo({ left, behavior: "instant" });
  });
  useLayoutEffect(() => {
    scrollToPeople();
  }, [filterPicks]);

  if (sortedStages.length === 0) {
    return (
      <div
        data-testid="recruitment-kanban"
        className="flex items-center justify-center rounded-lg border border-dashed p-8 text-sm text-muted-foreground"
      >
        {t("funnelNoStages")}
      </div>
    );
  }

  return (
    <div
      ref={boardRef}
      data-testid="recruitment-kanban"
      className="overflow-x-auto motion-safe:scroll-smooth"
    >
      <div className="flex items-start gap-3 pb-2">
        {columns.map((column) => (
          <section
            key={column.id}
            ref={(el) => {
              if (!el) return;
              columnEls.current.set(column.id, el);
              return () => {
                columnEls.current.delete(column.id);
              };
            }}
            className="flex w-64 shrink-0 flex-col rounded-xl border bg-muted/30"
            data-testid={`kanban-column-${column.id}`}
            aria-label={column.name}
          >
            <header className="flex items-center gap-2 border-b px-3 py-2.5">
              <h3 className="text-sm font-semibold">{column.name}</h3>
              <span
                className="ml-auto text-xs tabular-nums text-muted-foreground"
                data-testid={`kanban-column-${column.id}-count`}
              >
                {column.rows.length}
              </span>
            </header>
            <div className="flex flex-col gap-2 p-2">
              {column.rows.length === 0 && (
                <p className="py-4 text-center text-xs text-muted-foreground">
                  {t("funnelNoCandidates")}
                </p>
              )}
              {column.rows.map((row) => {
                const href = `/recruitment/candidates/${row.candidate_id}?vacancyId=${vacancyId}`;
                return (
                  <article
                    key={row.id}
                    className="space-y-2 rounded-lg border bg-background p-3"
                    data-testid={`kanban-card-${row.id}`}
                  >
                    <div className="space-y-1">
                      {/* QA 21.12: the name is the way to the candidate page;
                          the card has no separate "Open". */}
                      <Link
                        href={href}
                        className="block text-sm font-medium hover:underline"
                        data-testid={`kanban-card-${row.id}-open`}
                      >
                        {row.candidate_name}
                      </Link>
                      {row.is_employee && (
                        <Badge
                          variant="outline"
                          className={cn("border text-[10px]", BADGE_OUTLINE.indigo)}
                        >
                          {t("internalCandidateBadge")}
                        </Badge>
                      )}
                    </div>
                    <div>
                      <DecisionStatusBadge
                        status={row.decision_status}
                        testId={`kanban-card-${row.id}-status`}
                      />
                      <DecisionMissingNote
                        row={row}
                        testId={`kanban-card-${row.id}-missing`}
                      />
                    </div>
                    <div className="text-xs text-muted-foreground">
                      <p>
                        {t("pipelineCardScores", {
                          ai: formatOnScale(row.ai_score_on_scale, row.scale_max, locale),
                          manager: formatOnScale(row.manager_score, row.scale_max, locale),
                        })}
                      </p>
                      <ScoreAction
                        row={row}
                        canScore={canMoveStage}
                        lockedReason={disabledReason ?? null}
                        onScore={onScore}
                        testId={`kanban-card-${row.id}-score-btn`}
                      />
                    </div>
                    <StageSelect
                      row={row}
                      stages={sortedStages}
                      disabled={!canMoveStage || isBusy(row.id)}
                      disabledReason={disabledReason}
                      onSelect={onStageSelected}
                      testId={`kanban-card-${row.id}-stage-select`}
                      className="w-full"
                    />
                  </article>
                );
              })}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
