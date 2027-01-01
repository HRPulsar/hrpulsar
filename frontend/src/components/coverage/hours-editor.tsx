"use client";

// HRP-868: the hours editor of a process - hours, runs, the checker's share
// and the step's own rate, per step. Opened from the hours card or from a
// step's panel (HRP-1280), then with that one step only.

import { useMemo, useState } from "react";
import Link from "next/link";
import { useLocale } from "next-intl";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  HoursFields,
  type HoursDraft,
  NumberField,
  STEP_RATE_MAX,
  STEP_RATE_MIN,
  draftOf,
  hoursOutOfRange,
  parseHours,
  parseRate,
  parseShare,
  rateOutOfRange,
  shareOutOfRange,
} from "@/components/coverage/hours-fields";
import { useSaveSteps } from "@/components/coverage/process-context";
import { RATE_SETTINGS_HREF } from "@/components/coverage/process-hours";
import { usePermissions } from "@/hooks/use-permissions";
import { useUnsavedChangesGuard } from "@/hooks/use-unsaved-changes-guard";
import {
  type Coverage,
  type StepPatch,
  type WorkStep,
  HOURS_PER_RUN_MAX,
  HOURS_PER_RUN_MIN,
  RUNS_PER_YEAR_MAX,
} from "@/lib/api/work";

type Translate = (key: string, values?: Record<string, string | number>) => string;

