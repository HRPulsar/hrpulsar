"use client";

import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { api } from "@/lib/api";
import { toast } from "sonner";
// HRP-512: salary benchmarks are money — the currency comes from the
// site profile (NEXT_PUBLIC_BILLING_CURRENCY), never a hardcoded "$".
import { formatMoney, getBillingCurrency } from "@/lib/currency";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Button } from "@/components/ui/button";
import { Hint } from "@/components/ui/hint";
import { gradeTitleLabel } from "@/lib/reference-labels";
import { usePermissions } from "@/hooks/use-permissions";
import { type HrScope, hrMetricHintKey, hrScope } from "@/lib/hr-metric-hints";

interface AssessmentStats {
  total: number;
  by_status: Record<string, number>;
  avg_score: number | null;
}

interface PDPStats {
  total: number;
  by_status: Record<string, number>;
  avg_progress: number;
}

interface MatrixDivision {
  id: string;
  name: string;
}

interface MatrixSpecialization {
  id: string;
  title: string;
}

interface MatrixCell {
  division_id: string;
  specialization_id: string;
  headcount: number;
  active: boolean;
}

interface DivisionMatrix {
  divisions: MatrixDivision[];
  specializations: MatrixSpecialization[];
  cells: MatrixCell[];
}

interface BenchmarkGrade {
  grade_id: string;
  grade_title: string;
  avg_salary: number;
  count: number;
}

interface BenchmarkSpecialization {
  specialization_id: string;
  specialization_title: string;
  avg_salary: number;
  count: number;
}

interface CompensationBenchmark {
  by_grade: BenchmarkGrade[];
  by_specialization: BenchmarkSpecialization[];
}


// HRP-732: HR metrics over a period. Each metric says how exact it is; the
// approximate ones carry a visible mark and their formula, and the ones this
// workspace has no signal for are named rather than silently dropped.
interface HrMetric {
  code: string;
  kind: "exact" | "approx" | "no_data";
  before: number | null;
  now: number | null;
  change_pct: number | null;
  unit: string;
}

const HR_METRIC_PERIODS = [30, 90, 365];

function HrMetricValue({ value, unit }: { value: number | null; unit: string }) {
  const t = useTranslations("analytics");
  if (value === null) return <>{"\u2014"}</>;
  return (
    <>
      {unit === "percent"
        ? `${value}%`
        : unit === "months"
          ? t("hrMetricValueMonths", { value })
          : value}
    </>
  );
}

