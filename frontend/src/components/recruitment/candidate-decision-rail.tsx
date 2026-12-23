"use client";

// HRP-1322: the right-hand rail of the candidate page - where this
// candidacy stands and the short actions on it. It reads the very row the
// vacancy's Decisions and Pipeline views show (same endpoint, one person),
// so the status here is the queue's, and acts through the same PATCH.

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { AlertTriangle, Loader2, Scale } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { usePermissions } from "@/hooks/use-permissions";
import { vacancyLocks } from "@/lib/vacancy-status";
import { aiVerdictCellState } from "@/lib/recruitment-types";
import type {
  CandidateVacancyApplication,
  CandidateVacancyEnrichedRow,
  VacancyStage,
} from "@/lib/recruitment-types";
import { AiVerdictBadge } from "./ai-verdict-badge";
import {
  ScoreAction,
  StageSelect,
  formatOnScale,
  useCandidacyActions,
} from "./candidacy-actions";
import { DecisionStatusBadge, candidacyEnded } from "./decision-status";

interface CandidateDecisionRailProps {
  candidateId: string;
  /** The application the rail is about: the vacancy the page was opened
   * from, else the candidate's latest one; null when there is none. */
  application: CandidateVacancyApplication | null;
  /** Bumped by the page when a block below changed a score. */
  reloadToken: number;
  /** A short action landed: the page re-reads the card. */
  onChanged: () => void;
}

