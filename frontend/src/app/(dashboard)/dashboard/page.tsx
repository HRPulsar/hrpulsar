"use client";

import Link from "next/link";
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useFormatter, useTranslations } from "next-intl";
import {
  AlertTriangle,
  ArrowRight,
  Clock,
  Info,
  Loader2,
  Sparkles,
} from "lucide-react";
import { EmployeeName } from "@/components/employees/employee-name";
import { LoadErrorState } from "@/components/load-error-state";
import { Button } from "@/components/ui/button";
import { Hint } from "@/components/ui/hint";
import { useAuth } from "@/context/auth-context";
import { usePermissions } from "@/hooks/use-permissions";
import { api, ApiError } from "@/lib/api";
import type { HrScope } from "@/lib/hr-metric-hints";
import { cn } from "@/lib/utils";
import { dictionaryItemLabel } from "@/lib/reference-labels";
import type { GroupedAssessmentList, Tenant } from "@/lib/types";

interface OnboardingStatus {
  needs_onboarding: boolean;
}

/** Loose shape of the next-intl translator so plain helpers below can take it
 * as an argument instead of being turned into components. */
type Translate = (
  key: string,
  values?: Record<string, string | number>,
) => string;

// --- Development loop (GET /analytics/dev-loop) ---

interface DevLoopStages {
  assessed: { covered: number; total_active: number; percent: number };
  gaps: { employees: number; competences: number; without_plan: number };
  developing: { open_pdps: number; gap_employees_with_plan: number };
  // HRP-766: the Completed tile answers over the period the reader
  // picked, so the window travels with the numbers instead of being
  // baked into their names.
  closed: {
    window_days: number;
    gaps_closed: number;
    // HRP-766: the tile leads with the plans finished in the window and
    // sub-lines the on-time subset of the same plans.
    plans_completed: number;
    plans_done_on_time: number;
  };
}

interface DevLoopFindingEmployee {
  id: string;
  name: string;
  division: string | null;
}

interface DevLoopFinding {
  code: string;
  severity: "alert" | "warn" | "info";
  count: number;
  /** HRP-941: set when ``count`` counts something other than people (plans). */
  employee_count?: number;
  employees: DevLoopFindingEmployee[];
  href: string;
}

// HRP-724: what moved in the chosen window. Sized by ``?days=``; every
// other number on the hero keeps its own fixed window.
interface LoopDynamics {
  days: number;
  plans_completed: number;
  competences_improved: number;
}

const DYNAMICS_PERIODS = [30, 90, 365] as const;

// HRP-766: the Completed bar is the on-time share of the plans it counts.
function onTimeShare(closed: {
  plans_completed: number;
  plans_done_on_time: number;
}): number {
  return closed.plans_completed > 0
    ? Math.round((closed.plans_done_on_time / closed.plans_completed) * 100)
    : 0;
}

interface DevLoop {
  stages: DevLoopStages;
  findings: DevLoopFinding[];
  dynamics: LoopDynamics;
  data_version: string;
  /** HRP-1150: whose loop this is - the read scope it was computed over. */
  scope?: HrScope;
}

interface AiSummary {
  summary: string;
  cached: boolean;
  data_version: string;
}

// --- Personal loop (GET /analytics/my-loop) ---

interface DictItem {
  id: string;
  type: string;
  title: string;
  i18n_key: string | null;
}

interface MyCompetence {
  competence_id: string;
  title: string;
  percent: number | null;
}

interface MyLoop {
  stages: {
    assessed: { finished_at: string | null; avg_percent: number | null };
    gaps: { competences: number; items: MyCompetence[] };
    developing: {
      pdp: {
        id: string;
        title: string;
        status: string;
        progress: number;
        deadline: string | null;
      } | null;
    };
    closed: {
      window_days: number;
      gaps_closed: number;
      plans_completed: number;
      plans_done_on_time: number;
    };
  };
  findings: { code: string; severity: "alert" | "warn" | "info"; count: number; href: string }[];
  strengths: { top: MyCompetence[]; rare_skills: MyCompetence[] };
  growth: {
    current_grade: DictItem | null;
    specialization: DictItem | null;
    next_grade: DictItem | null;
    missing: MyCompetence[];
  } | null;
  history: { finished_at: string; avg_percent: number }[];
  dynamics: LoopDynamics;
  data_version: string;
}

// --- Development loop hero ---

