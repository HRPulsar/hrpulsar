"use client";

// HRP-1322: "what the candidate's materials show against the role" - each
// competence of the vacancy profile with whether the AI analysis found it.
// Read off the assessment matrix the Assessments tab already uses: no new
// model call and nothing billed, just the existing analysis laid out by
// competence. Without an analysis the card says so, and where to run one
// to whoever may run it.

import { useEffect, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { ListChecks } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { api } from "@/lib/api";
import { BADGE_OUTLINE } from "@/lib/badge-tones";
import { cn } from "@/lib/utils";
import type { AssessmentMatrixCell, AssessmentMatrixData } from "@/lib/types";

// What the analysis says of one competence of the profile. "found" is
// evidence: a score above the lowest level of the scale. A score at the
// bottom is the analysis looking and not finding it; a competence the run
// never looked at (the profile changed since) is "not_checked".
type Coverage = "found" | "not_found" | "not_checked";

// Static keys, so the i18n guards see each of them.
const STATUS_KEYS: Record<Coverage, string> = {
  found: "roleCoverageFound",
  not_found: "roleCoverageNotFound",
  not_checked: "roleCoverageNotChecked",
};

function coverageOf(
  cell: AssessmentMatrixCell | undefined,
  minScore: number,
): Coverage {
  if (!cell || cell.ai_status === "missing") return "not_checked";
  return cell.ai_status === "ready" &&
    cell.ai_score !== null &&
    cell.ai_score > minScore + 1e-9
    ? "found"
    : "not_found";
}

interface RoleCoverageCardProps {
  vacancyId: string;
  cvId: string;
  /** Bumped by the page when an analysis or a score landed. */
  reloadToken: number;
  /** Whether the reader has the AI Insights block to run an analysis in. */
  canRunAnalysis: boolean;
}

export function RoleCoverageCard({
  vacancyId,
  cvId,
  reloadToken,
  canRunAnalysis,
}: RoleCoverageCardProps) {
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  const [loaded, setLoaded] = useState<{
    key: string;
    matrix: AssessmentMatrixData | null;
  } | null>(null);
  const key = `${vacancyId}:${cvId}`;

  useEffect(() => {
    let cancelled = false;
    // ponytail: the whole vacancy's matrix for one person's cells, as the
    // divergence summary in AI Insights reads it. Fine for a vacancy of
    // dozens of candidates; past a few hundred, a per-candidate matrix read.
    api
      .get<AssessmentMatrixData>(
        `/recruitment/vacancies/${vacancyId}/assessment-matrix`,
      )
      .then((matrix) => {
        if (!cancelled) setLoaded({ key, matrix });
      })
      .catch(() => {
        if (!cancelled) setLoaded({ key, matrix: null });
      });
    return () => {
      cancelled = true;
    };
  }, [key, vacancyId, reloadToken]);

  const current = loaded?.key === key ? loaded : null;
  // A matrix nobody could read is not worth a card of its own.
  if (current && !current.matrix) return null;
  const matrix = current?.matrix ?? null;

  const cells = new Map(
    (
      matrix?.candidates.find((c) => c.candidate_vacancy_id === cvId)?.cells ??
      []
    ).map((cell) => [cell.competence_id, cell]),
  );
  const minScore = matrix?.min_score ?? 0;
  const rows = (matrix?.competences ?? []).map((competence) => ({
    competence,
    status: coverageOf(cells.get(competence.id), minScore),
  }));
  const found = rows.filter((r) => r.status === "found").length;
  const analysed = rows.some((r) => r.status !== "not_checked");

  return (
    <Card id="role-coverage" data-testid="candidate-section-role-coverage">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <ListChecks className="size-4 text-muted-foreground" />{" "}
          {t("roleCoverageTitle")}
        </CardTitle>
        <p className="text-xs text-muted-foreground">
          {t("roleCoverageHint")}
        </p>
      </CardHeader>
      <CardContent className="text-sm">
        {/* The card holds its place while the matrix loads, so the column
            does not jump when it lands. */}
        {!matrix ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid="candidate-section-role-coverage-loading"
          >
            {tc("loading")}
          </p>
        ) : rows.length === 0 ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid="candidate-section-role-coverage-no-profile"
          >
            {t("roleCoverageNoProfile")}{" "}
            <Link
              href={`/recruitment/requisitions/${vacancyId}?tab=overview#competences`}
              className="underline underline-offset-2 hover:text-foreground"
            >
              {t("roleCoverageOpenProfile")}
            </Link>
          </p>
        ) : !analysed ? (
          <p
            className="text-xs text-muted-foreground"
            data-testid="candidate-section-role-coverage-not-analysed"
          >
            {canRunAnalysis
              ? t("roleCoverageNotAnalysed")
              : t("roleCoverageNotAnalysedReader")}
          </p>
        ) : (
          <>
            <p
              className="mb-2 text-xs text-muted-foreground"
              data-testid="candidate-section-role-coverage-summary"
            >
              {t("roleCoverageSummary", { found, total: rows.length })}
            </p>
            <ul className="divide-y">
              {rows.map(({ competence, status }) => (
                <li
                  key={competence.id}
                  className="flex items-center justify-between gap-3 py-2"
                  data-testid={`candidate-section-role-coverage-${competence.id}`}
                  data-status={status}
                >
                  <span className="min-w-0">{competence.name}</span>
                  <Badge
                    variant="outline"
                    className={cn(
                      "shrink-0 border",
                      status === "found"
                        ? BADGE_OUTLINE.emerald
                        : BADGE_OUTLINE.neutral,
                    )}
                  >
                    {t(STATUS_KEYS[status])}
                  </Badge>
                </li>
              ))}
            </ul>
          </>
        )}
      </CardContent>
    </Card>
  );
}