export function CandidateDecisionRail({
  candidateId,
  application,
  reloadToken,
  onChanged,
}: CandidateDecisionRailProps) {
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  const locale = useLocale();
  const { canEvaluateCandidates } = usePermissions();
  const vacancyId = application?.vacancy_id ?? null;
  // What the rail shows remembers the application it was read for, so a
  // row of the previous vacancy is never drawn under the next one's title.
  const [loaded, setLoaded] = useState<{
    cvId: string;
    row: CandidateVacancyEnrichedRow | null;
    stages: VacancyStage[];
  } | null>(null);
  const cvId = application?.cv_id ?? null;
  // The application whose latest read failed. What was read before stays
  // on screen: a failed background re-read must not wipe good data.
  const [failedFor, setFailedFor] = useState<string | null>(null);

  // Bumped when a save answered 412 (someone else changed the row first)
  // and by "Try again".
  const [staleCount, setStaleCount] = useState(0);
  const reload = useCallback(() => setStaleCount((n) => n + 1), []);
  // "Try again" stays pressed until its read answers.
  const [retrying, setRetrying] = useState(false);
  const retryRead = useCallback(() => {
    setRetrying(true);
    reload();
  }, [reload]);

  useEffect(() => {
    if (!vacancyId || !cvId) return;
    let cancelled = false;
    Promise.all([
      api.get<CandidateVacancyEnrichedRow[]>(
        `/recruitment/vacancies/${vacancyId}/candidates/enriched?candidate_id=${candidateId}`,
      ),
      api.get<VacancyStage[]>(
        `/recruitment/vacancies/${vacancyId}/funnel-stages`,
      ),
    ])
      .then(([rows, stages]) => {
        if (cancelled) return;
        setLoaded({ cvId, row: rows[0] ?? null, stages });
        setFailedFor(null);
        setRetrying(false);
      })
      .catch(() => {
        if (cancelled) return;
        setFailedFor(cvId);
        setRetrying(false);
      });
    return () => {
      cancelled = true;
    };
  }, [candidateId, cvId, vacancyId, reloadToken, staleCount]);

  const current = loaded && loaded.cvId === cvId ? loaded : null;
  const row = current?.row ?? null;
  const stages = current?.stages ?? [];
  const failed = failedFor !== null && failedFor === cvId;
  const rows = useMemo(() => (row ? [row] : []), [row]);

  const replaceRow = useCallback(
    (updated: CandidateVacancyEnrichedRow) => {
      setLoaded((prev) => (prev ? { ...prev, row: updated } : prev));
      onChanged();
    },
    [onChanged],
  );
  const actions = useCandidacyActions({
    rows,
    stages,
    onUpdated: replaceRow,
    onStale: reload,
  });
  const busy = row ? actions.isBusy(row.id) : false;

  // HRP-836: a closed or cancelled vacancy's funnel is read-only; HRP-830:
  // moving a candidate and scoring them is evaluation.
  const readOnly = vacancyLocks(application?.vacancy_status, "vacancy");
  const canAct = canEvaluateCandidates && !readOnly;
  const lockedReason = canAct
    ? null
    : readOnly
      ? t("decisionLockedVacancyClosed")
      : t("decisionLockedNoAccess");
  // Hire / Reject are for an open candidacy; a neutral ending (withdrew)
  // is closed too. HRP-1331: by the shared rule - a final decision status or
  // a terminal stage, whichever says so.
  const closed = !!row && candidacyEnded(row);
  const retry = (
    <Button
      size="sm"
      variant="outline"
      onClick={retryRead}
      disabled={retrying}
      aria-busy={retrying}
      data-testid="candidate-decision-rail-retry"
    >
      {retrying && <Loader2 className="size-4 animate-spin" aria-hidden />}
      {tc("tryAgain")}
    </Button>
  );
  const canHire = stages.some((s) => s.stage_type === "terminal_positive");
  const canReject = stages.some((s) => s.stage_type === "terminal_negative");

  return (
    <Card data-testid="candidate-decision-rail">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <Scale className="size-4 text-muted-foreground" />{" "}
          {t("decisionRailTitle")}
        </CardTitle>
        {application && (
          <Link
            href={`/recruitment/requisitions/${application.vacancy_id}`}
            className="text-xs text-muted-foreground hover:underline"
            data-testid="candidate-decision-rail-vacancy"
          >
            {application.vacancy_title ??
              t("candidateVacancyFallback", {
                id: application.vacancy_id.slice(0, 8),
              })}
          </Link>
        )}
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        {!application ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid="candidate-decision-rail-empty"
          >
            {t("decisionRailNoApplication")}
          </p>
        ) : !current && failed ? (
          <div
            className="space-y-2"
            data-testid="candidate-decision-rail-failed"
          >
            <p className="text-xs text-muted-foreground">
              {t("decisionRailUnavailable")}
            </p>
            {retry}
          </div>
        ) : !current ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid="candidate-decision-rail-loading"
          >
            {tc("loading")}
          </p>
        ) : !row ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid="candidate-decision-rail-empty"
          >
            {t("decisionRailNoRow")}
          </p>
        ) : (
          <>
            {failed && (
              <div
                className="flex flex-wrap items-center gap-2"
                data-testid="candidate-decision-rail-refresh-failed"
              >
                <p className="text-xs text-muted-foreground">
                  {t("decisionRailRefreshFailed")}
                </p>
                {retry}
              </div>
            )}
            <dl className="space-y-3">
              <div className="space-y-1">
                <dt className="text-xs text-muted-foreground">
                  {t("columnStatus")}
                </dt>
                <dd>
                  <DecisionStatusBadge
                    status={row.decision_status}
                    testId="candidate-decision-rail-status"
                  />
                  {row.decision_status === "needs_evidence" && (
                    <p
                      className="mt-1 text-xs text-muted-foreground"
                      data-testid="candidate-decision-rail-missing"
                      data-missing={row.evidence_missing ?? "resume"}
                    >
                      {row.evidence_missing === "ai_analysis"
                        ? t("decisionNeedsAnalysisHint")
                        : t("decisionNeedsEvidenceHint")}
                    </p>
                  )}
                  {row.decision_status === "scores_diverge" && (
                    <DivergenceDetail row={row} />
                  )}
                </dd>
              </div>
              <div className="space-y-1">
                <dt className="text-xs text-muted-foreground">
                  {t("candidatesTableColStage")}
                </dt>
                <dd>
                  <StageSelect
                    row={row}
                    stages={stages}
                    disabled={!canAct || busy}
                    disabledReason={lockedReason}
                    onSelect={actions.selectStage}
                    testId="candidate-decision-rail-stage-select"
                    className="w-full"
                  />
                </dd>
              </div>
              <div className="space-y-1">
                <dt className="text-xs text-muted-foreground">
                  {t("candidatesTableColAi")}
                </dt>
                <dd className="flex flex-wrap items-center gap-2">
                  {aiVerdictCellState({
                    verdict: row.ai_verdict,
                    readiness: row.ai_readiness,
                    inProgress: row.ai_analysis_in_progress ?? false,
                  }) === "no-analysis" ? (
                    // The table's bare icon has a column header above it;
                    // here the words have to be on the page.
                    <span className="text-muted-foreground">
                      {t("candidatesTableAiNotAnalyzed")}
                    </span>
                  ) : (
                    <AiVerdictBadge
                      verdict={row.ai_verdict}
                      aiReadiness={row.ai_readiness}
                      analysisMode={row.ai_analysis_mode ?? null}
                      inProgress={row.ai_analysis_in_progress ?? false}
                      summary={row.ai_verdict_summary}
                      keyStrength={row.ai_key_strength}
                      keyRisk={row.ai_key_risk}
                      riskMitigation={row.ai_risk_mitigation}
                      testIdPrefix="candidate-decision-rail"
                    />
                  )}
                  {row.ai_score_on_scale != null && (
                    <span
                      className="tabular-nums"
                      data-testid="candidate-decision-rail-ai-score"
                    >
                      {formatOnScale(row.ai_score_on_scale, row.scale_max, locale)}
                    </span>
                  )}
                </dd>
              </div>
              <div className="space-y-1">
                <dt className="text-xs text-muted-foreground">
                  {t("decisionRailManagerScore")}
                </dt>
                <dd
                  className="tabular-nums"
                  data-testid="candidate-decision-rail-manager-score"
                >
                  {row.manager_score === null
                    ? t("candidatesTableManagerNotAssessed")
                    : formatOnScale(row.manager_score, row.scale_max, locale)}
                </dd>
              </div>
            </dl>
            <div className="flex flex-wrap gap-2">
              <ScoreAction
                row={row}
                canScore={canAct}
                lockedReason={lockedReason}
                onScore={actions.openScore}
                testId="candidate-decision-rail-score-btn"
                button
              />
              {!closed && canHire && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => actions.decide(row, "terminal_positive")}
                  disabled={!canAct || busy}
                  title={lockedReason ?? undefined}
                  data-testid="candidate-decision-rail-hire-btn"
                >
                  {t("decisionHire")}
                </Button>
              )}
              {!closed && canReject && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => actions.decide(row, "terminal_negative")}
                  disabled={!canAct || busy}
                  title={lockedReason ?? undefined}
                  data-testid="candidate-decision-rail-reject-btn"
                >
                  {t("decisionReject")}
                </Button>
              )}
            </div>
            {lockedReason && (
              <p
                className="text-xs text-muted-foreground"
                data-testid="candidate-decision-rail-locked"
              >
                {lockedReason}
              </p>
            )}
          </>
        )}
      </CardContent>
      {actions.dialogs}
    </Card>
  );
}