function Sparkline({ values }: { values: number[] }) {
  const w = 100;
  const h = 28;
  if (values.length < 2) {
    return <svg width={w} height={h} className="text-accent" />;
  }
  const max = Math.max(...values);
  const min = Math.min(...values);
  const span = max - min || 1;
  const pts = values
    .map((v, i) => {
      const x = (i / (values.length - 1)) * w;
      const y = h - ((v - min) / span) * (h - 2) - 1;
      return `${x},${y}`;
    })
    .join(" ");
  return (
    <svg width={w} height={h} className="text-accent" aria-hidden>
      <polyline
        points={pts}
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

// HRP-656: three tones and no more. `attention` is "nobody is on this",
// `warning` is "real but already handled", `positive` is "closed".
const STAGE_VALUE_TONE = {
  attention: "text-rose-600 dark:text-rose-400",
  warning: "text-amber-600 dark:text-amber-400",
  positive: "text-emerald-600 dark:text-emerald-400",
} as const;

const STAGE_BAR_TONE = {
  attention: "bg-rose-500",
  warning: "bg-amber-500",
  positive: "bg-emerald-500",
} as const;

type StageTone = keyof typeof STAGE_VALUE_TONE;

interface LoopStageSpec {
  key: string;
  href: string;
  value: string;
  sub: string;
  tone?: StageTone;
  /** Short chip next to the value — the part that needs someone today. */
  badge?: string;
  /** 0–100 → renders the stage's share bar under the value. */
  progress?: number;
  /** ≥2 points → renders a sparkline next to the value. */
  series?: number[];
  /** HRP-659: what this number actually counts. */
  hint?: string;
  /** HRP-724: a tile that is not a loop stage names its own testid. */
  testid?: string;
}

// HRP-844: the open statuses — everything but Done and Cancelled, the set the
// backend counts as `open_pdps` — preset on the list the In development tile
// opens, so the list holds exactly the plans the tile counted.
const OPEN_PDP_STATUSES = ["draft", "sent", "in_progress", "review", "returned"];

export const DEVELOPING_HREF = `/development?${OPEN_PDP_STATUSES.map(
  (s) => `status=${s}`,
).join("&")}`;

// HRP-907: the assessments the Active assessments block counts — everything
// not Done or Cancelled that a workflow can actually reach — and the filter
// its button opens the list with.
export const ACTIVE_ASSESSMENT_STATUSES = [
  "draft",
  "sent",
  "in_progress",
  "on_review",
] as const;

type ActiveAssessmentStatus = (typeof ACTIVE_ASSESSMENT_STATUSES)[number];

export const ACTIVE_ASSESSMENTS_HREF = `/assessments?${ACTIVE_ASSESSMENT_STATUSES.map(
  (s) => `status=${s}`,
).join("&")}`;

// HRP-638: every tile links to the list filtered down to the people it
// counted. A tile that opens the unfiltered roster makes the reader hunt
// for the ones the number was about.
export function buildStages(
  stages: DevLoopStages,
  dynamics: LoopDynamics,
  t: Translate,
): LoopStageSpec[] {
  return [
    {
      key: "assessed",
      // The actionable half of "78% assessed" is the other 22%.
      href: "/employees?issue=assessment_stale",
      value: `${stages.assessed.percent}%`,
      sub: t("stageAssessedSub", {
        covered: stages.assessed.covered,
        total: stages.assessed.total_active,
      }),
      // HRP-730: the actionable half of the tile, same badge the gaps stage
      // uses. No badge at zero — "0 unassessed" is not a task.
      badge:
        stages.assessed.total_active - stages.assessed.covered > 0
          ? t("stageAssessedNoAssessment", {
              count: stages.assessed.total_active - stages.assessed.covered,
            })
          : undefined,
      progress: stages.assessed.percent,
      hint: t("hintStageAssessed"),
    },
    {
      key: "gaps",
      href: "/employees?issue=competence_gap",
      value: String(stages.gaps.employees),
      sub: t("stageGapsSub", { count: stages.gaps.competences }),
      // HRP-656: a gap someone is already working on is the loop doing its
      // job — only the unplanned ones are worth an alarm.
      tone:
        stages.gaps.without_plan > 0
          ? "attention"
          : stages.gaps.employees > 0
            ? "warning"
            : undefined,
      badge:
        stages.gaps.without_plan > 0
          ? t("stageGapsNoPlan", { count: stages.gaps.without_plan })
          : undefined,
      progress:
        stages.assessed.total_active > 0
          ? Math.round(
              (stages.gaps.employees / stages.assessed.total_active) * 100,
            )
          : 0,
      hint: t("hintStageGaps"),
    },
    {
      key: "developing",
      href: DEVELOPING_HREF,
      value: String(stages.developing.open_pdps),
      sub: t("stageDevelopingSub", {
        count: stages.developing.gap_employees_with_plan,
      }),
      progress:
        stages.gaps.employees > 0
          ? Math.min(
              100,
              Math.round(
                (stages.developing.gap_employees_with_plan /
                  stages.gaps.employees) *
                  100,
              ),
            )
          : 0,
      hint: t("hintStageDeveloping"),
    },
    {
      key: "closed",
      // HRP-724: the list opens on the plans this tile counted — Done,
      // finished inside the same window.
      href: `/development?status=done&finished_days=${stages.closed.window_days}`,
      // HRP-766: headline and sub-line come from one set — plans finished
      // inside the window, of which the on-time ones are a subset. Leading
      // with closed competence gaps over a sub-line about plans read as
      // "Completed 1 / 2 plans completed on time".
      value: String(stages.closed.plans_completed),
      sub: t("stageClosedSub", {
        count: stages.closed.plans_done_on_time,
        days: stages.closed.window_days,
      }),
      tone: stages.closed.plans_completed > 0 ? "positive" : undefined,
      progress: onTimeShare(stages.closed),
      hint: t("hintStageClosed", { days: stages.closed.window_days }),
    },
    // HRP-724: the loop's own result over a period the reader picks —
    // "did the last quarter change anything", which the fixed-window
    // stages above cannot answer.
    {
      key: "dynamics",
      testid: "dashboard-loop-dynamics",
      href: `/development?status=done&finished_days=${dynamics.days}`,
      value: t("stageDynamicsValue", { count: dynamics.plans_completed }),
      sub: t("stageDynamicsSub", {
        count: dynamics.competences_improved,
        days: dynamics.days,
      }),
      tone:
        dynamics.plans_completed + dynamics.competences_improved > 0
          ? "positive"
          : undefined,
      hint: t("hintStageDynamics"),
    },
  ];
}

function StagesHero({
  title,
  subtitle,
  stages,
  testidPrefix,
  actions,
}: {
  title: string;
  subtitle: string;
  stages: LoopStageSpec[];
  testidPrefix: string;
  actions?: ReactNode;
}) {
  const t = useTranslations("dashboard");
  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card shadow-sm ring-1 ring-foreground/5">
      <div className="flex items-center justify-between gap-3 border-b border-border bg-muted/40 px-4 py-2.5">
        <h2 className="text-[15px] font-semibold tracking-tight">{title}</h2>
        <div className="flex items-center gap-3">
          <span className="truncate text-[11.5px] font-medium text-muted-foreground">
            {subtitle}
          </span>
          {actions}
        </div>
      </div>
      <div className="grid grid-cols-2 lg:flex">
        {stages.map((stage, i) => (
          <div key={stage.key} className="flex flex-1 items-stretch min-w-0">
            <div
              className={cn(
                "relative min-w-0 flex-1",
                i > 0 && "lg:border-l lg:border-border",
              )}
            >
              <Link
                href={stage.href}
                data-testid={stage.testid ?? `${testidPrefix}-${stage.key}`}
                className="flex h-full flex-col p-4 transition-colors hover:bg-muted/50"
              >
                <div className="truncate pr-5 text-[11.5px] font-semibold uppercase tracking-wide text-muted-foreground">
                  {t(`stage_${stage.key}`)}
                </div>
                <div className="mt-2.5 flex items-baseline justify-between gap-1.5">
                  <span className="flex items-baseline gap-2">
                    <span
                      className={cn(
                        "text-[30px] font-bold leading-none tracking-[-0.03em]",
                        stage.tone && STAGE_VALUE_TONE[stage.tone],
                      )}
                    >
                      {stage.value}
                    </span>
                    {stage.badge !== undefined && (
                      <span className="whitespace-nowrap rounded-full bg-rose-500/10 px-2 py-0.5 text-[11px] font-semibold text-rose-700 dark:text-rose-400">
                        {stage.badge}
                      </span>
                    )}
                  </span>
                  {stage.series && stage.series.length > 1 && (
                    <Sparkline values={stage.series} />
                  )}
                </div>
                {stage.progress !== undefined && (
                  <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-muted">
                    <div
                      className={cn(
                        "h-full rounded-full",
                        stage.tone ? STAGE_BAR_TONE[stage.tone] : "bg-accent",
                      )}
                      style={{ width: `${stage.progress}%` }}
                    />
                  </div>
                )}
                <div className="mt-2 line-clamp-2 text-[11.5px] leading-snug text-muted-foreground">
                  {stage.sub}
                </div>
              </Link>
              {/* Outside the anchor: a button inside a link is invalid HTML
                  and would navigate away instead of opening the tooltip. */}
              {stage.hint && (
                <Hint
                  text={stage.hint}
                  title={t(`stage_${stage.key}`)}
                  className="absolute right-3 top-3.5"
                  data-testid={
                    stage.testid
                      ? `${stage.testid}-hint`
                      : `${testidPrefix}-hint-${stage.key}`
                  }
                />
              )}
            </div>
            {i < stages.length - 1 && (
              <div className="relative hidden w-0 lg:block">
                <span className="absolute left-1/2 top-1/2 z-10 flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border border-border bg-card text-muted-foreground">
                  <ArrowRight className="h-3.5 w-3.5" />
                </span>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

// HRP-724: component state, not the URL — the period is how one reader is
// looking at the hero right now, not a place anyone links to.
function DynamicsPeriod({
  days,
  onChange,
}: {
  days: number;
  onChange: (days: number) => void;
}) {
  const t = useTranslations("dashboard");
  return (
    <div
      className="flex shrink-0 items-center gap-0.5 rounded-md border border-border bg-card p-0.5"
      role="group"
      aria-label={t("dynamicsPeriodLabel")}
      data-testid="dashboard-dynamics-period"
    >
      {DYNAMICS_PERIODS.map((value) => (
        <button
          key={value}
          type="button"
          onClick={() => onChange(value)}
          aria-pressed={value === days}
          className={cn(
            "rounded px-1.5 py-0.5 text-[11px] font-semibold transition-colors",
            value === days
              ? "bg-accent text-accent-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
          data-testid={`dashboard-dynamics-period-${value}`}
        >
          {t("dynamicsPeriodDays", { days: value })}
        </button>
      ))}
    </div>
  );
}

function DevLoopHero({
  loop,
  days,
  onDaysChange,
}: {
  loop: DevLoop;
  days: number;
  onDaysChange: (days: number) => void;
}) {
  const t = useTranslations("dashboard");
  return (
    <StagesHero
      title={t("loopTitle")}
      subtitle={t("loopSubtitle")}
      stages={buildStages(loop.stages, loop.dynamics, t)}
      testidPrefix="dashboard-loop-stage"
      actions={<DynamicsPeriod days={days} onChange={onDaysChange} />}
    />
  );
}

// --- Action queue ---

const SEVERITY_STYLES: Record<DevLoopFinding["severity"], string> = {
  alert: "bg-red-500/10 text-red-700 dark:text-red-400",
  warn: "bg-amber-500/10 text-amber-700 dark:text-amber-400",
  info: "bg-accent/10 text-accent",
};

function SeverityIcon({ severity }: { severity: DevLoopFinding["severity"] }) {
  if (severity === "alert") return <AlertTriangle className="h-3.5 w-3.5" />;
  if (severity === "warn") return <Clock className="h-3.5 w-3.5" />;
  return <Info className="h-3.5 w-3.5" />;
}

// HRP-638: the names are the shortest path to the person — the payload has
// carried their ids all along, so each one links straight to the card
// (HRP-829 REDO: where the card opens) and the "+N more" tail opens the same
// filtered list the CTA does.
function FindingSubline({
  finding,
  t,
}: {
  finding: DevLoopFinding;
  t: Translate;
}) {
  if (finding.employees.length === 0) return null;
  const rest = (finding.employee_count ?? finding.count) - finding.employees.length;
  return (
    <div className="mt-0.5 truncate text-[11.5px] text-muted-foreground">
      {finding.employees.map((employee, index) => (
        <Fragment key={employee.id}>
          {index > 0 && ", "}
          <EmployeeName
            employeeId={employee.id}
            linkClassName="hover:text-foreground hover:underline"
            testId={`dashboard-action-${finding.code}-employee`}
          >
            {employee.name}
          </EmployeeName>
        </Fragment>
      ))}
      {rest > 0 && (
        <>
          {" "}
          <Link
            href={finding.href}
            className="hover:text-foreground hover:underline"
            data-testid={`dashboard-action-${finding.code}-more`}
          >
            {t("andMore", { count: rest })}
          </Link>
        </>
      )}
    </div>
  );
}

type AiState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "done"; text: string }
  | { status: "error"; message?: string };

// The daily-cap 429 carries a localized explanation — surfacing the
// generic "try again" for it would invite the user to keep burning the
// counter with retries that can only fail until tomorrow.
function aiErrorState(err: unknown): AiState {
  return {
    status: "error",
    message:
      err instanceof ApiError && err.status === 429 ? err.message : undefined,
  };
}

function ActionQueue({
  findings,
  dataVersion,
}: {
  findings: DevLoopFinding[];
  dataVersion: string;
}) {
  const t = useTranslations("dashboard");
  // HRP-822: the summary is a POST on the analytics section, so a caller
  // the matrix leaves at `view` reads the loop without the button that
  // would answer 403.
  const { canManageSection } = usePermissions();
  const [ai, setAi] = useState<AiState>({ status: "idle" });

  async function explain() {
    setAi({ status: "loading" });
    try {
      // data_version lets a cache hit on the backend skip re-aggregating
      // the loop — and pins the summary to the state on screen.
      const res = await api.post<AiSummary>("/analytics/dev-loop/ai-summary", {
        data_version: dataVersion,
      });
      setAi({ status: "done", text: res.summary });
    } catch (err) {
      setAi(aiErrorState(err));
    }
  }

  return (
    <div className="flex flex-col overflow-hidden rounded-xl border border-border bg-card ring-1 ring-foreground/5">
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold">{t("queueTitle")}</h3>
          <Hint text={t("hintQueue")} data-testid="dashboard-hint-queue" />
          <span className="rounded-full bg-accent/10 px-1.5 py-0.5 text-[11px] font-semibold text-accent">
            {t("queueCount", { count: findings.length })}
          </span>
        </div>
        {ai.status !== "done" && canManageSection("analytics") && (
          <Button
            size="sm"
            variant="ghost"
            className="text-accent hover:text-accent"
            disabled={ai.status === "loading"}
            onClick={explain}
            data-testid="dashboard-ai-summary-btn"
          >
            {ai.status === "loading" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" />
            )}
            {ai.status === "loading" ? t("aiExplaining") : t("aiExplain")}
          </Button>
        )}
      </div>
      {ai.status === "error" && (
        <div className="border-b border-border bg-red-500/5 px-4 py-2 text-[12px] text-red-700 dark:text-red-400">
          {ai.message ?? t("aiSummaryFailed")}
        </div>
      )}
      {ai.status === "done" && (
        <div
          className="flex gap-2.5 border-b border-border bg-accent/5 px-4 py-3"
          data-testid="dashboard-ai-summary-panel"
        >
          <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" />
          <div>
            <div className="text-[11px] font-semibold uppercase tracking-wide text-accent">
              {t("aiSummaryTitle")}
            </div>
            <p className="mt-1 text-[13px] leading-relaxed">{ai.text}</p>
          </div>
        </div>
      )}
      {findings.length === 0 ? (
        <div className="px-4 py-6 text-center text-sm text-muted-foreground">
          {t("queueEmpty")}
        </div>
      ) : (
        <ul className="divide-y divide-border">
          {findings.map((finding) => {
            return (
              <li
                key={finding.code}
                className="flex items-center gap-3 px-4 py-2.5"
                data-testid={`dashboard-action-${finding.code}`}
              >
                <span
                  className={cn(
                    "flex h-7 w-7 shrink-0 items-center justify-center rounded-md",
                    SEVERITY_STYLES[finding.severity],
                  )}
                >
                  <SeverityIcon severity={finding.severity} />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="text-[13px] font-medium">
                    {t(`finding_${finding.code}`, { count: finding.count })}
                  </div>
                  <FindingSubline finding={finding} t={t} />
                </div>
                <Button
                  size="sm"
                  variant="outline"
                  render={<Link href={finding.href} />}
                  data-testid="dashboard-action-cta"
                >
                  {t(`findingCta_${finding.code}`, { count: finding.count })}
                </Button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

// --- Personal dashboard (employee view) ---

export function buildMyStages(
  loop: MyLoop,
  t: Translate,
  formatDate: (iso: string) => string,
): LoopStageSpec[] {
  const { assessed, gaps, developing, closed } = loop.stages;
  const pdp = developing.pdp;
  return [
    {
      key: "assessed",
      href: "/assessments",
      value: assessed.avg_percent !== null ? `${assessed.avg_percent}%` : "—",
      sub:
        assessed.finished_at !== null
          ? t("myStageAssessedSub", { date: formatDate(assessed.finished_at) })
          : t("myStageAssessedEmpty"),
      series: loop.history.map((h) => h.avg_percent),
      hint: t("hintMyStageAssessed"),
    },
    {
      key: "gaps",
      href: "/development",
      value: String(gaps.competences),
      sub:
        gaps.competences > 0
          ? gaps.items.map((g) => g.title).join(", ")
          : t("myStageGapsEmpty"),
      // HRP-656: same rule as the manager hero, and the same condition the
      // backend puts behind `gap_without_plan` — a gap an open plan already
      // covers is the loop working, only an unowned one earns the red.
      tone: gaps.competences === 0 ? undefined : pdp ? "warning" : "attention",
      hint: t("hintMyStageGaps"),
    },
    {
      key: "developing",
      // HRP-712: the payload has carried the plan's id all along, so the
      // tile opens the plan itself. Landing on the list and hunting for
      // the one plan the tile just described is a step nobody needs.
      href: pdp ? `/development/${pdp.id}` : "/development",
      value: pdp ? `${pdp.progress}%` : "—",
      sub: pdp ? pdp.title : t("myStageNoPlan"),
      progress: pdp ? pdp.progress : undefined,
      hint: t("hintMyStageDeveloping"),
    },
    {
      key: "closed",
      href: `/development?status=done&finished_days=${closed.window_days}`,
      // HRP-766: same rule as the company hero — my finished plans, and
      // how many of those met their deadline.
      value: String(closed.plans_completed),
      sub: t("stageClosedSub", {
        count: closed.plans_done_on_time,
        days: closed.window_days,
      }),
      tone: closed.plans_completed > 0 ? "positive" : undefined,
      progress: onTimeShare(closed),
      hint: t("hintMyStageClosed", { days: closed.window_days }),
    },
    // HRP-724: the same period question on the personal hero — my plans
    // finished and my competences raised since the window opened.
    {
      key: "dynamics",
      testid: "dashboard-my-dynamics",
      href: `/development?status=done&finished_days=${loop.dynamics.days}`,
      value: t("stageDynamicsValue", {
        count: loop.dynamics.plans_completed,
      }),
      sub: t("stageDynamicsSub", {
        count: loop.dynamics.competences_improved,
        days: loop.dynamics.days,
      }),
      tone:
        loop.dynamics.plans_completed + loop.dynamics.competences_improved > 0
          ? "positive"
          : undefined,
      hint: t("hintMyStageDynamics"),
    },
  ];
}

function MyActionQueue({
  findings,
  dataVersion,
}: {
  findings: MyLoop["findings"];
  dataVersion: string;
}) {
  const t = useTranslations("dashboard");
  const [ai, setAi] = useState<AiState>({ status: "idle" });

  async function explain() {
    setAi({ status: "loading" });
    try {
      const res = await api.post<AiSummary>("/analytics/my-loop/ai-summary", {
        data_version: dataVersion,
      });
      setAi({ status: "done", text: res.summary });
    } catch (err) {
      setAi(aiErrorState(err));
    }
  }

  return (
    <div className="flex flex-col overflow-hidden rounded-xl border border-border bg-card ring-1 ring-foreground/5">
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold">{t("myQueueTitle")}</h3>
          <Hint text={t("hintMyQueue")} data-testid="dashboard-my-hint-queue" />
          <span className="rounded-full bg-accent/10 px-1.5 py-0.5 text-[11px] font-semibold text-accent">
            {t("queueCount", { count: findings.length })}
          </span>
        </div>
        {ai.status !== "done" && (
          <Button
            size="sm"
            variant="ghost"
            className="text-accent hover:text-accent"
            disabled={ai.status === "loading"}
            onClick={explain}
            data-testid="dashboard-my-ai-btn"
          >
            {ai.status === "loading" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" />
            )}
            {ai.status === "loading" ? t("aiExplaining") : t("myAiExplain")}
          </Button>
        )}
      </div>
      {ai.status === "error" && (
        <div className="border-b border-border bg-red-500/5 px-4 py-2 text-[12px] text-red-700 dark:text-red-400">
          {ai.message ?? t("aiSummaryFailed")}
        </div>
      )}
      {ai.status === "done" && (
        <div
          className="flex gap-2.5 border-b border-border bg-accent/5 px-4 py-3"
          data-testid="dashboard-my-ai-panel"
        >
          <Sparkles className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" />
          <div>
            <div className="text-[11px] font-semibold uppercase tracking-wide text-accent">
              {t("myAiSummaryTitle")}
            </div>
            <p className="mt-1 text-[13px] leading-relaxed">{ai.text}</p>
          </div>
        </div>
      )}
      {findings.length === 0 ? (
        <div className="px-4 py-6 text-center text-sm text-muted-foreground">
          {t("myQueueEmpty")}
        </div>
      ) : (
        <ul className="divide-y divide-border">
          {findings.map((finding) => (
            <li
              key={finding.code}
              className="flex items-center gap-3 px-4 py-2.5"
              data-testid={`dashboard-my-action-${finding.code}`}
            >
              <span
                className={cn(
                  "flex h-7 w-7 shrink-0 items-center justify-center rounded-md",
                  SEVERITY_STYLES[finding.severity],
                )}
              >
                <SeverityIcon severity={finding.severity} />
              </span>
              <div className="min-w-0 flex-1 text-[13px] font-medium">
                {t(`myFinding_${finding.code}`, { count: finding.count })}
              </div>
              <Button
                size="sm"
                variant="outline"
                render={<Link href={finding.href} />}
                data-testid="dashboard-my-action-cta"
              >
                {t(`myFindingCta_${finding.code}`)}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function StrengthsCard({ strengths }: { strengths: MyLoop["strengths"] }) {
  const t = useTranslations("dashboard");
  const rareIds = new Set(strengths.rare_skills.map((s) => s.competence_id));
  const rows = [
    ...strengths.top,
    ...strengths.rare_skills.filter(
      (s) => !strengths.top.some((x) => x.competence_id === s.competence_id),
    ),
  ];
  return (
    <div
      className="flex flex-col overflow-hidden rounded-xl border border-border bg-card ring-1 ring-foreground/5"
      data-testid="dashboard-my-strengths"
    >
      <div className="flex items-center gap-2 border-b border-border px-4 py-2.5">
        <h3 className="text-sm font-semibold">{t("myStrengthsTitle")}</h3>
        <Hint
          text={t("hintMyStrengths")}
          data-testid="dashboard-my-hint-strengths"
        />
      </div>
      {rows.length === 0 ? (
        <div className="px-4 py-6 text-center text-sm text-muted-foreground">
          {t("myStrengthsEmpty")}
        </div>
      ) : (
        <div className="flex-1 p-4">
          <ul className="space-y-2.5">
            {rows.map((s) => (
              <li key={s.competence_id} className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate text-[13px]">
                  {s.title}
                </span>
                {rareIds.has(s.competence_id) && (
                  <span className="rounded-full bg-accent/10 px-1.5 py-0.5 text-[11px] font-semibold text-accent">
                    {t("myRareBadge")}
                  </span>
                )}
                <span className="font-mono text-xs font-semibold tabular-nums">
                  {s.percent}%
                </span>
              </li>
            ))}
          </ul>
          {strengths.rare_skills.length > 0 && (
            <p className="mt-3 text-[11.5px] text-muted-foreground">
              {t("myRareHint")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}

function GrowthCard({ growth }: { growth: NonNullable<MyLoop["growth"]> }) {
  const t = useTranslations("dashboard");
  const tRef = useTranslations("reference");
  return (
    <div
      className="flex flex-col overflow-hidden rounded-xl border border-border bg-card ring-1 ring-foreground/5"
      data-testid="dashboard-my-growth"
    >
      <div className="flex items-center gap-2 border-b border-border px-4 py-2.5">
        <h3 className="text-sm font-semibold">{t("myGrowthTitle")}</h3>
        <Hint text={t("hintMyGrowth")} data-testid="dashboard-my-hint-growth" />
      </div>
      <div className="flex-1 p-4">
        {growth.next_grade && (
          <p className="text-[13px] font-medium">
            {t("myGrowthNext", {
              grade: dictionaryItemLabel(tRef, growth.next_grade),
            })}
          </p>
        )}
        {growth.missing.length > 0 ? (
          <>
            <p className="mt-2 text-[11.5px] text-muted-foreground">
              {t("myGrowthMissing")}
            </p>
            <ul className="mt-2 space-y-1.5">
              {growth.missing.map((m) => (
                <li key={m.competence_id} className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-[13px]">
                    {m.title}
                  </span>
                  <span className="font-mono text-xs text-muted-foreground tabular-nums">
                    {m.percent !== null ? `${m.percent}%` : "—"}
                  </span>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="mt-2 text-[11.5px] text-muted-foreground">
            {t("myGrowthReady")}
          </p>
        )}
      </div>
      <div className="border-t border-border bg-muted px-4 py-3 text-right">
        <Button
          size="sm"
          className="bg-accent text-accent-foreground hover:bg-accent/90"
          render={<Link href="/development" />}
          data-testid="dashboard-my-growth-cta"
        >
          {t("myGrowthCta")}
        </Button>
      </div>
    </div>
  );
}

function MyDashboard({
  loop,
  days,
  onDaysChange,
}: {
  loop: MyLoop;
  days: number;
  onDaysChange: (days: number) => void;
}) {
  const t = useTranslations("dashboard");
  const { canViewSection } = usePermissions();
  // HRP-624: reuses the header menu's label rather than minting a second key
  // for the same words.
  const tNav = useTranslations("sidebar");
  const format = useFormatter();
  const stages = buildMyStages(loop, t, (iso) =>
    format.dateTime(new Date(iso), { dateStyle: "medium" }),
  );
  return (
    <>
      <StagesHero
        title={t("myLoopTitle")}
        subtitle={t("myLoopSubtitle")}
        stages={stages}
        testidPrefix="dashboard-my-stage"
        actions={<DynamicsPeriod days={days} onChange={onDaysChange} />}
      />
      {/* HRP-829 REDO: no own card to open with the section closed. */}
      {canViewSection("employees") && (
        <div className="flex justify-end">
          <Button
            size="sm"
            variant="outline"
            render={<Link href="/employees/me" />}
            data-testid="dashboard-link-my-profile"
          >
            {tNav("myProfile")}
          </Button>
        </div>
      )}
      <MyActionQueue findings={loop.findings} dataVersion={loop.data_version} />
      <div className="grid gap-4 lg:grid-cols-2">
        <StrengthsCard strengths={loop.strengths} />
        {loop.growth && <GrowthCard growth={loop.growth} />}
      </div>
    </>
  );
}

// --- Active assessments (HRP-907) ---

type CycleCounts = Record<ActiveAssessmentStatus, number>;

/** The grouped-list query for the active statuses from stage ``i`` on. */
export function stageSuffixQuery(i: number): string {
  const params = new URLSearchParams({ limit: "1" });
  for (const s of ACTIVE_ASSESSMENT_STATUSES.slice(i)) params.append("status", s);
  return params.toString();
}

/**
 * Rows of the grouped list (a mass assessment is one row) per stage. A
 * status filter matches a mass assessment when any of its assessments is
 * in that status, so per-status totals would count it more than once;
 * instead each row sits under its furthest stage: ``totals[i]`` counts the
 * rows matching stage ``i`` or later, and a stage's own count is the
 * difference to the next one. They add up to the list the button opens.
 */
export function cycleCountsFromSuffixTotals(totals: number[]): CycleCounts {
  return Object.fromEntries(
    ACTIVE_ASSESSMENT_STATUSES.map((s, i) => [s, totals[i] - (totals[i + 1] ?? 0)]),
  ) as CycleCounts;
}

/** Launched = out of preparation: sent, being taken or on review. */
export function cycleStats(counts: CycleCounts) {
  const launched = counts.sent + counts.in_progress + counts.on_review;
  const total = launched + counts.draft;
  return {
    launched,
    total,
    percent: total > 0 ? Math.round((launched / total) * 100) : 0,
  };
}

function CycleCard({ counts }: { counts: CycleCounts }) {
  const router = useRouter();
  const t = useTranslations("dashboard");
  const { launched, total, percent } = cycleStats(counts);

  const segments = [
    { key: "sent", label: t("segmentSent"), count: counts.sent, className: "bg-accent" },
    {
      key: "inProgress",
      label: t("segmentInProgress"),
      count: counts.in_progress,
      className: "bg-accent/75",
    },
    {
      key: "inReview",
      label: t("segmentInReview"),
      count: counts.on_review,
      className: "bg-accent/50",
    },
    {
      key: "preparing",
      label: t("segmentPreparing"),
      count: counts.draft,
      className: "bg-accent/20",
    },
  ];

  // HRP-658: one full-width row instead of a half-empty two-column grid —
  // number, bar, legend and the CTA all read left to right.
  const cta = (
    <Button
      size="sm"
      className="bg-accent text-accent-foreground hover:bg-accent/90"
      onClick={() => router.push(ACTIVE_ASSESSMENTS_HREF)}
      data-testid="dashboard-cycle-cta"
    >
      {t("openAssessments")}
    </Button>
  );

  return (
    <div className="overflow-hidden rounded-xl border border-border bg-card shadow-sm ring-1 ring-foreground/5">
      <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-2.5">
        <div className="flex items-center gap-2">
          <h3 className="text-sm font-semibold">{t("cycleTitle")}</h3>
          <Hint text={t("hintCycle")} data-testid="dashboard-hint-cycle" />
        </div>
        <span className="font-mono text-[11px] text-muted-foreground">
          {total > 0
            ? t("cycleAssessmentsCount", { count: total })
            : t("noActiveCycle")}
        </span>
      </div>
      {total > 0 ? (
        <div className="flex flex-wrap items-center gap-x-8 gap-y-4 px-4 py-4">
          <div>
            <div className="text-[30px] font-bold leading-none tracking-[-0.03em]">
              {percent}%
            </div>
            <div className="mt-1.5 text-xs text-muted-foreground">
              {t("cycleLaunchedOf", { launched, total })}
            </div>
          </div>
          <div className="min-w-[16rem] flex-1">
            <div className="flex h-2.5 overflow-hidden rounded-full bg-muted">
              {segments.map((s) =>
                s.count > 0 ? (
                  <div
                    key={s.key}
                    className={s.className}
                    style={{ width: `${(s.count / total) * 100}%` }}
                    title={`${s.label}: ${s.count}`}
                  />
                ) : null,
              )}
            </div>
            <div className="mt-2.5 flex flex-wrap gap-x-4 gap-y-1.5 text-[11.5px]">
              {segments.map((s) => (
                <div key={s.key} className="flex items-center gap-1.5">
                  <span className={cn("h-2 w-2 rounded-sm", s.className)} />
                  <span className="text-muted-foreground">{s.label}</span>
                  <span className="font-mono font-semibold">{s.count}</span>
                </div>
              ))}
            </div>
          </div>
          {cta}
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-4">
          <p className="text-sm text-muted-foreground">{t("cycleEmpty")}</p>
          {cta}
        </div>
      )}
    </div>
  );
}

// --- Page ---

interface DashboardData {
  tenant: Tenant | null;
  /** HRP-907: active assessments per status, each the list's own `total`. */
  cycleCounts: CycleCounts | null;
  /** null → endpoint unavailable for this role, hide the loop surfaces. */
  loop: DevLoop | null;
  /** Personal loop — loaded when the company loop is unavailable. */
  myLoop: MyLoop | null;
}

const EMPTY_DATA: DashboardData = {
  tenant: null,
  cycleCounts: null,
  loop: null,
  myLoop: null,
};

export default function DashboardPage() {
  const router = useRouter();
  const t = useTranslations("dashboard");
  const tCommon = useTranslations("common");
  const tSections = useTranslations("sections");
  const { user } = useAuth();
  // HRP-820: primitives, not the `sections` object itself, so the load
  // effect below re-runs only when an answer actually flips - not on every
  // `/auth/me` re-fetch that leaves both sections exactly where they were.
  const opensAssessments = Boolean(user?.sections?.assessments);
  const opensAnalytics = Boolean(user?.sections?.analytics);
  const [data, setData] = useState<DashboardData>(EMPTY_DATA);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  // HRP-724: only the dynamics block reads this, so flipping it refetches
  // the one endpoint that answers differently — not the whole dashboard.
  const [dynamicsDays, setDynamicsDays] = useState(90);
  const dynamicsRequestId = useRef(0);

  async function changeDynamicsPeriod(days: number) {
    const path = data.loop ? "/analytics/dev-loop" : "/analytics/my-loop";
    const key = data.loop ? "loop" : "myLoop";
    const requestId = ++dynamicsRequestId.current;
    const next = await api
      .get<DevLoop | MyLoop>(`${path}?days=${days}`)
      .catch(() => null);
    // Period and numbers move together, from the same response: a failed
    // refetch must not leave the old figures sitting under a newly
    // highlighted button, and the slower of two quick flips must not win.
    if (!next || dynamicsRequestId.current !== requestId) return;
    setData((d) => ({ ...d, [key]: next }));
    setDynamicsDays(next.dynamics.days);
  }

  useEffect(() => {
    async function load() {
      setLoading(true);
      setFailed(false);
      try {
        if (!user?.is_platform_admin) {
          // A shared read every role passes (HRP-828, core/sections.py), so
          // a failure here is a real one: it reaches the retry state below
          // rather than skipping the onboarding redirect without a word.
          const onboarding = await api.get<OnboardingStatus>("/onboarding/status");
          if (onboarding.needs_onboarding) {
            router.replace("/onboarding");
            return;
          }
        }
        // HRP-820: a section the matrix closed is not asked for - /auth/me
        // already said so, and a 403 toast is not how a closed tile looks.
        const [t, asmts, loop] = await Promise.allSettled([
          api.get<Tenant>("/company"),
          // HRP-907: `total`s instead of counting a 100-row page, which
          // capped every number at 100 - read from the grouped list the
          // button opens, so the number is that list's row count.
          opensAssessments
            ? Promise.all(
                ACTIVE_ASSESSMENT_STATUSES.map((_, i) =>
                  api
                    .get<GroupedAssessmentList>(
                      `/assessments-grouped?${stageSuffixQuery(i)}`,
                    )
                    .then((r) => r.total),
                ),
              ).then(cycleCountsFromSuffixTotals)
            : Promise.resolve<CycleCounts | null>(null),
          opensAnalytics
            ? api.get<DevLoop>("/analytics/dev-loop")
            : Promise.reject(new ApiError(403, "section closed")),
        ]);
        // Company loop is admin/manager-only; a 403 (role denied) falls
        // back to the personal loop. Other failures (network, 500) keep
        // both null so a transient error doesn't flip an admin into the
        // employee view (404 on my-loop = no employee profile → neither).
        // A matrix-closed `analytics` section lands here too - it is the
        // locally built `ApiError(403, "section closed")` above, not a
        // real response, so a reader of `loop.reason` is not misled (HRP-820).
        // HRP-1150: a company loop whose scope is the reader alone is
        // the personal one in a team's layout - an employee whose role the
        // tenant handed "Analytics", a manager of no division. Same view
        // as with the section closed; the Analytics page stays theirs.
        // The team loop goes only once the personal one has loaded: no
        // employee profile (404) or a failed read keeps the view it had.
        const ownOnly = loop.status === "fulfilled" && loop.value.scope === "own";
        let myLoop: MyLoop | null = null;
        if (
          ownOnly ||
          (loop.status === "rejected" &&
            loop.reason instanceof ApiError &&
            loop.reason.status === 403)
        ) {
          myLoop = await api.get<MyLoop>("/analytics/my-loop").catch(() => null);
        }
        setData({
          tenant: t.status === "fulfilled" ? t.value : null,
          cycleCounts: asmts.status === "fulfilled" ? asmts.value : null,
          loop: loop.status === "fulfilled" && !(ownOnly && myLoop) ? loop.value : null,
          myLoop,
        });
        // Everything down (backend unreachable, expired session mid-race)
        // must not render as an eerily empty-but-healthy dashboard.
        // A section the matrix closed never touched the network, so its
        // slot is neutral here, not a vote for "everything is down": a
        // skipped /assessments must not, by itself, make `failed` any
        // easier to reach, nor any harder to reach.
        setFailed(
          t.status === "rejected" &&
            (!opensAssessments || asmts.status === "rejected") &&
            loop.status === "rejected" &&
            myLoop === null,
        );
      } catch {
        setFailed(true);
      } finally {
        setLoading(false);
      }
    }
    load();
  }, [router, user?.is_platform_admin, opensAssessments, opensAnalytics, attempt]);


  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        {tCommon("loading")}
      </div>
    );
  }

  if (failed) {
    return (
      <LoadErrorState
        testIdPrefix="dashboard"
        onRetry={() => setAttempt((a) => a + 1)}
      />
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-2">
        <h1
          className="text-2xl font-semibold tracking-tight"
          data-testid="dashboard-title"
        >
          {data.tenant?.name || t("title")}
        </h1>
        <Hint text={tSections("dashboard.hint")} data-testid="dashboard-hint-title" />
      </div>

      {data.loop && (
        <DevLoopHero
          loop={data.loop}
          days={dynamicsDays}
          onDaysChange={changeDynamicsPeriod}
        />
      )}

      {data.loop && (
        <ActionQueue
          findings={data.loop.findings}
          dataVersion={data.loop.data_version}
        />
      )}

      {!data.loop && data.myLoop && (
        <MyDashboard
          loop={data.myLoop}
          days={dynamicsDays}
          onDaysChange={changeDynamicsPeriod}
        />
      )}

      {!data.myLoop && data.cycleCounts && <CycleCard counts={data.cycleCounts} />}
    </div>
  );
}
