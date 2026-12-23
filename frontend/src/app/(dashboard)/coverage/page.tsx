"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { CircleHelp, Plus, Search, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Hint } from "@/components/ui/hint";
import { Input } from "@/components/ui/input";
import { MultiSelectFilter } from "@/components/multi-select-filter";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { LoadErrorState } from "@/components/load-error-state";
import { LANE_LOOK } from "@/components/coverage/lane-look";
import { ContainerActions } from "@/components/coverage/container-actions";
import { hoursSummary } from "@/components/coverage/process-lanes";
import { employeeStatusLabel } from "@/components/employees/employee-status";
import { usePermissions } from "@/hooks/use-permissions";
import { BADGE_COLOR } from "@/lib/badge-tones";
import { CONTAINER_STATUS_COLOR } from "@/lib/coverage-status";
import { wholePercents } from "@/lib/whole-percents";
import { cn } from "@/lib/utils";
import {
  type ContainerStatus,
  type ContainerType,
  type CoverageListSummary,
  TODO_KEYS,
  type TodoKey,
  type WorkContainer,
  workApi,
} from "@/lib/api/work";

const TYPES: ContainerType[] = ["process", "initiative"];
const STATUSES: ContainerStatus[] = ["draft", "active", "archived"];

type Bucket = keyof NonNullable<CoverageListSummary["shares"]>;
const BUCKETS: Bucket[] = ["moves", "to_review", "stays"];
// The lane colours of the process screen: AI does it, AI drafts and a
// person checks, people do it.
const BUCKET_COLOR: Record<Bucket, string> = {
  moves: LANE_LOOK.ai.bar,
  to_review: LANE_LOOK.review.bar,
  stays: LANE_LOOK.people.bar,
};

/** Catalog keys of the row's next step, written out for the orphan-key guard. */
const NEXT_LABEL: Record<TodoKey, string> = {
  people: "listNextPeople",
  checkers: "listNextCheckers",
  bots: "listNextBots",
  instructions: "listNextInstructions",
};

/** HRP-1280: the one button of a row - the first open To finish item, in the
 * process screen's order; "Break it down" while there are no steps; a plain
 * Open when nothing is open, when the summary was stored before open items
 * or never (the process was not opened since), and for a reader or an
 * archived process, who have nothing to do there. */
function nextOf(c: WorkContainer): { key: TodoKey; count: number } | "breakdown" | "open" {
  const s = c.coverage_summary;
  if (!s || c.my_access === "read" || c.status === "archived") return "open";
  if (s.steps === 0) return "breakdown";
  const open = s.open;
  const key = open && TODO_KEYS.find((k) => open[k] > 0);
  return open && key ? { key, count: open[key] } : "open";
}

/** HRP-1280: the tiles over the table add up the active work only - a
 * draft is not work anyone does yet. Null while nothing active has figures. */
function totalsOf(items: WorkContainer[]) {
  const sums = items.flatMap((c) =>
    c.status === "active" && c.coverage_summary ? [c.coverage_summary] : [],
  );
  if (sums.length === 0) return null;
  const add = (f: (s: CoverageListSummary) => number) => sums.reduce((n, s) => n + f(s), 0);
  const before = add((s) => s.hours.total);
  const after = add((s) => hoursSummary(s.hours).after);
  const automated = add((s) => s.hours.automated);
  const percent = (part: number) => (before > 0 ? Math.round((part * 100) / before) : null);
  return {
    before,
    after,
    freed: percent(before - after),
    automated,
    automatedPercent: percent(automated),
    // Summaries stored before open items say nothing about who is waiting.
    waiting: sums.some((s) => s.open) ? add((s) => s.open?.checkers ?? 0) : null,
  };
}

function Tile({
  title,
  value,
  sub,
  accent,
  testId,
}: {
  title: string;
  value: string;
  sub: string;
  accent?: string;
  testId: string;
}) {
  const t = useTranslations("coverage");
  return (
    <div className="rounded-xl border bg-card px-4 py-3" data-testid={testId}>
      <p className="flex items-center gap-1 text-sm text-muted-foreground">
        {title}
        {/* HRP-1255: every tile adds up accepted work only (`totalsOf`), and
            says so behind a "?" that names its tile - three hints with one
            label would read to a screen reader as one phrase three times. */}
        <Hint title={title} text={t("listTotalsTip")} data-testid={`${testId}-hint`} />
      </p>
      <p className={cn("mt-0.5 text-2xl font-semibold tabular-nums", accent)}>{value}</p>
      <p className="text-xs text-muted-foreground">{sub}</p>
    </div>
  );
}

/** The three shares of the hours as one bar, and the same in words - the
 * bar is decoration to a screen reader. Whole percents add up to 100. */
