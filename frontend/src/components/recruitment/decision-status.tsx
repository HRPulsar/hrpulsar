"use client";

import { useTranslations } from "next-intl";
import { Badge } from "@/components/ui/badge";
import { BADGE_OUTLINE } from "@/lib/badge-tones";
import { cn } from "@/lib/utils";
import type {
  CandidateVacancyEnrichedRow,
  DecisionStatus,
} from "@/lib/recruitment-types";

// HRP-1322: the status itself is the backend's; this file only names and
// colours it. Keys are static so the i18n guards see every one of them.
const STATUS_KEYS: Record<DecisionStatus, string> = {
  needs_evidence: "decisionStatusNeedsEvidence",
  needs_decision: "decisionStatusNeedsDecision",
  scores_diverge: "decisionStatusScoresDiverge",
  aligned: "decisionStatusAligned",
  hired_score_missing: "decisionStatusHiredScoreMissing",
  hired: "decisionStatusHired",
  rejected: "decisionStatusRejected",
  closed: "decisionStatusClosed",
};

// Amber is "something is missing or disputed" (the Divergence chip's own
// colour); hired and rejected keep the colours of their stages, and a
// neutral ending - the candidate withdrew - stays neutral.
const STATUS_TONE: Record<DecisionStatus, string> = {
  needs_evidence: BADGE_OUTLINE.neutral,
  needs_decision: BADGE_OUTLINE.blue,
  scores_diverge: BADGE_OUTLINE.amber,
  aligned: BADGE_OUTLINE.teal,
  hired_score_missing: BADGE_OUTLINE.amber,
  hired: BADGE_OUTLINE.emerald,
  rejected: BADGE_OUTLINE.rose,
  closed: BADGE_OUTLINE.neutral,
};

// What a "needs evidence" row is waiting for, in two words for a row.
const MISSING_KEYS: Record<string, string> = {
  resume: "decisionMissingResume",
  ai_analysis: "decisionMissingAnalysis",
};

/** The queue the decisions view counts by: who waits for a decision, who
 * waits for evidence, whose candidacy is closed. */
export type DecisionBucket = "decide" | "waiting" | "closed";

export function decisionBucket(status: DecisionStatus): DecisionBucket {
  if (status === "hired" || status === "rejected" || status === "closed") {
    return "closed";
  }
  if (status === "needs_evidence") return "waiting";
  return "decide";
}

const FINAL_STATUSES: ReadonlySet<string> = new Set<DecisionStatus>([
  "hired",
  "hired_score_missing",
  "rejected",
  "closed",
]);

/** HRP-1331: the candidacy has an outcome. Either signal is enough: a final
 * decision status, or a terminal stage - by its type, never its name, as the
 * backend reads it (a status this build does not know still ends there). */
export function candidacyEnded(
  row: Pick<CandidateVacancyEnrichedRow, "decision_status" | "stage">,
): boolean {
  const stageType = row.stage?.stage_type;
  return (
    FINAL_STATUSES.has(row.decision_status) ||
    (!!stageType && stageType !== "active")
  );
}

export function DecisionStatusBadge({
  status,
  testId,
}: {
  status: DecisionStatus;
  testId?: string;
}) {
  const t = useTranslations("recruitment");
  // A status this build does not know - a newer backend - is still a
  // status: a neutral chip, not a crash of the whole list.
  const known = Object.hasOwn(STATUS_KEYS, status);
  return (
    <Badge
      variant="outline"
      // The base badge is one fixed-height line; a long status (de:
      // "Eingestellt, Bewertung fehlt") has to wrap, not push the name out.
      className={cn(
        "h-auto shrink border text-left whitespace-normal",
        known ? STATUS_TONE[status] : BADGE_OUTLINE.neutral,
      )}
      data-testid={testId}
      data-status={status}
    >
      {known ? t(STATUS_KEYS[status]) : t("decisionStatusUnknown")}
    </Badge>
  );
}

/** "No resume" / "No AI analysis" next to a "needs evidence" status - the
 * backend says which; nothing for any other row. */
export function DecisionMissingNote({
  row,
  testId,
}: {
  row: Pick<CandidateVacancyEnrichedRow, "evidence_missing">;
  testId?: string;
}) {
  const t = useTranslations("recruitment");
  const key = row.evidence_missing ? MISSING_KEYS[row.evidence_missing] : null;
  if (!key) return null;
  return (
    <p
      className="mt-0.5 text-[11px] text-muted-foreground"
      data-testid={testId}
      data-missing={row.evidence_missing}
    >
      {t(key)}
    </p>
  );
}
