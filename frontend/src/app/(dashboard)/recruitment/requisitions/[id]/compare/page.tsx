"use client";

import { useEffect, useMemo, useState } from "react";
import { useParams, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { formatScore } from "@/lib/recruitment-helpers";
import { api } from "@/lib/api";
import type { ComparisonResponse, ComparisonCompetence, Vacancy } from "@/lib/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ArrowLeft, Loader2, AlertTriangle, Check } from "lucide-react";
import { RecruitmentBreadcrumbs } from "@/components/recruitment";
import { criticalityLabel } from "@/components/recruitment/competence-tree-view";
import { ALERT_TONE } from "@/lib/badge-tones";

const DIVERGENCE_THRESHOLD = 1.5;

function divergenceFlag(comp: ComparisonCompetence): "ok" | "warn" | "none" {
  if (comp.divergence == null) return "none";
  return comp.divergence >= DIVERGENCE_THRESHOLD ? "warn" : "ok";
}

export default function CompareCandidatesPage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  const locale = useLocale();
  const search = useSearchParams();
  const [comparison, setComparison] = useState<ComparisonResponse | null>(null);
  const [vacancy, setVacancy] = useState<Vacancy | null>(null);
  const [fetchError, setFetchError] = useState<string | null>(null);
  const [requestKey, setRequestKey] = useState<string>("");

  const candidateIds = useMemo(() => {
    const raw = search.get("candidates") || "";
    return raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }, [search]);

  const tooFewCandidates = candidateIds.length < 2;
  const expectedKey = candidateIds.join(",");

  useEffect(() => {
    if (!id) return;
    api
      .get<Vacancy>(`/recruitment/vacancies/${id}`)
      .then(setVacancy)
      .catch(() => setVacancy(null));
  }, [id]);

  useEffect(() => {
    if (!id || tooFewCandidates) return;
    const params = new URLSearchParams();
    candidateIds.forEach((cid) => params.append("candidate_ids", cid));
    let cancelled = false;
    api
      .get<ComparisonResponse>(
        `/recruitment/vacancies/${id}/comparison?${params.toString()}`,
      )
      .then((res) => {
        if (cancelled) return;
        setComparison(res);
        setFetchError(null);
        setRequestKey(expectedKey);
      })
      .catch((err) => {
        if (cancelled) return;
        setFetchError(
          err instanceof Error ? err.message : t("compareLoadFailed"),
        );
        setRequestKey(expectedKey);
      });
    return () => {
      cancelled = true;
    };
  }, [id, candidateIds, tooFewCandidates, expectedKey, t]);

  // Loading is derived from "we expect data for these ids but haven't
  // received it yet" — no effect-driven setState needed.
  const loading = !tooFewCandidates && requestKey !== expectedKey && !fetchError;
  const error = tooFewCandidates
    ? t("compareSelectHint")
    : fetchError;

  const competences = comparison?.competences || [];
  const candidates = comparison?.candidates || [];
  // HRP-1322: a comparison of competence scores belongs to the Assessments
  // tab; the vacancy's default tab is its people now.
  const vacancyHref = `/recruitment/requisitions/${id}?tab=assessments`;

  return (
    <div className="space-y-6" data-testid="recruitment-compare-page">
      <RecruitmentBreadcrumbs
        segments={[
          { label: t("vacanciesTitle"), href: "/recruitment/requisitions" },
          {
            label: vacancy?.title || tc("vacancy"),
            href: vacancyHref,
          },
          { label: t("compareBreadcrumb") },
        ]}
      />

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">
            {t("compareTitle")}
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {candidates.length > 0
              ? t("compareSummary", {
                  candidates: String(candidates.length),
                  competences: String(competences.length),
                })
              : t("compareEmptySelection")}
          </p>
        </div>
        <Button
          size="sm"
          variant="outline"
          render={
            <Link href={vacancyHref}>
              <ArrowLeft className="mr-1 size-4" />
              {t("vacancyBackToVacancy")}
            </Link>
          }
        />
      </div>

      {loading && (
        <div className="flex items-center justify-center py-16 text-muted-foreground">
          <Loader2 className="size-4 animate-spin" />
          <span className="ml-2">{t("loading")}</span>
        </div>
      )}

      {error && (
        <div className={`rounded-lg border p-4 text-sm ${ALERT_TONE.yellow}`}>
          {error}
        </div>
      )}

      {!loading && !error && competences.length === 0 && (
        <div className="rounded-lg border border-dashed p-12 text-center text-muted-foreground">
          <p className="text-sm font-medium">{t("compareNoData")}</p>
          <p className="mt-1 text-xs">{t("compareNoDataHint")}</p>
        </div>
      )}

      {!loading && !error && competences.length > 0 && (
        <div className="rounded-lg border">
          <div className="max-h-[640px] overflow-auto">
            <Table data-testid="recruitment-compare-table">
              <TableHeader className="sticky top-0 z-10 bg-background">
                <TableRow>
                  {/* HRP-1331: names wrap and the columns are narrower,
                      so the most a comparison takes - five candidates, one
                      with a long surname - fits a 768 px screen (690 px). */}
                  <TableHead className="min-w-[8rem]">
                    {t("compareColCompetence")}
                  </TableHead>
                  {candidates.map((cand) => (
                    <TableHead
                      key={cand.id}
                      className="min-w-[5rem] whitespace-normal text-center"
                    >
                      <Link
                        href={`/recruitment/candidates/${cand.id}?vacancyId=${id}`}
                        className="font-medium hover:underline"
                      >
                        {cand.name}
                      </Link>
                    </TableHead>
                  ))}
                  <TableHead className="w-[5rem] text-right">Δ</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {competences.map((comp) => {
                  const flag = divergenceFlag(comp);
                  return (
                    <TableRow key={comp.competence_id}>
                      <TableCell className="font-medium whitespace-normal">
                        <div>{comp.name}</div>
                        {comp.criticality && (
                          <Badge variant="outline" className="mt-1 text-xs">
                            {/* HRP-672: same labels as the competence tree. */}
                            {criticalityLabel(t, comp.criticality)}
                          </Badge>
                        )}
                      </TableCell>
                      {candidates.map((cand) => {
                        const cell = comp.cells.find(
                          (c) => c.candidate_id === cand.id,
                        );
                        return (
                          <TableCell
                            key={cand.id}
                            className="text-center"
                          >
                            {cell && cell.score != null ? (
                              <div className="flex flex-col items-center">
                                <span className="text-lg font-semibold">
                                  {formatScore(cell.score, locale)}
                                </span>
                                <span className="text-xs text-muted-foreground">
                                  {cell.source}
                                </span>
                              </div>
                            ) : (
                              <span className="text-xs text-muted-foreground">
                                —
                              </span>
                            )}
                          </TableCell>
                        );
                      })}
                      <TableCell className="text-right">
                        {comp.divergence == null ? (
                          <span className="text-xs text-muted-foreground">—</span>
                        ) : flag === "warn" ? (
                          <Badge
                            variant="destructive"
                            className="gap-1"
                          >
                            <AlertTriangle className="size-3" />
                            {formatScore(comp.divergence, locale)}
                          </Badge>
                        ) : (
                          <Badge variant="secondary" className="gap-1">
                            <Check className="size-3" />
                            {formatScore(comp.divergence, locale)}
                          </Badge>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        </div>
      )}
    </div>
  );
}