function SplitBar({
  shares,
  t,
}: {
  shares: Record<Bucket, number>;
  t: (key: string, values?: Record<string, number>) => string;
}) {
  const whole = wholePercents(shares, BUCKETS);
  return (
    <>
      <div className="flex h-2 w-45 gap-0.5 overflow-hidden rounded-full" aria-hidden="true">
        {BUCKETS.filter((b) => shares[b] > 0).map((b) => (
          <div key={b} className={BUCKET_COLOR[b]} style={{ flexGrow: shares[b], flexBasis: 0 }} />
        ))}
      </div>
      <p className="mt-1.5 whitespace-nowrap text-xs text-muted-foreground">
        {t("listSplitLegend", { ai: whole.moves, review: whole.to_review, people: whole.stays })}
      </p>
    </>
  );
}

export default function CoveragePage() {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const tSections = useTranslations("sections");
  const tEmployees = useTranslations("employees");
  const locale = useLocale();
  const hours = (value: number) => Math.round(value).toLocaleString(locale);
  const { canCreateCoverage } = usePermissions();
  const [items, setItems] = useState<WorkContainer[] | null>(null);
  const [failed, setFailed] = useState(false);
  // HRP-859 REDO: the filters of every other list (/assessments). The list is
  // loaded whole, so they filter here; the counts follow them (HRP-1056).
  // ponytail: whole = the first 200 the API gives; server-side filters if a
  // company ever keeps more.
  const [search, setSearch] = useState("");
  const [types, setTypes] = useState<string[]>([]);
  const [statuses, setStatuses] = useState<string[]>([]);
  // HRP-1255: the archive stays out of the list until asked for, as on the
  // vacancy list (HRP-417).
  const [showArchived, setShowArchived] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [howOpen, setHowOpen] = useState(false);
  const retry = useCallback(() => setReloadKey((k) => k + 1), []);

  useEffect(() => {
    let stale = false;
    workApi
      .listContainers()
      .then((res) => {
        if (stale) return;
        setItems(res.items);
        setFailed(false);
      })
      .catch(() => {
        if (!stale) setFailed(true);
      });
    return () => {
      stale = true;
    };
  }, [reloadKey]);

  const query = search.trim().toLocaleLowerCase();
  const matching = items?.filter(
    (c) =>
      (!query || c.title.toLocaleLowerCase().includes(query)) &&
      (types.length === 0 || types.includes(c.type)),
  );
  // The Archived status filter asks for the archive by itself, so the
  // toggle goes while it is set.
  const archivedAsked = statuses.includes("archived");
  // N of "Show archived (N)": what the toggle adds under the other filters.
  const archivedCount = matching?.filter((c) => c.status === "archived").length ?? 0;
  const shown = matching?.filter((c) =>
    c.status === "archived"
      ? showArchived || archivedAsked
      : statuses.length === 0 || statuses.includes(c.status),
  );
  const hasFilters = !!search || types.length > 0 || statuses.length > 0 || showArchived;
  // Over the whole list, not the filtered rows: the tiles name active work.
  const totals = items ? totalsOf(items) : null;
  const perYear = (percent: string | null) =>
    percent === null ? t("aYear") : `${t("aYear")} · ${percent}`;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-2xl font-semibold" data-testid="coverage-heading">
              {t("title")}
            </h1>
            {/* Also says what a process and a project are (HRP-859 REDO). */}
            <Hint text={tSections("coverage.hint")} data-testid="coverage-hint-title" />
          </div>
          {shown && items && items.length > 0 && (
            <p className="text-sm text-muted-foreground" data-testid="coverage-count">
              {t("listCount", {
                processes: shown.filter((c) => c.type === "process").length,
                projects: shown.filter((c) => c.type === "initiative").length,
              })}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {/* HRP-1207: what the section does, said once here rather than
              on every breakdown (HRP-1231). */}
          <Button variant="outline" onClick={() => setHowOpen(true)} data-testid="coverage-btn-how">
            <CircleHelp className="size-4" />
            {t("howItWorks")}
          </Button>
          {canCreateCoverage && (
            <Link href="/coverage/new" className={buttonVariants()} data-testid="coverage-btn-create">
              <Plus className="size-4" />
              {t("create")}
            </Link>
          )}
        </div>
      </div>

      <Dialog open={howOpen} onOpenChange={setHowOpen}>
        <DialogContent className="sm:max-w-lg" data-testid="coverage-how-dialog">
          <DialogHeader>
            <DialogTitle>{t("howItWorks")}</DialogTitle>
            <DialogDescription>{t("howItWorksBody")}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button onClick={() => setHowOpen(false)} data-testid="coverage-how-btn-ok">
              {t("howItWorksOk")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {totals && (
        <div className="grid gap-3 sm:grid-cols-3">
          <Tile
            testId="coverage-totals-hours"
            title={t("listTotalHours")}
            value={t("hoursBeforeAfter", { before: hours(totals.before), after: hours(totals.after) })}
            sub={perYear(totals.freed ? t("freedPercent", { percent: totals.freed }) : null)}
          />
          <Tile
            testId="coverage-totals-automated"
            title={t("colAutomated")}
            value={t("listHours", { hours: hours(totals.automated) })}
            sub={perYear(
              totals.automatedPercent === null
                ? null
                : t("listShareOfTime", { percent: totals.automatedPercent }),
            )}
          />
          {totals.waiting !== null && (
            <Tile
              testId="coverage-totals-waiting"
              title={t("listTotalWaiting")}
              value={t("listSteps", { count: totals.waiting })}
              sub={t("listTotalWaitingSub")}
              accent={totals.waiting > 0 ? "text-orange-700 dark:text-orange-400" : undefined}
            />
          )}
        </div>
      )}

      {items && items.length > 0 && (
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative min-w-48 flex-1">
            <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              data-testid="coverage-input-search"
              placeholder={t("searchPlaceholder")}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="pl-8"
            />
          </div>
          <MultiSelectFilter
            data-testid="coverage-multi-types"
            options={TYPES.map((value) => ({ value, label: t(`type_${value}`) }))}
            value={types}
            onChange={setTypes}
            placeholder={t("allTypes")}
            className="w-36"
          />
          <MultiSelectFilter
            data-testid="coverage-multi-statuses"
            options={STATUSES.map((value) => ({ value, label: t(`status_${value}`) }))}
            value={statuses}
            onChange={setStatuses}
            placeholder={t("allStatuses")}
            className="w-36"
          />
          {!archivedAsked && (
            <label className="flex items-center gap-2 text-sm" data-testid="coverage-show-archived">
              <Checkbox
                checked={showArchived}
                onCheckedChange={(checked) => setShowArchived(!!checked)}
              />
              {t("showArchived", { count: archivedCount })}
            </label>
          )}
          {/* HRP-859 REDO: like /assessments - shown once any filter is set,
              resets them all. */}
          {hasFilters && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setSearch("");
                setTypes([]);
                setStatuses([]);
                setShowArchived(false);
              }}
              data-testid="coverage-btn-clear-filters"
            >
              <X className="mr-1 h-3 w-3" />
              {tc("clear")}
            </Button>
          )}
        </div>
      )}

      {failed ? (
        <LoadErrorState onRetry={retry} testIdPrefix="coverage" />
      ) : items === null || shown === undefined ? (
        <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>
      ) : items.length === 0 || (shown.length === 0 && !hasFilters) ? (
        // Nothing yet - whatever filter is still set from before the last
        // one was deleted, since the filters go with the list - or nothing
        // but the archive, which the toggle over the list opens (HRP-1255).
        <div
          className="rounded-lg border border-dashed p-10 text-center"
          data-testid="coverage-empty"
        >
          <p className="text-lg font-medium">{t("emptyTitle")}</p>
          <p className="mt-1 text-sm text-muted-foreground">{t("listEmptyText")}</p>
          {canCreateCoverage && (
            <div className="mt-5 flex flex-wrap justify-center gap-2">
              <Link
                href="/coverage/new?type=process"
                className={buttonVariants()}
                data-testid="coverage-btn-create-process"
              >
                {t("describeProcess")}
              </Link>
              <Link
                href="/coverage/new?type=initiative"
                className={buttonVariants({ variant: "outline" })}
                data-testid="coverage-btn-create-initiative"
              >
                {t("planInitiative")}
              </Link>
            </div>
          )}
        </div>
      ) : shown.length === 0 ? (
        <div
          className="rounded-lg border border-dashed p-12 text-center text-muted-foreground"
          data-testid="coverage-empty-filtered"
        >
          {t("emptyFiltered")}
        </div>
      ) : (
        // The table scrolls inside its card on a phone; the page never does.
        <div className="rounded-xl border bg-card">
          <Table data-testid="coverage-table">
            <TableHeader>
              <TableRow>
                <TableHead className="px-3">{t("colProcess")}</TableHead>
                <TableHead>{t("colSplit")}</TableHead>
                <TableHead>{t("colPeopleTime")}</TableHead>
                <TableHead>
                  {/* HRP-1194: what the percent counts, behind a "?" as by
                      the section's title. */}
                  <span className="inline-flex items-center gap-1">
                    {t("colAutomated")}
                    <Hint text={t("colAutomatedTip")} data-testid="coverage-col-automated-hint" />
                  </span>
                </TableHead>
                <TableHead className="text-right">{t("colNext")}</TableHead>
                {/* HRP-1228: the row's kebab; its column is named for screen
                    readers only. */}
                <TableHead className="w-10">
                  <span className="sr-only">{t("actionsAria")}</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((c) => {
                const s = c.coverage_summary;
                const h = s ? hoursSummary(s.hours) : null;
                const share = s?.automated_share ?? null;
                const next = nextOf(c);
                // No summary says nothing (the process was not opened since
                // summaries were kept), and neither does an old one without
                // a step count.
                const stepsNote =
                  s?.steps === 0
                    ? t("listNotBrokenDown")
                    : s?.steps !== undefined
                      ? t("listSteps", { count: s.steps })
                      : null;
                // The meta line around the status chip: type · [status] ·
                // steps · owner.
                const metaLead = `${t(`type_${c.type}`)} · `;
                const metaTail = ` · ${stepsNote ? `${stepsNote} · ` : ""}`;
                const owner = c.owner
                  ? [
                      c.owner.name,
                      ...(c.owner.status !== "active"
                        ? [employeeStatusLabel(tEmployees, c.owner.status)]
                        : []),
                    ].join(" · ")
                  : t("accessOwnerNone");
                return (
                  <TableRow
                    key={c.id}
                    data-testid={`coverage-row-${c.id}`}
                    // HRP-1255: an archived row reads light grey, as an
                    // archived vacancy does.
                    className={c.status === "archived" ? "opacity-60" : undefined}
                  >
                    <TableCell className="min-w-56 whitespace-normal px-3 py-3">
                      <Link href={`/coverage/${c.id}`} className="font-medium hover:underline">
                        {c.title}
                      </Link>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        {metaLead}
                        {/* HRP-1255: the chip of the process page. */}
                        <Badge
                          className={cn("align-middle", CONTAINER_STATUS_COLOR[c.status])}
                          data-testid={`coverage-row-${c.id}-status`}
                          data-status={c.status}
                        >
                          {t(`status_${c.status}`)}
                        </Badge>
                        {metaTail}
                        <span data-testid={`coverage-row-${c.id}-owner`}>{owner}</span>
                      </p>
                    </TableCell>
                    <TableCell data-testid={`coverage-row-${c.id}-split`}>
                      {s?.shares ? (
                        <SplitBar shares={s.shares} t={t} />
                      ) : (
                        <>
                          <div className="h-2 w-45 rounded-full border border-dashed" aria-hidden="true" />
                          <p className="mt-1.5 text-xs text-muted-foreground">{t("listNoSplit")}</p>
                        </>
                      )}
                    </TableCell>
                    <TableCell className="tabular-nums" data-testid={`coverage-row-${c.id}-hours`}>
                      {h && h.freedPercent !== null ? (
                        <>
                          <span className="font-medium">
                            {t("hoursBeforeAfter", { before: hours(h.before), after: hours(h.after) })}
                          </span>
                          {/* Nothing freed is no cut to show. */}
                          {h.freedPercent > 0 && (
                            <Badge className={cn("ml-2", BADGE_COLOR.indigo)}>
                              {t("listFreedChip", { percent: h.freedPercent })}
                            </Badge>
                          )}
                        </>
                      ) : (
                        "—"
                      )}
                    </TableCell>
                    {/* HRP-862: the share as the coverage last computed it -
                        the list computes nothing. */}
                    <TableCell
                      className="tabular-nums"
                      data-testid={`coverage-row-${c.id}-automated`}
                      data-share={share ?? ""}
                    >
                      {s && share !== null
                        ? t("listAutomatedCell", {
                            hours: hours(s.hours.automated),
                            percent: Math.round(share),
                          })
                        : "—"}
                    </TableCell>
                    <TableCell
                      className="text-right"
                      data-testid={`coverage-row-${c.id}-next`}
                      data-key={typeof next === "object" ? next.key : "none"}
                    >
                      {/* The process screen reads `?focus=` and lights up the
                          steps the item is open on. */}
                      <Link
                        href={
                          typeof next === "object"
                            ? `/coverage/${c.id}?focus=${next.key}`
                            : `/coverage/${c.id}`
                        }
                        className={buttonVariants({
                          size: "sm",
                          variant:
                            typeof next === "object" &&
                            (next.key === "people" || next.key === "checkers")
                              ? "default"
                              : "outline",
                        })}
                      >
                        {typeof next === "object"
                          ? t(NEXT_LABEL[next.key])
                          : next === "breakdown"
                            ? t("listNextBreakDown")
                            : t("listNextOpen")}
                      </Link>
                      {next !== "open" && (
                        <p className="mt-1 text-xs text-muted-foreground">
                          {typeof next === "string"
                            ? t("listNextBreakDownSub")
                            : next.key === "bots"
                              ? t("listAiRoles", { count: next.count })
                              : t("listSteps", { count: next.count })}
                        </p>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <ContainerActions
                        container={c}
                        testIdPrefix={`coverage-row-${c.id}-btn`}
                        // Whatever it did, the list is read again.
                        onChanged={retry}
                        onDeleted={retry}
                      />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