export function HoursEditor({
  steps,
  coverage,
  t,
  onClose,
}: {
  steps: WorkStep[];
  /** HRP-861: which steps sit in the review bucket, and the share each one
   * effectively has - the step's own or the backend's default. */
  coverage: Coverage;
  t: Translate;
  onClose: () => void;
}) {
  // HRP-622: only the admin role edits the company rate (see ProcessHours).
  const { canAdminister } = usePermissions();
  const [values, setValues] = useState<Record<string, HoursDraft>>(() =>
    Object.fromEntries(steps.map((s) => [s.id, draftOf(s)])),
  );
  const [saving, setSaving] = useState(false);
  // A step that comes into scope while the dialog is open has no draft yet:
  // fall back to its own estimate, never to an empty one, or saving would
  // PATCH null over it.
  const valueOf = (step: WorkStep) => values[step.id] ?? draftOf(step);

  // HRP-861: null for a step outside the review bucket - no share input.
  const effectiveShare = useMemo(
    () => new Map(coverage.steps.map((r) => [r.step_id, r.review_human_share])),
    [coverage],
  );
  const [shares, setShares] = useState<Record<string, string>>({});
  const shareOf = (step: WorkStep) =>
    shares[step.id] ?? String(effectiveShare.get(step.id) ?? "");
  const reviewed = steps.filter((s) => effectiveShare.get(s.id) != null);

  // HRP-868: a step's own hourly rate, in the company's currency; empty
  // falls back to the company rate. HRP-859 REDO: the field is prefilled with
  // the rate the step is actually priced at, like the review share above, and
  // open without a company rate too - the money shows once the company names
  // its currency, and the summary card says so meanwhile.
  const locale = useLocale();
  const [rates, setRates] = useState<Record<string, string>>({});
  const companyRate = coverage.hourly_rate;
  const rateOf = (step: WorkStep) => {
    const effective = step.hourly_rate ?? companyRate;
    // A company rate of 0 is below a step's minimum: prefilled, it would
    // block Save, so the field stays empty and the step follows the company.
    return rates[step.id] ?? (effective ? String(effective) : "");
  };

  function patchOf(step: WorkStep): StepPatch {
    const patch: StepPatch = {};
    const next = parseHours(valueOf(step));
    if (next.hours_per_run !== step.hours_per_run) patch.hours_per_run = next.hours_per_run;
    if (next.runs_per_year !== step.runs_per_year) patch.runs_per_year = next.runs_per_year;
    const effective = effectiveShare.get(step.id);
    if (effective != null) {
      const share = parseShare(shareOf(step));
      // The prefilled default left as it was is not a choice: the step
      // keeps following the default instead of pinning today's number.
      if (share !== effective && share !== step.review_human_share) {
        patch.review_human_share = share;
      }
    }
    const rate = parseRate(rateOf(step));
    // The prefilled company rate left as it was keeps following the company.
    if (rate !== step.hourly_rate && !(step.hourly_rate === null && rate === companyRate)) {
      patch.hourly_rate = rate;
    }
    return patch;
  }
  const edits = steps
    .map((step) => ({ stepId: step.id, patch: patchOf(step) }))
    .filter(({ patch }) => Object.keys(patch).length > 0);
  useUnsavedChangesGuard(edits.length > 0);
  const saveSteps = useSaveSteps();

  async function save() {
    // Out of range is answered by the backend with a 422 per row: say it
    // once here instead, and send nothing.
    if (steps.some((s) => hoursOutOfRange(valueOf(s)))) {
      toast.error(
        t("hoursRangeError", {
          minHours: HOURS_PER_RUN_MIN,
          maxHours: HOURS_PER_RUN_MAX,
          maxRuns: RUNS_PER_YEAR_MAX,
        }),
      );
      return;
    }
    if (reviewed.some((s) => shareOutOfRange(shareOf(s)))) {
      toast.error(t("reviewShareRangeError"));
      return;
    }
    if (steps.some((s) => rateOutOfRange(rateOf(s)))) {
      toast.error(
        t("stepRateRangeError", {
          min: STEP_RATE_MIN.toLocaleString(locale),
          max: STEP_RATE_MAX.toLocaleString(locale),
        }),
      );
      return;
    }
    setSaving(true);
    const { error } = await saveSteps(edits);
    if (!error) return onClose();
    // What did save is in `steps` now: a retry does not patch (and pay for) it
    // again. The dialog stays open - the rows that did not are still typed in.
    toast.error(error.message);
    setSaving(false);
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !saving && onClose()}>
      <DialogContent className="sm:max-w-2xl" data-testid="coverage-weights-wizard">
        <DialogHeader>
          <DialogTitle>{t("hoursEditorTitle")}</DialogTitle>
          <DialogDescription>{t("weightsIntro")}</DialogDescription>
          {reviewed.length > 0 && (
            <p className="text-sm text-muted-foreground" data-testid="coverage-weights-review-share-hint">
              {t("reviewShareNote", { share: coverage.review_human_share_default })}
            </p>
          )}
          {/* Which rate an untouched step is priced at, and where it is set:
              "set one" or "change", like the summary card (HRP-859 REDO). */}
          <p
            className="text-sm text-muted-foreground"
            data-testid={companyRate === null ? "coverage-weights-rate-unset" : "coverage-weights-rate-hint"}
          >
            {companyRate === null
              ? t("weightsRateUnset")
              : t("weightsRateNote", {
                  rate: companyRate.toLocaleString(locale, {
                    minimumFractionDigits: 2,
                    maximumFractionDigits: 2,
                  }),
                  currency: coverage.hourly_rate_currency ?? "",
                })}
            {canAdminister && (
              <>
                {" "}
                <Link href={RATE_SETTINGS_HREF} className="text-primary underline-offset-4 hover:underline">
                  {companyRate === null ? t("roiRateSet") : t("roiRateEdit")}
                </Link>
              </>
            )}
          </p>
        </DialogHeader>
        <ol className="max-h-[60vh] space-y-3 overflow-auto">
          {steps.map((step) => (
            <li
              key={step.id}
              className="space-y-2 rounded-md border p-2"
              data-testid={`coverage-weights-step-${step.id}`}
            >
              <span className="block truncate text-sm" title={`${step.position}. ${step.title}`}>
                {step.position}. {step.title}
              </span>
              <div className="flex flex-wrap gap-2">
                <HoursFields
                  value={valueOf(step)}
                  disabled={saving}
                  testId={`coverage-weights-step-${step.id}`}
                  labels={{ hours: t("attrHoursPerRun"), runs: t("attrRunsPerYear") }}
                  onChange={(next) => setValues((prev) => ({ ...prev, [step.id]: next }))}
                />
                {effectiveShare.get(step.id) != null && (
                  <NumberField
                    label={t("attrReviewShare")}
                    value={shareOf(step)}
                    min={0}
                    max={100}
                    step={1}
                    disabled={saving}
                    placeholder={String(coverage.review_human_share_default)}
                    testId={`coverage-weights-step-${step.id}-input-review-share`}
                    onChange={(raw) => setShares((prev) => ({ ...prev, [step.id]: raw }))}
                  />
                )}
                <NumberField
                  label={t("attrStepRate", { currency: coverage.hourly_rate_currency ?? "none" })}
                  value={rateOf(step)}
                  min={STEP_RATE_MIN}
                  max={STEP_RATE_MAX}
                  step="any"
                  disabled={saving}
                  placeholder={companyRate === null ? undefined : String(companyRate)}
                  testId={`coverage-weights-step-${step.id}-input-rate`}
                  onChange={(raw) => setRates((prev) => ({ ...prev, [step.id]: raw }))}
                />
              </div>
            </li>
          ))}
        </ol>
        <DialogFooter>
          <Button variant="outline" disabled={saving} onClick={onClose}>
            {t("cancel")}
          </Button>
          <Button disabled={saving} onClick={save} data-testid="coverage-btn-weights-save">
            {t("save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
