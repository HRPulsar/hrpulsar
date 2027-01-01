"use client";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { toast } from "sonner";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Loader2,
  Sparkles,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { ApiError, api } from "@/lib/api";
import { usePermissions } from "@/hooks/use-permissions";
import { formatDate } from "@/lib/date-format";
import { formatScore } from "@/lib/recruitment-helpers";
import { cn } from "@/lib/utils";
import { BADGE_OUTLINE } from "@/lib/badge-tones";
import { labelForRound } from "@/lib/manager-assessment-rounds";
import { AiVerdictBadge } from "./ai-verdict-badge";
import {
  ScoreAction,
  StageSelect,
  formatOnScale,
  stageToneFor,
  useCandidacyActions,
} from "./candidacy-actions";
import {
  DecisionMissingNote,
  DecisionStatusBadge,
  decisionBucket,
  type DecisionBucket,
} from "./decision-status";
import { FunnelKanban } from "./funnel-kanban";
import { AI_ANALYSIS_PRICING } from "@/lib/recruitment-types";
import type {
  BulkAnalyzeResponse,
  CandidateVacancyEnrichedRow,
  VacancyStage,
} from "@/lib/recruitment-types";

// HRP-267 — Sort-control state.
type SortBy = "manager" | "ai" | "custom";
type SortDir = "asc" | "desc";

const SORT_LS_PREFIX = "hrp:vacancy-candidates:sort:";

// HRP-274 introduced a raw/normalized units toggle on the AI column.
// HRP-662 retired the control: "0.92" and "4.6" are the same fact in two
// unit systems, and picking between them is not a hiring decision. The
// table shows the % match — the one number that is directly comparable
// with the manager side — and keeps the tenant-scale normalized score in
// the cell tooltip, or as the value itself when the row has no % match.
// HRP-710: with the toggle gone both call sites asked for the same view,
// so the parameter went with it.
export function formatAiScore(
  row: Pick<CandidateVacancyEnrichedRow, "ai_score_normalized">,
  locale: string,
): string {
  // Tenant assessment scale (e.g. 0..5) — one decimal matches how
  // manager scores render.
  return formatScore(row.ai_score_normalized, locale);
}

function readPersistedSort(vacancyId: string): {
  by: SortBy;
  dir: SortDir;
} | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(SORT_LS_PREFIX + vacancyId);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (
      (parsed.by === "manager" ||
        parsed.by === "ai" ||
        parsed.by === "custom") &&
      (parsed.dir === "asc" || parsed.dir === "desc")
    ) {
      return parsed;
    }
  } catch {
    /* corrupted entry — fall back to default */
  }
  return null;
}

function persistSort(
  vacancyId: string,
  value: { by: SortBy; dir: SortDir },
): void {
  if (typeof window === "undefined") return;
  window.localStorage.setItem(
    SORT_LS_PREFIX + vacancyId,
    JSON.stringify(value),
  );
}

// HRP-1322 — Decisions (the table) or Pipeline (the board) over the same
// rows. One choice for every vacancy, kept the way the sort is.
type CandidatesView = "decisions" | "pipeline";

const VIEW_LS_KEY = "hrp:vacancy-candidates:view";

function readPersistedView(): CandidatesView {
  if (typeof window === "undefined") return "decisions";
  try {
    return window.localStorage.getItem(VIEW_LS_KEY) === "pipeline"
      ? "pipeline"
      : "decisions";
  } catch {
    return "decisions";
  }
}

// The enriched endpoint pages at 50 by default; both views have to hold
// everyone on the vacancy, so the table asks for the endpoint's maximum.
// ponytail: a vacancy past 200 people shows the first 200 (terminal stages
// sort last, so those are cut first) under a line that says so; page the
// enriched read if a vacancy ever holds that many in earnest.
const ROWS_LIMIT = 200;

type BucketFilter = "all" | DecisionBucket;

// The status filter of a vacancy, kept per vacancy the way its sort is, so
// Back from a candidate lands on the same narrowed list.
const BUCKET_LS_PREFIX = "hrp:vacancy-candidates:bucket:";

function readPersistedBucket(vacancyId: string): BucketFilter {
  if (typeof window === "undefined") return "all";
  try {
    const raw = window.localStorage.getItem(BUCKET_LS_PREFIX + vacancyId);
    return raw === "decide" || raw === "waiting" || raw === "closed"
      ? raw
      : "all";
  } catch {
    return "all";
  }
}

const BUCKET_FILTERS: { value: BucketFilter; labelKey: string }[] = [
  { value: "all", labelKey: "decisionsFilterAll" },
  { value: "decide", labelKey: "decisionsFilterDecide" },
  { value: "waiting", labelKey: "decisionsFilterWaiting" },
  { value: "closed", labelKey: "decisionsFilterClosed" },
];

function formatPercent(value: number | null | undefined, locale: string): string {
  if (value === null || value === undefined) return "—";
  return `${formatScore(value, locale)}%`;
}

interface VacancyCandidatesTableProps {
  vacancyId: string;
  reloadToken: number;
  /** How many people the vacancy holds, as the page knows it - the read
   * stops at ROWS_LIMIT, so past it the rows do not say. */
  total?: number;
  /** The count the rows prove - the length of a read that was not cut -
   * or ``null`` when the read was cut and the count has to be asked for. */
  onRowCountChange?: (count: number | null) => void;
  /** HRP-836: a closed or cancelled vacancy's funnel is read-only. */
  readOnly?: boolean;
}

// HRP-493: how often the table re-reads itself while an analysis is
// running. Matches the Interviews block, which polls its own statuses
// on the same cadence.
const ANALYSIS_POLL_MS = 5000;