/** What the manager and the AI disagree on, as it is: the two overall
 * scores only when they are the ones apart, the competences only when one
 * of them is - with the way to the canvas that shows those cells. */
function DivergenceDetail({ row }: { row: CandidateVacancyEnrichedRow }) {
  const t = useTranslations("recruitment");
  const locale = useLocale();
  const count = row.divergence_count ?? 0;
  const total = row.profile_competence_count ?? 0;
  return (
    <div className="mt-1 space-y-1 text-xs text-muted-foreground">
      {row.overall_divergence && (
        <p data-testid="candidate-decision-rail-divergence-overall">
          {t("candidatesTableDivergenceOverallHint", {
            manager: formatOnScale(row.manager_score, row.scale_max, locale),
            ai: formatOnScale(row.ai_score_on_scale, row.scale_max, locale),
          })}
        </p>
      )}
      {count > 0 && (
        <p
          className="flex flex-wrap items-center gap-2"
          data-testid="candidate-decision-rail-divergence-competences"
        >
          <Badge
            className="border-amber-400 bg-amber-50 text-amber-900 dark:bg-amber-950/30 dark:text-amber-200"
            aria-label={t("candidatesTableDivergenceAria", { count, total })}
          >
            <AlertTriangle className="mr-1 size-3" />
            {total > 0 ? `${count}/${total}` : count}
          </Badge>
          <Link
            href={`/recruitment/requisitions/${row.vacancy_id}/assessments/canvas?filter=divergences&candidates=${row.id}&back=candidate`}
            className="underline underline-offset-2 hover:text-foreground"
            data-testid="candidate-decision-rail-divergence-canvas"
          >
            {t("candidatesTableDivergenceOpenCanvas")}
          </Link>
        </p>
      )}
    </div>
  );
}
