"use client";

// HRP-1280: the answer at the top of a process - people's time on it today
// and once AI takes its part, in one line and two bars. The numbers are the
// backend's (`coverage.hours`, `coverage.money`); this only lays them out.
// The agent's own cost stays absent on purpose: the bot runs in the
// company's services and the platform never sees its usage.

import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { Scale } from "lucide-react";

import { Button } from "@/components/ui/button";
import { LANE_LOOK } from "@/components/coverage/lane-look";
import { botNames, hoursSummary } from "@/components/coverage/process-lanes";
import { usePermissions } from "@/hooks/use-permissions";
import type { Coverage } from "@/lib/api/work";

/** Where an admin sets the rate: the tenant settings it lives on. */
export const RATE_SETTINGS_HREF = "/company/profile";

export function ProcessHours({
  coverage,
  onEditHours,
}: {
  coverage: Coverage;
  /** Opens the hours editor; absent for a reader. */
  onEditHours?: () => void;
}) {
  const t = useTranslations("coverage");
  const locale = useLocale();
  const { canAdminister } = usePermissions();
  const h = hoursSummary(coverage.hours);
  const round = (value: number) => Math.round(value).toLocaleString(locale);
  const bots = botNames(coverage.steps);
  const money = coverage.hourly_rate_currency === null ? null : coverage.money;
  const width = (value: number) => `${h.before > 0 ? (value * 100) / h.before : 0}%`;
  const editButton = onEditHours && (
    <Button variant="outline" size="sm" onClick={onEditHours} data-testid="coverage-btn-weights">
      <Scale className="size-4" />
      {t("setWeights")}
    </Button>
  );
  // HRP-1295: the plan against what the bots reported - once one AI step did.
  // The first reports free tenths of an hour: shown so, never rounded to 0.
  const fact = coverage.hours.fact_30d;
  const factHours = (value: number) =>
    value > 0 && value < 0.05
      ? `< ${(0.1).toLocaleString(locale)}`
      : value < 10
        ? value.toLocaleString(locale, { maximumFractionDigits: 1 })
        : round(value);
  const factLine = fact && (
    <p
      className="font-medium"
      data-testid="coverage-hours-fact"
      data-freed={Math.round(fact.freed)}
      data-plan={Math.round(fact.plan_freed)}
    >
      {t("hoursFact", {
        freed: factHours(fact.freed),
        plan: factHours(fact.plan_freed),
        reporting: fact.steps_reporting,
        steps: fact.ai_steps,
      })}
    </p>
  );

  if (h.before === 0) {
    return (
      <section className="rounded-xl border bg-card p-5" data-testid="coverage-hours" data-before={0}>
        <p className="text-sm font-medium text-muted-foreground">{t("hoursTitle")}</p>
        <p className="mt-1 text-2xl font-semibold">{t("hoursNone")}</p>
        <p className="mt-1 text-sm text-muted-foreground">{t("hoursNoneText")}</p>
        {factLine && <div className="mt-3 text-sm">{factLine}</div>}
        {editButton && <div className="mt-3">{editButton}</div>}
      </section>
    );
  }

  return (
    <section
      className="rounded-xl border bg-card p-5"
      data-testid="coverage-hours"
      data-before={Math.round(h.before)}
      data-after={Math.round(h.after)}
    >
      <p className="text-sm font-medium text-muted-foreground">{t("hoursTitle")}</p>
      <div className="mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <p className="text-3xl font-bold tracking-tight tabular-nums" data-testid="coverage-hours-headline">
          {t("hoursBeforeAfter", { before: round(h.before), after: round(h.after) })}{" "}
          <span className="text-base font-medium text-muted-foreground">{t("aYear")}</span>
        </p>
        {h.freedPercent !== null && h.freedPercent > 0 && (
          <span
            className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-sm font-medium text-indigo-800 dark:bg-indigo-950 dark:text-indigo-200"
            data-testid="coverage-hours-freed"
            data-percent={h.freedPercent}
          >
            {t("freedPercent", { percent: h.freedPercent })}
          </span>
        )}
      </div>

      {/* The legend under the bars says the same in words. */}
      <div
        className="mt-4 grid grid-cols-[4.5rem_1fr_auto] items-center gap-x-3 gap-y-2 text-xs text-muted-foreground"
        aria-hidden="true"
      >
        <span>{t("hoursToday")}</span>
        <div className={`h-3 rounded-full ${LANE_LOOK.people.bar}`} />
        <span className="text-right font-semibold text-foreground tabular-nums">{t("hoursValue", { hours: round(h.before) })}</span>
        <span>{t("hoursWithAi")}</span>
        <div className="flex h-3 gap-0.5">
          {h.checking > 0 && <div className={`rounded-l-full ${LANE_LOOK.review.bar} ${h.peopleOnly > 0 ? "" : "rounded-r-full"}`} style={{ width: width(h.checking) }} />}
          {h.peopleOnly > 0 && <div className={`rounded-r-full ${LANE_LOOK.people.bar} ${h.checking > 0 ? "" : "rounded-l-full"}`} style={{ width: width(h.peopleOnly) }} />}
        </div>
        <span className="text-right font-semibold text-foreground tabular-nums">{t("hoursValue", { hours: round(h.after) })}</span>
      </div>
      <p className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1.5" data-testid="coverage-hours-checking">
          <span className={`size-2.5 rounded-sm ${LANE_LOOK.review.bar}`} />
          {t("hoursChecking", { hours: round(h.checking) })}
        </span>
        <span className="inline-flex items-center gap-1.5" data-testid="coverage-hours-people">
          <span className={`size-2.5 rounded-sm ${LANE_LOOK.people.bar}`} />
          {t("hoursPeopleOnly", { hours: round(h.peopleOnly) })}
        </span>
      </p>

      <div className="mt-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t pt-3 text-sm">
        <div className="min-w-0 space-y-1">
          {factLine}
          {coverage.hours.automated > 0 && (
            <p data-testid="coverage-hours-automated" data-hours={Math.round(coverage.hours.automated)}>
              {/* HRP-1324: code with no name works there too - no empty list. */}
              {bots.length
                ? t.rich("hoursBotsWork", {
                    hours: round(coverage.hours.automated),
                    bots: bots.join(", "),
                    strong: (chunks) => <strong>{chunks}</strong>,
                  })
                : t.rich("hoursAutomatedWork", {
                    hours: round(coverage.hours.automated),
                    strong: (chunks) => <strong>{chunks}</strong>,
                  })}
            </p>
          )}
          {money && (
            <p className="text-muted-foreground" data-testid="coverage-hours-money">
              {t("hoursMoney", {
                before: round(money.total),
                after: round(money.to_review_after + money.stays),
                currency: coverage.hourly_rate_currency ?? "",
              })}
            </p>
          )}
          {money && money.unpriced > 0 && (
            <p className="text-xs text-muted-foreground" data-testid="coverage-roi-unpriced">
              {t("hoursUnpriced", { count: money.unpriced })}
            </p>
          )}
          {coverage.hours.unestimated > 0 && (
            <p className="text-xs text-muted-foreground" data-testid="coverage-roi-unestimated">
              {t("hoursUnestimated", { count: coverage.hours.unestimated })}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {coverage.hourly_rate === null && canAdminister && (
            <Link href={RATE_SETTINGS_HREF} className="text-indigo-700 dark:text-indigo-300 underline-offset-4 hover:underline" data-testid="coverage-roi-rate">
              {t("hoursSetRate")}
            </Link>
          )}
          {editButton}
        </div>
      </div>
    </section>
  );
}