export function VacancyCandidatesTable({
  vacancyId,
  reloadToken,
  total,
  onRowCountChange,
  readOnly = false,
}: VacancyCandidatesTableProps) {
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  // HRP-830: moving a candidate through the funnel is evaluation (`manage`
  // or the hiring manager); removing one and the bulk AI run are `manage`.
  const { canManageSection, canEvaluateCandidates } = usePermissions();
  const canManage = canManageSection("recruitment") && !readOnly;
  const canMoveStage = canEvaluateCandidates && !readOnly;
  // HRP-1322: whoever cannot act still sees the controls, with the reason.
  const actionsLockedReason = canMoveStage
    ? null
    : readOnly
      ? t("decisionLockedVacancyClosed")
      : t("decisionLockedNoAccess");
  const [rows, setRows] = useState<CandidateVacancyEnrichedRow[]>([]);
  const [stages, setStages] = useState<VacancyStage[]>([]);
  const [loading, setLoading] = useState(true);
  const [view, setView] = useState<CandidatesView>(readPersistedView);
  const [bucket, setBucket] = useState<BucketFilter>(() =>
    readPersistedBucket(vacancyId),
  );
  // Every pick of a filter, the one already on included - the board scrolls
  // to its people on each, and setting the same bucket alone renders nothing.
  const [bucketPicks, setBucketPicks] = useState(0);
  // HRP-181 REDO #1: confirm before detaching a candidate from the vacancy.
  const [deleting, setDeleting] = useState<{
    cvId: string;
    candidateName: string;
  } | null>(null);
  // The last read stopped at its limit and the vacancy holds more than
  // is shown - still so after a removal takes the rows under the limit.
  const [cut, setCut] = useState(false);
  const truncated = cut && total !== undefined && total > rows.length;

  // ``silent`` is for the HRP-493 poll below: a background re-read must
  // not raise the loading state (the table would blank out every five
  // seconds) and must not toast, or one flaky tick stacks an error
  // notification on the recruiter every five seconds.
  //
  // Only the newest read lands - read against read. What it says about a
  // row is merged with the row on screen and the higher ``version`` wins:
  // a read that left before a PATCH answers with the old row and the saved
  // one stays, a read after a 412 brings the server's newer one. A row
  // removed here stays removed whatever a read that left before says.
  const loadSeq = useRef(0);
  const removed = useRef(new Set<string>());
  // The count callback is told when a read lands; it is no reason to read.
  // A page passing a new function on each render must not re-read the
  // table (and a draft vacancy re-read on the count must not loop). Set in
  // a layout effect: a read landing between a render and its effects
  // reports to the callback of that render, not the one before.
  const rowCountChanged = useRef(onRowCountChange);
  useLayoutEffect(() => {
    rowCountChanged.current = onRowCountChange;
  }, [onRowCountChange]);
  // Whether the last read stopped at the limit - the poll asks for the
  // count only when the list has just grown to it.
  const wasCut = useRef(false);
  const load = useCallback(
    async (silent = false) => {
      const seq = ++loadSeq.current;
      try {
        if (!silent) setLoading(true);
        const [list, funnel] = await Promise.all([
          api.get<CandidateVacancyEnrichedRow[]>(
            `/recruitment/vacancies/${vacancyId}/candidates/enriched?limit=${ROWS_LIMIT}`,
          ),
          api.get<VacancyStage[]>(
            `/recruitment/vacancies/${vacancyId}/funnel-stages`,
          ),
        ]);
        if (seq !== loadSeq.current) return;
        const fresh = list.filter((r) => !removed.current.has(r.id));
        setRows((prev) => {
          const shown = new Map(prev.map((r) => [r.id, r]));
          return fresh.map((r) => {
            const held = shown.get(r.id);
            return held && held.version > r.version ? held : r;
          });
        });
        setStages(funnel);
        const isCut = list.length >= ROWS_LIMIT;
        setCut(isCut);
        // A read cut at the limit does not know the total: it is asked for.
        // The background poll asks once, when the list has just grown to the
        // limit, not on every tick while it stays there - that would be a
        // vacancy read every five seconds for a count that rarely moves.
        if (!isCut) rowCountChanged.current?.(fresh.length);
        else if (!silent || !wasCut.current) rowCountChanged.current?.(null);
        wasCut.current = isCut;
      } catch (err) {
        if (seq !== loadSeq.current) return;
        if (!silent) {
          toast.error(
            err instanceof Error
              ? err.message
              : t("candidatesTableLoadFailed"),
          );
        }
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [vacancyId, t],
  );

  useEffect(() => {
    load();
  }, [load, reloadToken]);

  // HRP-493 REDO: a row showing "Analyzing…" kept showing it after the
  // run had finished — the table is fetched once and nothing told it the
  // verdict had landed, so only F5 cleared it. Poll while at least one
  // row has a run in flight and stop as soon as none does.
  //
  // ``ai_analysis_in_progress`` is derived server-side from the status
  // of the AIAnalysisRun — the same row AI Insights reads to decide it
  // is still working — so the two surfaces flip on the same fact rather
  // than on two guesses that can drift apart.
  const analysisInFlight = rows.some((r) => r.ai_analysis_in_progress);
  useEffect(() => {
    if (!analysisInFlight) return;
    const timer = setInterval(() => {
      // Nobody is watching a hidden tab; don't keep the backend busy.
      if (document.visibilityState === "visible") void load(true);
    }, ANALYSIS_POLL_MS);
    return () => clearInterval(timer);
  }, [analysisInFlight, load]);

  // HRP-1322: one set of short actions for both views - the row the server
  // answers with replaces the one in state, so the table and the board show
  // the new stage, score and status at once.
  const replaceRow = useCallback((updated: CandidateVacancyEnrichedRow) => {
    setRows((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
  }, []);
  const reload = useCallback(() => void load(), [load]);
  const actions = useCandidacyActions({
    rows,
    stages,
    onUpdated: replaceRow,
    onStale: reload,
  });
  const onStageSelected = actions.selectStage;

  const selectBucket = useCallback(
    (next: BucketFilter) => {
      setBucket(next);
      setBucketPicks((n) => n + 1);
      try {
        // Only a narrowed list is remembered; "all" is no entry at all.
        if (next === "all")
          window.localStorage.removeItem(BUCKET_LS_PREFIX + vacancyId);
        else window.localStorage.setItem(BUCKET_LS_PREFIX + vacancyId, next);
      } catch {
        /* the filter just does not outlive the page */
      }
    },
    [vacancyId],
  );

  const selectView = useCallback((next: CandidatesView) => {
    setView(next);
    try {
      window.localStorage.setItem(VIEW_LS_KEY, next);
    } catch {
      /* the choice just does not outlive the page */
    }
  }, []);

  const confirmDelete = useCallback(async () => {
    if (!deleting) return;
    try {
      await api.delete(`/recruitment/candidate-vacancies/${deleting.cvId}`);
      removed.current.add(deleting.cvId);
      setRows((prev) => prev.filter((r) => r.id !== deleting.cvId));
      onRowCountChange?.(cut ? null : rows.length - 1);
      toast.success(
        t("candidatesTableToastRemoved", { name: deleting.candidateName }),
      );
    } catch (err) {
      toast.error(
        err instanceof Error
          ? err.message
          : t("candidatesTableRemoveFailed"),
      );
    } finally {
      setDeleting(null);
    }
  }, [cut, deleting, onRowCountChange, rows.length, t]);

  // HRP-204 — bulk resume-only analyze. Recruiter / Admin gate is
  // enforced server-side; we still hide the bar when no row qualifies.
  const eligibleRows = useMemo(
    () =>
      rows.filter(
        (r) =>
          r.ai_verdict === "pending" &&
          r.ai_readiness === "resume_only",
      ),
    [rows],
  );

  // HRP-267 — sort-control state. URL beats localStorage so a shared
  // link reproduces the exact view the sender saw; localStorage is the
  // per-tenant default once the user opens the vacancy fresh.
  const router = useRouter();
  const searchParams = useSearchParams();
  const initialSort = useMemo<{ by: SortBy; dir: SortDir }>(() => {
    const urlBy = searchParams.get("sort");
    const urlDir = searchParams.get("dir");
    if (urlBy === "manager" || urlBy === "ai" || urlBy === "custom") {
      return {
        by: urlBy,
        dir: urlDir === "asc" ? "asc" : "desc",
      };
    }
    return readPersistedSort(vacancyId) ?? { by: "manager", dir: "desc" };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [vacancyId]);
  const [sortBy, setSortBy] = useState<SortBy>(initialSort.by);
  const [sortDir, setSortDir] = useState<SortDir>(initialSort.dir);
  // Persist whenever the user changes the sort, and reflect it in the
  // URL without scrolling the page.
  //
  // Two subtleties from the HRP-267 wave-review:
  // 1. ``searchParams`` is intentionally not in the deps — including it
  //    would re-run on every parent re-render. To avoid stale-snapshot
  //    clobbering of unrelated params we read from
  //    ``window.location.search`` *inside* the effect.
  // 2. We skip the initial-mount write when the URL + localStorage
  //    already match the in-memory state — otherwise a clean
  //    ``/vacancy/{id}`` deep link gets two new ``?sort=&dir=`` params
  //    on every open and pollutes browser history.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const current = new URLSearchParams(window.location.search);
    const desiredBy = sortBy;
    const desiredDir = sortDir;
    const urlMatches =
      current.get("sort") === desiredBy && current.get("dir") === desiredDir;
    const persisted = readPersistedSort(vacancyId);
    const persistedMatches =
      persisted?.by === desiredBy && persisted?.dir === desiredDir;
    if (!persistedMatches) {
      persistSort(vacancyId, { by: desiredBy, dir: desiredDir });
    }
    if (!urlMatches) {
      current.set("sort", desiredBy);
      current.set("dir", desiredDir);
      router.replace(`?${current.toString()}`, { scroll: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [vacancyId, sortBy, sortDir]);

  // Terminal stages live at the bottom regardless of which side the
  // recruiter sorts by — same posture as the backend default.
  const sortedRows = useMemo(() => {
    if (sortBy === "custom") return rows;
    const sign = sortDir === "asc" ? 1 : -1;
    const isTerminal = (s: string | null | undefined): boolean =>
      s === "terminal_positive" ||
      s === "terminal_negative" ||
      // ``terminal_neutral`` (default ``withdrew`` stage) also counts —
      // a withdrawn candidate should not float to the top of an active
      // funnel just because she had a strong manager score.
      s === "terminal_neutral";
    return [...rows].sort((a, b) => {
      const aTerminal = isTerminal(a.stage?.stage_type);
      const bTerminal = isTerminal(b.stage?.stage_type);
      if (aTerminal !== bTerminal) return aTerminal ? 1 : -1;
      // A score typed into the short dialog reaches no competence cell, so
      // it has no ``manager_percent``; its own "% of scale" sorts with it.
      const value = (row: CandidateVacancyEnrichedRow): number | null =>
        sortBy === "manager"
          ? (row.manager_percent ?? row.manager_score_percent ?? null)
          : (row.ai_percent ?? null);
      const av = value(a);
      const bv = value(b);
      if (av === null && bv === null) {
        return (
          new Date(b.added_at).getTime() - new Date(a.added_at).getTime()
        );
      }
      if (av === null) return 1; // nulls last
      if (bv === null) return -1;
      return sign * (av - bv);
    });
  }, [rows, sortBy, sortDir]);

  // The status filter narrows both views alike - they always hold the
  // same people.
  const bucketCounts = useMemo(() => {
    const counts = { all: rows.length, decide: 0, waiting: 0, closed: 0 };
    for (const row of rows) counts[decisionBucket(row.decision_status)] += 1;
    return counts;
  }, [rows]);
  const visibleRows = useMemo(
    () =>
      bucket === "all"
        ? sortedRows
        : sortedRows.filter(
            (row) => decisionBucket(row.decision_status) === bucket,
          ),
    [bucket, sortedRows],
  );

  if (loading && rows.length === 0) {
    return (
      <div
        className="flex items-center justify-center py-8 text-sm text-muted-foreground"
        data-testid="vacancy-candidates-table-loading"
      >
        <Loader2 className="mr-2 size-4 animate-spin" />{" "}
        {t("candidatesTableLoading")}
      </div>
    );
  }

  if (rows.length === 0) {
    return (
      <p
        className="py-6 text-center text-sm text-muted-foreground"
        data-testid="vacancy-candidates-table-empty"
      >
        {t("candidatesTableEmpty")}
      </p>
    );
  }

  return (
    <>
      {canManage && (
        <BulkAnalyzeBar
          vacancyId={vacancyId}
          eligibleRows={eligibleRows}
          onDone={() => void load()}
        />
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pb-2">
        <div
          className="inline-flex rounded-md bg-muted p-0.5"
          role="group"
          aria-label={t("candidatesViewLabel")}
          data-testid="vacancy-candidates-view-switch"
        >
          <ViewButton
            value="decisions"
            label={t("candidatesViewDecisions")}
            active={view === "decisions"}
            onSelect={selectView}
          />
          <ViewButton
            value="pipeline"
            label={t("candidatesViewPipeline")}
            active={view === "pipeline"}
            onSelect={selectView}
          />
        </div>
        <div
          className="flex flex-wrap items-center gap-1 text-xs"
          role="group"
          aria-label={t("columnStatus")}
          data-testid="vacancy-candidates-status-filter"
        >
          {BUCKET_FILTERS.map(({ value, labelKey }) => (
            <SortButton
              key={value}
              value={value}
              label={t(labelKey, { count: bucketCounts[value] })}
              testid={`vacancy-candidates-status-filter-${value}`}
              active={bucket === value}
              onSelect={selectBucket}
            />
          ))}
        </div>
      </div>
      {/* Whoever cannot act reads why once, above the list, not only in
          the tooltip of each locked control. */}
      {actionsLockedReason && (
        <p
          className="pb-2 text-xs text-muted-foreground"
          data-testid="vacancy-candidates-locked"
        >
          {actionsLockedReason}
        </p>
      )}
      {truncated && (
        <p
          className="pb-2 text-xs text-muted-foreground"
          data-testid="vacancy-candidates-truncated"
        >
          {t("candidatesTableTruncated", { shown: rows.length, total })}
        </p>
      )}
      {view === "pipeline" ? (
        <FunnelKanban
          vacancyId={vacancyId}
          stages={stages}
          rows={visibleRows}
          filterPicks={bucketPicks}
          canMoveStage={canMoveStage}
          disabledReason={actionsLockedReason}
          isBusy={actions.isBusy}
          onStageSelected={onStageSelected}
          onScore={actions.openScore}
        />
      ) : (
        <>
          <SortControl
            sortBy={sortBy}
            sortDir={sortDir}
            onChange={(by, dir) => {
              setSortBy(by);
              setSortDir(dir);
            }}
          />
          {visibleRows.length === 0 && (
            <p
              className="py-6 text-center text-sm text-muted-foreground"
              data-testid="vacancy-candidates-filter-empty"
            >
              {t("decisionsFilterEmpty")}
            </p>
          )}
          {/* Desktop ≥ md: 10 columns — HRP-662 dropped the AI DATA one.
              HRP-1322: the queue status sits under the name, so the table
              is no wider than it was. */}
          <div
            className={
              visibleRows.length === 0
                ? "hidden"
                : "@container hidden md:block overflow-x-auto rounded-md border"
            }
            data-testid="vacancy-candidates-table"
          >
            {/* HRP-1331: the table fits its box from 768 px up, sidebar
                open, in every language - no horizontal scroll. As the box
                narrows the secondary columns go first: Added, Exp., Last
                position, then Divergence (the amber score cells and the
                "Scores diverge" status still say it). The widths are the
                columns' measured minimum in ru, the widest, plus a margin. */}
            <table className="w-full text-sm">
              <thead className="bg-muted/50 text-left text-xs uppercase tracking-wide text-muted-foreground">
                <tr>
                  <th className="px-2 py-2 font-medium">{tc("candidate")}</th>
                  <th className={cn("px-2 py-2 font-medium", HIDE_LAST_POSITION)}>
                    {t("candidatesTableColLastPosition")}
                  </th>
                  <th className={cn("px-2 py-2 text-right font-medium", HIDE_EXP)}>
                    {t("candidatesTableColExp")}
                  </th>
                  <th className="px-2 py-2 font-medium">
                    {t("candidatesTableColStage")}
                  </th>
                  {/* HRP-662: each of the three comparison columns says what
                      its number is. Two of them are % of the vacancy profile
                      scored by a different assessor; the third counts where
                      the two disagree. None of that was written anywhere. */}
                  <th
                    className="px-2 py-2 text-center font-medium"
                    title={t("candidatesTableColManagerHint")}
                  >
                    {t("candidatesTableColManager")}
                  </th>
                  <th
                    className="px-2 py-2 text-center font-medium"
                    title={t("candidatesTableColAiHint")}
                  >
                    {t("candidatesTableColAi")}
                  </th>
                  <th
                    className={cn("px-2 py-2 text-center font-medium", HIDE_DIVERGENCE)}
                    title={t("candidatesTableColDivergenceHint")}
                  >
                    {t("candidatesTableColDivergence")}
                  </th>
                  <th className="px-2 py-2 font-medium">
                    {t("candidatesTableColAiVerdict")}
                  </th>
                  <th className={cn("px-2 py-2 text-right font-medium", HIDE_ADDED)}>
                    {t("candidatesTableColAdded")}
                  </th>
                  <th
                    className="px-2 py-2 text-right font-medium"
                    aria-label={t("columnActions")}
                  />
                </tr>
              </thead>
              <tbody className="divide-y">
                {visibleRows.map((row) => (
                  <Row
                    key={row.id}
                    row={row}
                    vacancyId={vacancyId}
                    stages={stages}
                    canMoveStage={canMoveStage}
                    busy={actions.isBusy(row.id)}
                    lockedReason={actionsLockedReason}
                    canRemove={canManage}
                    onStageSelected={onStageSelected}
                    onScore={actions.openScore}
                    onDelete={(cvId, candidateName) =>
                      setDeleting({ cvId, candidateName })
                    }
                  />
                ))}
              </tbody>
            </table>
          </div>

          {/* Mobile < md: card list */}
          <div className="md:hidden space-y-2">
            {visibleRows.map((row) => (
              <MobileCard
                key={row.id}
                row={row}
                vacancyId={vacancyId}
                stages={stages}
                canMoveStage={canMoveStage}
                busy={actions.isBusy(row.id)}
                lockedReason={actionsLockedReason}
                canRemove={canManage}
                onStageSelected={onStageSelected}
                onScore={actions.openScore}
                onDelete={(cvId, candidateName) =>
                  setDeleting({ cvId, candidateName })
                }
              />
            ))}
          </div>
        </>
      )}

      {actions.dialogs}
      <ConfirmDialog
        open={!!deleting}
        onOpenChange={(o) => {
          if (!o) setDeleting(null);
        }}
        title={
          deleting
            ? t("candidatesTableRemoveTitle", {
                name: deleting.candidateName,
              })
            : ""
        }
        description={t("candidatesTableRemoveDescription")}
        confirmLabel={t("candidatesTableConfirmRemove")}
        destructive
        onConfirm={confirmDelete}
        testId="vacancy-candidate-delete-confirm-modal"
      />
    </>
  );
}

function ViewButton({
  value,
  label,
  active,
  onSelect,
}: {
  value: CandidatesView;
  label: string;
  active: boolean;
  onSelect: (value: CandidatesView) => void;
}) {
  return (
    <button
      type="button"
      onClick={() => onSelect(value)}
      className={cn(
        "rounded px-3 py-1 text-sm",
        active
          ? "bg-background font-medium shadow-sm"
          : "text-muted-foreground hover:text-foreground",
      )}
      data-testid={`vacancy-candidates-view-${value}`}
      aria-pressed={active}
    >
      {label}
    </button>
  );
}

/** HRP-1322: the two overall scores the queue status compares, on the
 * vacancy scale - on the row itself, not only in a tooltip. Shown once the
 * manager has scored; before that the status does not compare them. */
function StatusScores({
  row,
  testId,
}: {
  row: CandidateVacancyEnrichedRow;
  testId: string;
}) {
  const t = useTranslations("recruitment");
  const locale = useLocale();
  if (row.manager_score === null) return null;
  return (
    // Wraps rather than run over the name: in German the pair is wider
    // than half a phone card.
    <p
      className="mt-0.5 text-xs tabular-nums text-muted-foreground"
      data-testid={testId}
    >
      {t("pipelineCardScores", {
        ai: formatOnScale(row.ai_score_on_scale, row.scale_max, locale),
        manager: formatOnScale(row.manager_score, row.scale_max, locale),
      })}
    </p>
  );
}

/** The AI score of a cell without a % match: on the vacancy scale, the one
 * the status compares it on; the tenant-scale value only for an old row
 * that does not carry it. */
function aiScoreLabel(row: CandidateVacancyEnrichedRow, locale: string): string {
  return row.ai_score_on_scale != null
    ? formatOnScale(row.ai_score_on_scale, row.scale_max, locale)
    : formatAiScore(row, locale);
}

// HRP-1380: "9 years" in the reader's language. HRP-1381: 0 reads as an empty
// field here - the candidate page keeps the 0 a recruiter typed.
function experienceLabel(
  years: number | null,
  tm: ReturnType<typeof useTranslations<"talentMarket">>,
): string {
  return years ? tm("experienceYears", { count: years }) : "—";
}

interface RowProps {
  row: CandidateVacancyEnrichedRow;
  vacancyId: string;
  stages: VacancyStage[];
  canMoveStage: boolean;
  /** A save of this row is on its way. */
  busy: boolean;
  lockedReason: string | null;
  canRemove: boolean;
  onStageSelected: (row: CandidateVacancyEnrichedRow, value: string) => void;
  onScore: (row: CandidateVacancyEnrichedRow) => void;
  onDelete: (cvId: string, candidateName: string) => void;
}

// HRP-1331: when the Decisions table drops its secondary columns - by the
// width of its own box (a container query), so the sidebar opening at 1024 px
// and a classic 15 px scrollbar on the page count. Literal class strings:
// Tailwind only sees whole ones.
// Minimums with a long surname, de the widest, scrollbar shown. Those with
// Exp. are the HRP-1331 measurement plus the 10 px that "21 Jahre", wrapped
// after the number, measured over the former "20y" (HRP-1380):
// every column 1061 px (1109 with the 192 px stage floor from 1110), 957
// without Added, 906 without Exp. too, 789 without Last position too, and
// 657 without Divergence too, with the 112 px stage floor - under the
// 671 px box of a 768 px screen with a scrollbar.
const HIDE_ADDED = "@max-[1070px]:hidden";
const HIDE_EXP = "@max-[975px]:hidden";
const HIDE_LAST_POSITION = "@max-[925px]:hidden";
const HIDE_DIVERGENCE = "@max-[810px]:hidden";

function Row({
  row,
  vacancyId,
  stages,
  canMoveStage,
  busy,
  lockedReason,
  canRemove,
  onStageSelected,
  onScore,
  onDelete,
}: RowProps) {
  const t = useTranslations("recruitment");
  const tm = useTranslations("talentMarket");
  const locale = useLocale();
  const divergent = row.score_divergence;
  const cardHref = `/recruitment/candidates/${row.candidate_id}?vacancyId=${vacancyId}`;
  return (
    <tr
      data-testid={`vacancy-candidates-row-${row.id}`}
      // HRP-663: same tinting language the divergence cells already use —
      // a conditional Tailwind tone through `cn`, not a second mechanism.
      className={cn(
        "hover:bg-muted/30",
        row.is_employee && "bg-indigo-50/60 dark:bg-indigo-950/20",
      )}
    >
      <td className="px-2 py-2 align-top">
        <Link href={cardHref} className="font-medium hover:underline">
          {row.candidate_name}
        </Link>
        {/* HRP-1331: a narrow column puts the badge on the next line, and
            its text wraps ("Interne Kandidatin/interner Kandidat" is 200 px
            on one line), as the status chip below does. */}
        {row.is_employee && (
          <>
            {" "}
            <Badge
              variant="outline"
              className={cn(
                "h-auto border text-left text-[10px] whitespace-normal",
                BADGE_OUTLINE.indigo,
              )}
              data-testid={`vacancy-candidates-row-${row.id}-internal-badge`}
            >
              {t("internalCandidateBadge")}
            </Badge>
          </>
        )}
        {/* HRP-1331 (QA 18.12): the column is the name and the status
            chip only. The scores have their Manager and AI columns, what is
            missing shows there ("Not assessed", "Not analysed yet"), and
            the resume is on the candidate page the name opens. The phone
            card keeps its own score line. */}
        <div className="mt-1">
          <DecisionStatusBadge
            status={row.decision_status}
            testId={`vacancy-candidates-row-${row.id}-status`}
          />
        </div>
      </td>
      <td className={cn("px-2 py-2 align-top text-muted-foreground", HIDE_LAST_POSITION)}>
        {row.last_position || "—"}
      </td>
      <td
        className={cn(
          "px-2 py-2 align-top text-right tabular-nums text-muted-foreground",
          HIDE_EXP,
        )}
      >
        {experienceLabel(row.years_of_experience, tm)}
      </td>
      <td className="px-2 py-2 align-top">
        <StageSelect
          row={row}
          stages={stages}
          disabled={!canMoveStage || busy}
          disabledReason={lockedReason}
          onSelect={onStageSelected}
          testId={`vacancy-candidates-row-${row.id}-stage-select`}
          // HRP-1331: the column's floor - 112 px in the narrowest box, 144
          // from 810, 192 from 1110 (a 1440 px screen, scrollbar shown; whole
          // "Interview with manager") - and above it the select takes its
          // share of the spare width, up to the whole name. A cut name is
          // whole in the title.
          className="w-full max-w-72 min-w-28 @min-[810px]:min-w-36 @min-[1110px]:min-w-48"
        />
      </td>
      <td
        className={cn(
          "px-2 py-2 align-top text-center tabular-nums",
          divergent && "bg-amber-50 dark:bg-amber-950/20",
        )}
        data-testid={`vacancy-candidates-row-${row.id}-manager-score`}
      >
        <ScoreCell
          percent={row.manager_percent}
          score={
            row.manager_score !== null
              ? formatOnScale(row.manager_score, row.scale_max, locale)
              : null
          }
          scoreTestId={`vacancy-candidates-row-${row.id}-manager-score-value`}
          percentTestId={`vacancy-candidates-row-${row.id}-manager-percent`}
          emptyLabel={t("candidatesTableManagerNotAssessed")}
          emptyHint={t("candidatesTableManagerNotAssessedHint")}
          emptyTestId={`vacancy-candidates-row-${row.id}-manager-empty`}
          tooltipSuffix={managerRoundLine(t, row)}
        />
        <ScoreAction
          row={row}
          canScore={canMoveStage}
          lockedReason={lockedReason}
          onScore={onScore}
          testId={`vacancy-candidates-row-${row.id}-score-btn`}
        />
      </td>
      <td
        className={cn(
          "px-2 py-2 align-top text-center tabular-nums",
          divergent && "bg-amber-50 dark:bg-amber-950/20",
        )}
        data-testid={`vacancy-candidates-row-${row.id}-ai-score`}
      >
        <ScoreCell
          percent={row.ai_percent}
          score={aiScoreLabel(row, locale)}
          scoreTestId={`vacancy-candidates-row-${row.id}-ai-score-value`}
          percentTestId={`vacancy-candidates-row-${row.id}-ai-percent`}
          emptyLabel={t("candidatesTableAiNotAnalyzed")}
          emptyHint={t("candidatesTableAiNotAnalyzedHint")}
          emptyTestId={`vacancy-candidates-row-${row.id}-ai-empty`}
        />
      </td>
      <td
        className={cn("px-2 py-2 align-top text-center", HIDE_DIVERGENCE)}
        data-testid={`vacancy-candidates-row-${row.id}-divergence`}
      >
        <DivergenceBadge row={row} vacancyId={vacancyId} />
      </td>
      <td className="px-2 py-2 align-top">
        <AiVerdictBadge
          verdict={row.ai_verdict}
          aiReadiness={row.ai_readiness}
          analysisMode={row.ai_analysis_mode ?? null}
          inProgress={row.ai_analysis_in_progress ?? false}
          summary={row.ai_verdict_summary}
          keyStrength={row.ai_key_strength}
          keyRisk={row.ai_key_risk}
          riskMitigation={row.ai_risk_mitigation}
          testIdPrefix={`vacancy-candidates-row-${row.id}`}
        />
        {/* HRP-662: the reason for the verdict belongs next to the
            verdict. It used to live only behind the info popover, so a
            recruiter scanning the list saw a colour and a word and had
            to guess what the model actually found. */}
        {row.ai_verdict_summary && (
          <p
            className="mt-1 line-clamp-2 max-w-[22rem] text-xs text-muted-foreground"
            title={row.ai_verdict_summary}
            data-testid={`vacancy-candidates-row-${row.id}-ai-verdict-reason`}
          >
            {row.ai_verdict_summary}
          </p>
        )}
      </td>
      <td
        className={cn(
          "px-2 py-2 align-top text-right text-xs text-muted-foreground",
          HIDE_ADDED,
        )}
      >
        {formatDate(row.added_at)}
      </td>
      <td className="px-2 py-2 align-top text-right">
        {canRemove && (
          <button
            type="button"
            onClick={() => onDelete(row.id, row.candidate_name)}
            className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            aria-label={t("candidatesTableRemoveAria", {
              name: row.candidate_name,
            })}
            data-testid={`vacancy-candidates-row-${row.id}-delete-btn`}
          >
            <Trash2 className="size-4" />
          </button>
        )}
      </td>
    </tr>
  );
}

interface MobileCardProps {
  row: CandidateVacancyEnrichedRow;
  vacancyId: string;
  stages: VacancyStage[];
  canMoveStage: boolean;
  /** A save of this row is on its way. */
  busy: boolean;
  lockedReason: string | null;
  canRemove: boolean;
  onStageSelected: (row: CandidateVacancyEnrichedRow, value: string) => void;
  onScore: (row: CandidateVacancyEnrichedRow) => void;
  onDelete: (cvId: string, candidateName: string) => void;
}

function MobileCard({
  row,
  vacancyId,
  stages,
  canMoveStage,
  busy,
  lockedReason,
  canRemove,
  onStageSelected,
  onScore,
  onDelete,
}: MobileCardProps) {
  const t = useTranslations("recruitment");
  const tm = useTranslations("talentMarket");
  const locale = useLocale();
  const stageTone = stageToneFor(row.stage);
  return (
    <div
      className={cn(
        "rounded-md border p-3",
        row.is_employee && "bg-indigo-50/60 dark:bg-indigo-950/20",
      )}
      data-testid={`vacancy-candidates-mobile-row-${row.id}`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <Link
            href={`/recruitment/candidates/${row.candidate_id}?vacancyId=${vacancyId}`}
            className="block truncate text-sm font-semibold hover:underline"
            data-testid={`vacancy-candidates-mobile-row-${row.id}-open`}
          >
            {row.candidate_name}
          </Link>
          {row.is_employee && (
            <Badge
              variant="outline"
              className={cn("mt-1 border text-[10px]", BADGE_OUTLINE.indigo)}
              data-testid={`vacancy-candidates-mobile-row-${row.id}-internal-badge`}
            >
              {t("internalCandidateBadge")}
            </Badge>
          )}
          {row.last_position && (
            <p className="truncate text-xs text-muted-foreground">
              {row.last_position}
            </p>
          )}
        </div>
        {/* At most half the card: a long status wraps here instead of
            squeezing the name out. */}
        <div className="flex max-w-[50%] flex-col items-end gap-1 text-right">
          <DecisionStatusBadge
            status={row.decision_status}
            testId={`vacancy-candidates-mobile-row-${row.id}-status`}
          />
          <DecisionMissingNote
            row={row}
            testId={`vacancy-candidates-mobile-row-${row.id}-missing`}
          />
          <StatusScores
            row={row}
            testId={`vacancy-candidates-mobile-row-${row.id}-status-scores`}
          />
          <Badge variant="outline" className={cn("border", stageTone)}>
            {row.stage?.name ?? "—"}
          </Badge>
        </div>
      </div>
      {/* HRP-1331: Exp takes its own width, the two scores share the rest -
          "not analysed yet" in ru does not fit a third of a phone card. */}
      <div className="mt-2 grid grid-cols-[auto_1fr_1fr] gap-2 text-xs text-muted-foreground">
        <div>
          <p className="uppercase tracking-wide">
            {t("candidatesTableMobileExp")}
          </p>
          <p className="text-foreground tabular-nums">
            {experienceLabel(row.years_of_experience, tm)}
          </p>
        </div>
        <div>
          <p className="uppercase tracking-wide">
            {t("candidatesTableColManager")}
          </p>
          <ScoreCell
            percent={row.manager_percent}
            score={
              row.manager_score !== null
                ? formatOnScale(row.manager_score, row.scale_max, locale)
                : null
            }
            scoreTestId={`vacancy-candidates-mobile-row-${row.id}-manager-score-value`}
            percentTestId={`vacancy-candidates-mobile-row-${row.id}-manager-percent`}
            emptyLabel={t("candidatesTableManagerNotAssessed")}
            emptyHint={t("candidatesTableManagerNotAssessedHint")}
            emptyTestId={`vacancy-candidates-mobile-row-${row.id}-manager-empty`}
            tooltipSuffix={managerRoundLine(t, row)}
          />
          <ScoreAction
            row={row}
            canScore={canMoveStage}
            lockedReason={lockedReason}
            onScore={onScore}
            testId={`vacancy-candidates-mobile-row-${row.id}-score-btn`}
          />
        </div>
        <div>
          <p className="uppercase tracking-wide">
            {t("candidatesTableColAi")}
          </p>
          <ScoreCell
            percent={row.ai_percent}
            score={aiScoreLabel(row, locale)}
            scoreTestId={`vacancy-candidates-mobile-row-${row.id}-ai-score-value`}
            percentTestId={`vacancy-candidates-mobile-row-${row.id}-ai-percent`}
            emptyLabel={t("candidatesTableAiNotAnalyzed")}
            emptyHint={t("candidatesTableAiNotAnalyzedHint")}
            emptyTestId={`vacancy-candidates-mobile-row-${row.id}-ai-empty`}
          />
        </div>
      </div>
      {row.score_divergence && (
        <div className="mt-2">
          <DivergenceBadge row={row} vacancyId={vacancyId} />
        </div>
      )}
      <div className="mt-2 flex items-center justify-between gap-2">
        <StageSelect
          row={row}
          stages={stages}
          disabled={!canMoveStage || busy}
          disabledReason={lockedReason}
          onSelect={onStageSelected}
          testId={`vacancy-candidates-mobile-row-${row.id}-stage-select`}
        />
        <AiVerdictBadge
          verdict={row.ai_verdict}
          aiReadiness={row.ai_readiness}
          analysisMode={row.ai_analysis_mode ?? null}
          inProgress={row.ai_analysis_in_progress ?? false}
          summary={row.ai_verdict_summary}
          keyStrength={row.ai_key_strength}
          keyRisk={row.ai_key_risk}
          riskMitigation={row.ai_risk_mitigation}
          testIdPrefix={`vacancy-candidates-mobile-row-${row.id}`}
        />
        {canRemove && (
          <button
            type="button"
            onClick={() => onDelete(row.id, row.candidate_name)}
            className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
            aria-label={t("candidatesTableRemoveAria", {
              name: row.candidate_name,
            })}
            data-testid={`vacancy-candidates-mobile-row-${row.id}-delete-btn`}
          >
            <Trash2 className="size-4" />
          </button>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// HRP-267 — Sort-control + Divergence badge.
// ---------------------------------------------------------------------------


interface SortControlProps {
  sortBy: SortBy;
  sortDir: SortDir;
  onChange: (by: SortBy, dir: SortDir) => void;
}

interface SortButtonProps<TValue extends string> {
  value: TValue;
  label: string;
  testid: string;
  active: boolean;
  onSelect: (value: TValue) => void;
}

function SortButton<TValue extends string>({
  value,
  label,
  testid,
  active,
  onSelect,
}: SortButtonProps<TValue>) {
  return (
    <button
      type="button"
      onClick={() => onSelect(value)}
      className={cn(
        "rounded-md border px-2 py-1 text-xs",
        active
          ? "border-foreground/30 bg-muted font-medium"
          : "border-transparent text-muted-foreground hover:text-foreground",
      )}
      data-testid={testid}
      aria-pressed={active}
    >
      {label}
    </button>
  );
}

function SortControl({ sortBy, sortDir, onChange }: SortControlProps) {
  const t = useTranslations("recruitment");
  const selectBy = (next: SortBy) => onChange(next, sortDir);
  return (
    <div
      className="flex flex-wrap items-center gap-2 px-1 pb-2 text-xs"
      data-testid="vacancy-candidates-sort-control"
    >
      <span className="text-muted-foreground">
        {t("candidatesTableSortBy")}
      </span>
      <SortButton
        value="manager"
        label={t("candidatesTableSortByManager")}
        testid="vacancy-candidates-sort-by-manager"
        active={sortBy === "manager"}
        onSelect={selectBy}
      />
      <SortButton
        value="ai"
        label={t("candidatesTableSortByAi")}
        testid="vacancy-candidates-sort-by-ai"
        active={sortBy === "ai"}
        onSelect={selectBy}
      />
      <SortButton
        value="custom"
        label={t("candidatesTableSortCustom")}
        testid="vacancy-candidates-sort-custom"
        active={sortBy === "custom"}
        onSelect={selectBy}
      />
      <button
        type="button"
        onClick={() =>
          onChange(sortBy, sortDir === "asc" ? "desc" : "asc")
        }
        disabled={sortBy === "custom"}
        className="ml-1 inline-flex size-7 items-center justify-center rounded-md border text-muted-foreground hover:bg-muted disabled:cursor-not-allowed disabled:opacity-40"
        aria-label={t("candidatesTableSortDirAria", { dir: sortDir })}
        data-testid="vacancy-candidates-sort-dir-toggle"
      >
        {sortBy === "custom" ? (
          <ArrowUpDown className="size-3.5" />
        ) : sortDir === "asc" ? (
          <ArrowUp className="size-3.5" />
        ) : (
          <ArrowDown className="size-3.5" />
        )}
      </button>
    </div>
  );
}


/**
 * HRP-662 — one shape for the MANAGER and AI columns.
 *
 * Two changes over what the two hand-rolled cells did before:
 *
 * 1. The % match leads. It is the only number the two sides share —
 *    a manager level (1..4 of the vacancy scale) and an AI score
 *    (0..1 rebased onto the tenant scale) printed side by side read as
 *    a comparison they are not. The underlying score stays as the
 *    second line for anyone who wants it.
 * 2. "No opinion yet" says so. A bare em dash cannot tell "nobody has
 *    assessed this candidate" from "the value failed to load".
 */
/** HRP-727: "Round: Final" — the second tooltip line on the Manager cell,
 * naming the round the score was computed from. Absent for a score with no
 * round behind it (a hand-typed one). */
function managerRoundLine(
  t: (key: string, values?: Record<string, string | number>) => string,
  row: CandidateVacancyEnrichedRow,
): string | null {
  const round = row.manager_score_round;
  return round
    ? t("candidatesTableScoreRoundTooltip", { round: labelForRound(t, round) })
    : null;
}

function ScoreCell({
  percent,
  score,
  scoreTestId,
  percentTestId,
  emptyLabel,
  emptyHint,
  emptyTestId,
  tooltipSuffix,
}: {
  percent: number | null | undefined;
  score: string | null;
  scoreTestId?: string;
  percentTestId: string;
  emptyLabel: string;
  emptyHint: string;
  emptyTestId: string;
  /** HRP-727: extra tooltip line under "Underlying score" — the Manager
   * column uses it to name the round the score was computed from. */
  tooltipSuffix?: string | null;
}) {
  const t = useTranslations("recruitment");
  const locale = useLocale();
  const hasScore = score !== null && score !== "—";
  const hasPercent = percent !== null && percent !== undefined;
  if (!hasScore && !hasPercent) {
    return (
      <span
        className="text-xs text-muted-foreground"
        title={emptyHint}
        data-testid={emptyTestId}
      >
        {emptyLabel}
      </span>
    );
  }
  // One number per cell. The % is what the two columns share; the
  // underlying score moves into the tooltip rather than sitting under
  // it as a second, differently-scaled number.
  if (hasPercent) {
    const scoreLine = hasScore
      ? t("candidatesTableScoreTooltip", { score })
      : null;
    const tooltip =
      scoreLine && tooltipSuffix
        ? `${scoreLine}\n${tooltipSuffix}`
        : (scoreLine ?? undefined);
    return (
      <span
        className="font-medium tabular-nums"
        title={tooltip}
        data-testid={percentTestId}
      >
        {formatPercent(percent, locale)}
      </span>
    );
  }
  return (
    <span className="tabular-nums" data-testid={scoreTestId}>
      {score}
    </span>
  );
}


interface DivergenceBadgeProps {
  row: CandidateVacancyEnrichedRow;
  vacancyId: string;
}

function DivergenceBadge({ row, vacancyId }: DivergenceBadgeProps) {
  const t = useTranslations("recruitment");
  const locale = useLocale();
  const count = row.divergence_count ?? 0;
  if (count === 0 && row.score_divergence) {
    // HRP-1322: no competence diverges, the two overall scores do - a
    // manager score typed into the short dialog reaches no competence
    // cell. Same amber chip, so a "Scores diverge" status always has one.
    return (
      <Badge
        className="border-amber-400 bg-amber-50 text-amber-900 dark:bg-amber-950/30 dark:text-amber-200"
        title={t("candidatesTableDivergenceOverallHint", {
          manager: formatOnScale(row.manager_score, row.scale_max, locale),
          ai: formatOnScale(row.ai_score_on_scale, row.scale_max, locale),
        })}
        data-testid={`vacancy-candidates-row-${row.id}-divergence-overall`}
      >
        <AlertTriangle className="mr-1 size-3" />
        {t("candidatesTableDivergenceOverall")}
      </Badge>
    );
  }
  if (count === 0) {
    return (
      <span
        className="text-muted-foreground"
        data-testid={`vacancy-candidates-row-${row.id}-divergence-empty`}
      >
        —
      </span>
    );
  }
  // HRP-507 REDO: "N/M" — N divergent out of the M competences the vacancy
  // profile asks about.
  const total = row.profile_competence_count ?? 0;
  const ratio = total > 0 ? `${count}/${total}` : String(count);
  // HRP-507: the preview is capped server-side at 5 competences; anything
  // beyond that is summarised by the trailing "and N more" line.
  const preview = row.divergence_top ?? [];
  const lines = preview.map((c) => {
    const m = formatScore(c.manager_score, locale);
    const ai = formatScore(c.ai_score, locale);
    return {
      key: c.competence_id,
      text: t("candidatesTableDivergenceLine", {
        name: c.competence_name,
        manager: m,
        ai,
      }),
    };
  });
  const remaining = count - lines.length;
  // HRP-507 REDO: the chip itself is not a link. The tooltip's last line is,
  // and it opens the full-screen canvas on the divergent cells of this one
  // candidate — both filters travel in the URL.
  const canvasHref = `/recruitment/requisitions/${vacancyId}/assessments/canvas?filter=divergences&candidates=${row.id}`;
  return (
    <span className="inline-flex flex-col items-center gap-0.5">
    <Tooltip>
      <TooltipTrigger
        // Focusable, so keyboard and screen-reader users reach the chip and
        // its hover card; the label says what the ratio means.
        render={
          <span
            className="inline-flex"
            tabIndex={0}
            aria-label={t("candidatesTableDivergenceAria", { count, total })}
          />
        }
        data-testid={`vacancy-candidates-row-${row.id}-divergence-trigger`}
      >
        <Badge
          className="border-amber-400 bg-amber-50 text-amber-900 dark:bg-amber-950/30 dark:text-amber-200"
          data-testid={`vacancy-candidates-row-${row.id}-divergence-badge`}
        >
          <AlertTriangle className="mr-1 size-3" />
          {ratio}
        </Badge>
      </TooltipTrigger>
      <TooltipContent
        className="max-w-xs"
        data-testid={`vacancy-candidates-row-${row.id}-divergence-tooltip`}
      >
        <p className="font-medium">
          {t("candidatesTableDivergentCount", { count })}
        </p>
        {lines.length > 0 && (
          <ul className="mt-1 space-y-0.5">
            {lines.map((line) => (
              <li key={line.key}>• {line.text}</li>
            ))}
          </ul>
        )}
        {remaining > 0 && (
          <p className="mt-0.5">
            {t("candidatesTableDivergenceMore", { count: remaining })}
          </p>
        )}
        <Link
          href={canvasHref}
          className="mt-1.5 block underline underline-offset-2 hover:opacity-80"
          data-testid={`vacancy-candidates-row-${row.id}-divergence-canvas-link`}
        >
          {t("candidatesTableDivergenceCanvasHint")}
        </Link>
      </TooltipContent>
    </Tooltip>
    {/* HRP-1044: the hover tooltip's link is out of reach on touch screens
        and from the keyboard, so the canvas is also a plain link right
        under the chip — in the table row and in the mobile card alike. */}
    <Link
      href={canvasHref}
      className="text-[11px] underline underline-offset-2 hover:opacity-80"
      data-testid={`vacancy-candidates-row-${row.id}-divergence-open-canvas`}
    >
      {t("candidatesTableDivergenceOpenCanvas")}
    </Link>
    </span>
  );
}


// ---------------------------------------------------------------------------
// HRP-204 — bulk resume-only analyze bar.
// ---------------------------------------------------------------------------


interface BulkAnalyzeBarProps {
  vacancyId: string;
  eligibleRows: CandidateVacancyEnrichedRow[];
  onDone: () => void;
}


function BulkAnalyzeBar({
  vacancyId,
  eligibleRows,
  onDone,
}: BulkAnalyzeBarProps) {
  const t = useTranslations("recruitment");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);

  if (eligibleRows.length === 0) return null;

  const totalCost = eligibleRows.length * AI_ANALYSIS_PRICING.resume_only;

  const confirm = async () => {
    setBusy(true);
    try {
      const res = await api.post<BulkAnalyzeResponse>(
        `/recruitment/vacancies/${vacancyId}/ai-analyses/bulk`,
        {
          candidate_vacancy_ids: eligibleRows.map((r) => r.id),
        },
      );
      const queued = res.queued.length;
      const failed = res.failed.length;
      if (failed > 0) {
        toast(t("candidatesTableBulkQueuedPartial", { queued, failed }));
      } else {
        toast.success(t("candidatesTableBulkQueued", { count: queued }));
      }
      onDone();
    } catch (err) {
      toast.error(
        err instanceof ApiError
          ? err.message
          : t("candidatesTableBulkFailed"),
      );
    } finally {
      setBusy(false);
      setOpen(false);
    }
  };

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-md border border-dashed bg-amber-50/60 p-3 text-sm">
        <div className="flex items-center gap-2">
          <Sparkles className="size-4 text-amber-700" aria-hidden />
          <span>
            {t.rich("candidatesTableBulkBanner", {
              count: eligibleRows.length,
              strong: (chunks) => (
                <span className="font-medium">{chunks}</span>
              ),
            })}
          </span>
        </div>
        <button
          type="button"
          onClick={() => setOpen(true)}
          disabled={busy}
          className="inline-flex items-center gap-1 rounded-md bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-60"
          data-testid="vacancy-candidates-bulk-analyze-btn"
        >
          {busy ? (
            <Loader2 className="size-3.5 animate-spin" aria-hidden />
          ) : (
            <Sparkles className="size-3.5" aria-hidden />
          )}
          {t("candidatesTableBulkAnalyzeBtn", { cost: totalCost })}
        </button>
      </div>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={t("candidatesTableBulkTitle")}
        description={t("candidatesTableBulkDescription", {
          count: eligibleRows.length,
          price: AI_ANALYSIS_PRICING.resume_only,
          total: totalCost,
        })}
        confirmLabel={t("candidatesTableBulkConfirm")}
        onConfirm={confirm}
        testId="vacancy-candidates-bulk-analyze-modal"
      />
    </>
  );
}