function HrMetrics({ scope, onScope }: { scope: HrScope; onScope: (scope: HrScope) => void }) {
  const t = useTranslations("analytics");
  // HRP-822 (QA 22.10): Turnover is admin, hr and manager's whatever the
  // matrix says - the API leaves it out below them too.
  const { canViewHrData } = usePermissions();
  const [days, setDays] = useState(90);
  // null = nothing loaded for this period yet; the block stays blank rather
  // than flashing "nothing could be calculated" on first paint.
  const [metrics, setMetrics] = useState<HrMetric[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    api
      .get<{ metrics: HrMetric[]; scope?: string }>(`/analytics/hr-metrics?days=${days}`)
      .then((r) => {
        if (!current) return;
        setMetrics(r.metrics.filter((m) => canViewHrData || m.code !== "turnover"));
        onScope(hrScope(r.scope));
      })
      .catch(() => {
        if (current) setFailed(true);
      });
    return () => {
      current = false;
    };
  }, [days, canViewHrData, onScope]);

  function changePeriod(value: number) {
    if (value === days) return;
    // Period and numbers move together: the old figures must not sit under
    // a newly highlighted button while the refetch is in flight.
    setMetrics(null);
    setFailed(false);
    setDays(value);
  }

  const shown = (metrics ?? []).filter((m) => m.kind !== "no_data");
  const missing = (metrics ?? []).filter((m) => m.kind === "no_data");

  return (
    <div data-testid="analytics-hr-metrics">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">{t("hrMetricsTitle")}</h2>
        <div
          className="flex shrink-0 items-center gap-0.5 rounded-md border border-border bg-card p-0.5"
          role="group"
          data-testid="analytics-hr-metrics-period"
        >
          {HR_METRIC_PERIODS.map((value) => (
            <button
              key={value}
              type="button"
              onClick={() => changePeriod(value)}
              aria-pressed={value === days}
              className={
                value === days
                  ? "rounded bg-accent px-2 py-0.5 text-[11px] font-semibold text-accent-foreground"
                  : "rounded px-2 py-0.5 text-[11px] font-semibold text-muted-foreground hover:text-foreground"
              }
              data-testid={`analytics-hr-metrics-period-${value}`}
            >
              {t("hrMetricsPeriod", { days: value })}
            </button>
          ))}
        </div>
      </div>
      {failed ? (
        <p className="text-sm text-muted-foreground">{t("hrMetricsLoadFailed")}</p>
      ) : metrics === null ? null : shown.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("hrMetricsEmpty")}</p>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {shown.map((m) => (
            <Card key={m.code} data-testid={`analytics-hr-metric-${m.code}`}>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-1.5 text-sm font-medium text-muted-foreground">
                  {t(`hrMetric_${m.code}`)}
                  {m.kind === "approx" && (
                    <span className="rounded-full bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700 dark:text-amber-400">
                      {t("hrMetricsEstimate")}
                    </span>
                  )}
                  <Hint
                    text={t(hrMetricHintKey(m.code, scope))}
                    title={t(`hrMetric_${m.code}`)}
                    data-testid={`analytics-hr-metric-${m.code}-hint`}
                  />
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="flex items-baseline gap-2">
                  <span className="text-lg text-muted-foreground">
                    <HrMetricValue value={m.before} unit={m.unit} />
                  </span>
                  <span className="text-muted-foreground">{"\u2192"}</span>
                  <span className="text-3xl font-bold">
                    <HrMetricValue value={m.now} unit={m.unit} />
                  </span>
                </div>
                <div className="mt-1 text-[12px] text-muted-foreground">
                  {m.change_pct === null
                    ? t("hrMetricsNoBaseline")
                    : `${m.change_pct > 0 ? "+" : ""}${m.change_pct}%`}
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}
      {missing.length > 0 && (
        <p
          className="mt-3 text-[12px] text-muted-foreground"
          data-testid="analytics-hr-metrics-missing"
        >
          {/* HRP-732 REDO: each name carries the same hint its card would,
              so "no data" comes with what the metric needs to appear. */}
          {t("hrMetricsNoDataLead")}{" "}
          {missing.map((m, index) => (
            <span key={m.code} className="inline-flex items-center gap-1">
              {index > 0 && ", "}
              {t(`hrMetric_${m.code}`)}
              <Hint
                text={t(hrMetricHintKey(m.code, scope))}
                title={t(`hrMetric_${m.code}`)}
                data-testid={`analytics-hr-metric-${m.code}-hint`}
              />
            </span>
          ))}
        </p>
      )}
    </div>
  );
}

export default function AnalyticsPage() {
  // HRP-822: the section's level, not a role - `view` reads the charts,
  // the export is a POST and belongs to `manage`.
  const { canManageSection } = usePermissions();
  const t = useTranslations("analytics");
  const tRef = useTranslations("reference");
  const tSections = useTranslations("sections");
  const tc = useTranslations("common");
  const locale = useLocale();
  const [assessmentStats, setAssessmentStats] = useState<AssessmentStats | null>(null);
  const [pdpStats, setPdpStats] = useState<PDPStats | null>(null);
  const [divisionMatrix, setDivisionMatrix] = useState<DivisionMatrix | null>(null);
  const [benchmark, setBenchmark] = useState<CompensationBenchmark | null>(null);
  const [loading, setLoading] = useState(true);
  const [scope, setScope] = useState<HrScope>("workspace");

  useEffect(() => {
    Promise.all([
      api.get<AssessmentStats>("/analytics/assessments").catch(() => null),
      api.get<PDPStats>("/analytics/pdp").catch(() => null),
      api.get<DivisionMatrix>("/analytics/division-matrix").catch(() => null),
      api.get<CompensationBenchmark>("/analytics/compensation/benchmark").catch(() => null),
    ]).then(([a, p, m, b]) => {
      setAssessmentStats(a);
      setPdpStats(p);
      setDivisionMatrix(m);
      setBenchmark(b);
    }).finally(() => setLoading(false));
  }, []);

  async function exportAssessments() {
    // Through the api client, not raw fetch: an expired token gets refreshed
    // and a 402/403 raises instead of the button silently doing nothing.
    try {
      const blob = await api.postBlob("/analytics/export/assessments");
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "assessments.xlsx";
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      toast.error(t("exportFailed"));
    }
  }

  if (loading) return <div className="py-12 text-center text-muted-foreground">{tc("loading")}</div>;

  return (
    <div className="space-y-6">
      <div>
        <div className="flex items-center gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
          <Hint
            text={tSections(
              scope === "own"
                ? "analytics.hintOwn"
                : scope === "subtree"
                  ? "analytics.hintSubtree"
                  : "analytics.hint",
            )}
            data-testid="analytics-hint-title"
          />
        </div>
        <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
      </div>

      <HrMetrics scope={scope} onScope={setScope} />

      <h2 className="text-lg font-semibold">{t("hrMetricActionStats")}</h2>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("kpiTotalAssessments")}</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-3xl font-bold">{assessmentStats?.total ?? 0}</div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            {/* HRP-1121: the hint states the rule the average is taken by. */}
            <CardTitle className="flex items-center gap-1.5 text-sm font-medium text-muted-foreground">
              {t("kpiAvgAssessmentScore")}
              <Hint
                text={t("kpiAvgAssessmentScoreHint")}
                title={t("kpiAvgAssessmentScore")}
                data-testid="analytics-kpi-avg-score-hint"
              />
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-3xl font-bold">{assessmentStats?.avg_score ?? "—"}</div>
          </CardContent>
        </Card>

        {/* HRP-822: the plan figures come from the `development` section,
            not this one, so a role the tenant handed only `analytics` is
            refused them. A swallowed 403 would otherwise read as "no plans
            and no progress" - a confident wrong number rather than a card
            that is simply not there. */}
        {pdpStats && (
          <>
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm font-medium text-muted-foreground">{t("kpiTotalPdps")}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-3xl font-bold">{pdpStats.total}</div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="flex items-center gap-1.5 text-sm font-medium text-muted-foreground">
                  {t("kpiAvgPdpProgress")}
                  <Hint
                    text={t("kpiAvgPdpProgressHint")}
                    title={t("kpiAvgPdpProgress")}
                    data-testid="analytics-kpi-avg-pdp-progress-hint"
                  />
                </CardTitle>
              </CardHeader>
              <CardContent>
                <div className="text-3xl font-bold">{pdpStats.avg_progress}%</div>
              </CardContent>
            </Card>
          </>
        )}
      </div>

      {canManageSection("analytics") && (
        <div>
          <h2 className="text-lg font-semibold mb-3">{t("exports")}</h2>
          <div className="flex gap-3">
            <Button variant="outline" onClick={exportAssessments}>
              {t("exportAssessments")}
            </Button>
          </div>
        </div>
      )}

      {/* GF5: Compensation Benchmark */}
      {benchmark && (benchmark.by_grade.length > 0 || benchmark.by_specialization.length > 0) && (
        <div>
          <h2 className="text-lg font-semibold mb-3">{t("compensationBenchmark")}</h2>
          <div className="grid gap-4 md:grid-cols-2">
            {benchmark.by_grade.length > 0 && (
              <Card>
                <CardHeader className="pb-2">
                  <CardTitle className="text-sm font-medium text-muted-foreground">{t("byGrade")}</CardTitle>
                </CardHeader>
                <CardContent>
                  <div className="rounded-lg border">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>{t("columnGrade")}</TableHead>
                          <TableHead className="text-right">{t("columnAvgSalary")}</TableHead>
                          <TableHead className="text-right">{t("columnCount")}</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {benchmark.by_grade.map((row) => (
                          <TableRow key={row.grade_id}>
                            <TableCell className="font-medium">{gradeTitleLabel(tRef, row.grade_title)}</TableCell>
                            <TableCell className="text-right">
                              {formatMoney(row.avg_salary / 100, getBillingCurrency(), locale)}
                            </TableCell>
                            <TableCell className="text-right text-muted-foreground">{row.count}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                </CardContent>
              </Card>
            )}
            {benchmark.by_specialization.length > 0 && (
              <Card>
                <CardHeader className="pb-2">
                  <CardTitle className="text-sm font-medium text-muted-foreground">{t("bySpecialization")}</CardTitle>
                </CardHeader>
                <CardContent>
                  <div className="rounded-lg border">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>{t("columnSpecialization")}</TableHead>
                          <TableHead className="text-right">{t("columnAvgSalary")}</TableHead>
                          <TableHead className="text-right">{t("columnCount")}</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {benchmark.by_specialization.map((row) => (
                          <TableRow key={row.specialization_id}>
                            <TableCell className="font-medium">{row.specialization_title}</TableCell>
                            <TableCell className="text-right">
                              {formatMoney(row.avg_salary / 100, getBillingCurrency(), locale)}
                            </TableCell>
                            <TableCell className="text-right text-muted-foreground">{row.count}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                </CardContent>
              </Card>
            )}
          </div>
        </div>
      )}

      {/* GF7: Division-Specialization Matrix */}
      {divisionMatrix && divisionMatrix.divisions.length > 0 && divisionMatrix.specializations.length > 0 && (
        <div>
          <h2 className="text-lg font-semibold mb-3">{t("divisionSpecializationMatrix")}</h2>
          <Card>
            <CardContent className="pt-6">
              <div className="overflow-x-auto rounded-lg border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="sticky left-0 bg-background">{t("columnDivision")}</TableHead>
                      {divisionMatrix.specializations.map((spec) => (
                        <TableHead key={spec.id} className="text-center whitespace-nowrap">
                          {spec.title}
                        </TableHead>
                      ))}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {divisionMatrix.divisions.map((div) => (
                      <TableRow key={div.id}>
                        <TableCell className="sticky left-0 bg-background font-medium whitespace-nowrap">
                          {div.name}
                        </TableCell>
                        {divisionMatrix.specializations.map((spec) => {
                          const cell = divisionMatrix.cells.find(
                            (c) => c.division_id === div.id && c.specialization_id === spec.id
                          );
                          return (
                            <TableCell key={spec.id} className="text-center">
                              {cell ? (
                                <span className={cell.active ? "font-medium" : "text-muted-foreground"}>
                                  {cell.headcount}
                                </span>
                              ) : (
                                <span className="text-muted-foreground">—</span>
                              )}
                            </TableCell>
                          );
                        })}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
