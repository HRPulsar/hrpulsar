"use client";

// The candidate's applications, one line per vacancy (HRP-424 order on the
// candidate page). Its own file so a test can render it - the page cannot be
// mounted under vitest.

import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { Briefcase } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AiVerdictBadge } from "@/components/recruitment/ai-verdict-badge";
import { formatDate } from "@/lib/date-format";
import { labelForRound } from "@/lib/manager-assessment-rounds";
import { formatScore } from "@/lib/recruitment-helpers";
import type { CandidateCanonicalCard } from "@/lib/recruitment-types";
import { cn } from "@/lib/utils";

export function VacancyApplicationsCard({
  card,
}: {
  card: CandidateCanonicalCard;
}) {
  const t = useTranslations("recruitment");
  const locale = useLocale();
  const apps = card.vacancy_applications;
  return (
    <Card data-testid="candidate-card-section-applications">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <Briefcase className="size-4 text-muted-foreground" />{" "}
          {t("candidateApplicationsTitle")}
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {apps.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {t("candidateNoApplications")}
          </p>
        ) : (
          <ul className="space-y-2">
            {apps.map((a) => (
              <li
                key={a.cv_id}
                className="flex items-center justify-between gap-3 rounded-md border px-3 py-2 text-sm"
                data-testid={`candidate-card-application-${a.cv_id}`}
              >
                <div className="min-w-0">
                  {a.vacancy_title ? (
                    <Link
                      href={`/recruitment/requisitions/${a.vacancy_id}`}
                      className="block truncate font-medium hover:underline"
                    >
                      {a.vacancy_title}
                    </Link>
                  ) : (
                    <span className="block truncate font-medium">
                      {t("candidateVacancyFallback", {
                        id: a.vacancy_id.slice(0, 8),
                      })}
                    </span>
                  )}
                  <p className="text-xs text-muted-foreground">
                    {/* HRP-1331: the stage and the date, for every stage - the
                        stage's name is the tenant's own word for an outcome, a
                        status next to it only repeated it ("Rejected ·
                        Rejected"). The date is ISO, as everywhere (HRP-152). */}
                    {t("candidateApplicationMetaOpen", {
                      stage: a.stage_name || "—",
                      date: formatDate(a.added_at),
                    })}
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {a.manager_score !== null && (
                    <span
                      className={cn(
                        "rounded-full bg-muted px-2 py-0.5 text-xs tabular-nums",
                      )}
                      // HRP-727: the score comes from exactly one round, so
                      // hovering it says which — a hand-typed score names none.
                      title={
                        a.manager_score_round
                          ? t("candidatesTableScoreRoundTooltip", {
                              round: labelForRound(t, a.manager_score_round),
                            })
                          : undefined
                      }
                      data-testid={`candidate-card-application-${a.cv_id}-manager-score`}
                    >
                      {t("candidateManagerScore", {
                        score: formatScore(a.manager_score, locale),
                      })}
                    </span>
                  )}
                  <AiVerdictBadge
                    verdict={a.ai_verdict}
                    aiScore={a.ai_score}
                    summary={a.ai_verdict_summary}
                    testIdPrefix={`candidate-card-application-${a.cv_id}`}
                  />
                </div>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

