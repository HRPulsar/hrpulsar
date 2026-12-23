"use client";

import { useCallback, useEffect, useState } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { api } from "@/lib/api";
import { usePermissions } from "@/hooks/use-permissions";
import type { Vacancy, VacancyProfile } from "@/lib/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatDate } from "@/lib/date-format";
import {
  AssessmentsTab,
  RecruitmentBreadcrumbs,
  ReportsTab,
  VacancyQuestionsTab,
} from "@/components/recruitment";
import { RecruitmentSearch } from "@/components/recruitment/recruitment-search";
import { VacancyAnalyticsTab } from "@/components/recruitment/vacancy-analytics-tab";
import { VacancyAssessmentScaleBlock } from "@/components/recruitment/vacancy-assessment-scale";
import { VacancyAttachments } from "@/components/recruitment/vacancy-attachments";
import { HireNeedOriginLine } from "@/components/coverage/hire-need-origin";
import { VacancyActionsMenu } from "../_components/VacancyActionsMenu";
import { VacancyOverviewSection } from "../_components/VacancyOverviewSection";
import { VacancyCompetencesSection } from "../_components/VacancyCompetencesSection";
import { VacancyCandidatesSection } from "../_components/VacancyCandidatesSection";
import { ALERT_TONE } from "@/lib/badge-tones";
import {
  VACANCY_STATUS_COLORS,
  vacancyLocks,
  vacancyResolutionLabel,
  vacancyStatusBadgeLabel,
  vacancyStatusOptionLabel,
} from "@/lib/vacancy-status";
import {
  DEFAULT_VACANCY_TAB,
  VACANCY_TAB_KEYS,
  tabFromParam,
} from "@/lib/vacancy-tabs";

// HRP-1322: the people of the role are what a vacancy opens on; the vacancy
// card and the rest stay one tab away. The tab lives in `?tab=`, so a link
// can open any of them and Back from a candidate returns to the people.
// The tabs, their order and the default are in `@/lib/vacancy-tabs`.

// Legacy ?tab=profile / ?tab=candidates (HRP-180) → where those sections
// live now: the competences on Overview, the candidates on the default tab.
const LEGACY_TAB_TARGETS: Record<string, string> = {
  profile: "?tab=overview#competences",
  candidates: "",
};

export default function VacancyDetailPage() {
  const { id } = useParams<{ id: string }>();
  const t = useTranslations("recruitment");
  const tc = useTranslations("common");
  const router = useRouter();
  const { canManageSection } = usePermissions();
  const searchParams = useSearchParams();
  const [vacancy, setVacancy] = useState<Vacancy | null>(null);
  const [etag, setEtag] = useState<string | null>(null);
  const [profile, setProfile] = useState<VacancyProfile | null>(null);
  const [loading, setLoading] = useState(true);

  const loadVacancy = useCallback(async () => {
    try {
      const { data, headers } = await api.getWithMeta<Vacancy>(
        `/recruitment/vacancies/${id}`,
      );
      setVacancy(data);
      setEtag(headers.get("ETag"));
    } catch {
      // ignore
    }
  }, [id]);

  const loadProfile = useCallback(async () => {
    try {
      const data = await api.get<VacancyProfile>(
        `/recruitment/vacancies/${id}/profile`,
      );
      setProfile(data);
    } catch {
      // 404 means no profile yet
    }
  }, [id]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      await Promise.all([loadVacancy(), loadProfile()]);
      if (!cancelled) setLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [loadVacancy, loadProfile]);

  const tab = tabFromParam(searchParams.get("tab"));

  // HRP-180: rewrite legacy ?tab=profile / ?tab=candidates to the tab that
  // holds the section now. Own keys only: ``?tab=constructor`` is no tab.
  useEffect(() => {
    const legacy = searchParams.get("tab");
    if (legacy && Object.hasOwn(LEGACY_TAB_TARGETS, legacy)) {
      router.replace(
        `/recruitment/requisitions/${id}${LEGACY_TAB_TARGETS[legacy]}`,
      );
    }
  }, [searchParams, id, router]);

  // HRP-1322: a bookmark from before the tabs, ``/requisitions/{id}#competences``,
  // means the competences - on Overview now. The native call, like
  // ``selectTab``, so the tab follows at once and the jump below runs.
  useEffect(() => {
    if (searchParams.get("tab") || window.location.hash !== "#competences") return;
    window.history.replaceState(null, "", "?tab=overview#competences");
  }, [searchParams]);

  // A link to `#competences` lands before the vacancy has loaded, so the
  // browser's own jump finds nothing - repeat it once the section is drawn.
  useEffect(() => {
    if (loading) return;
    const anchor = window.location.hash.slice(1);
    if (anchor) document.getElementById(anchor)?.scrollIntoView();
  }, [loading, tab]);

  function selectTab(next: string) {
    // Read from the address bar, not `searchParams`: the candidates table
    // keeps its sort there too and the two must not drop each other's keys.
    const params = new URLSearchParams(window.location.search);
    if (next === DEFAULT_VACANCY_TAB) params.delete("tab");
    else params.set("tab", next);
    const query = params.toString();
    // The native call, not `router.replace`: it reaches `useSearchParams`
    // at once, where a router navigation waits for the server and the tab
    // would lag behind the click.
    window.history.replaceState(
      null,
      "",
      query ? `?${query}` : window.location.pathname,
    );
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        {tc("loading")}
      </div>
    );
  }

  if (!vacancy) {
    return (
      <div className="flex flex-col items-center justify-center py-12 text-muted-foreground">
        <p>{t("vacancyNotFound")}</p>
        <Button
          variant="outline"
          size="sm"
          className="mt-4"
          render={<Link href="/recruitment/requisitions" />}
        >
          {t("vacancyBackToList")}
        </Button>
      </div>
    );
  }

  // HRP-836: a closed or cancelled vacancy is read-only as a whole.
  const statusReadOnly = vacancyLocks(vacancy.status, "vacancy");
  // HRP-830: editing the vacancy is running hiring - `manage` on
  // recruitment; a `view` holder reads the same page. Attachments
  // upload/delete ask the same level (`runs_hiring`), so a reader gets
  // the block read-only instead of a 403.
  const canEdit =
    canManageSection("recruitment") && !vacancy.archived_at && !statusReadOnly;
  const resolution =
    vacancy.status === "closed"
      ? vacancyResolutionLabel(t, vacancy.close_resolution)
      : null;

  function handleSaved(next: Vacancy, nextEtag: string | null) {
    setVacancy(next);
    setEtag(nextEtag ?? etag);
  }

  return (
    <div data-testid="recruitment-vacancy-detail" className="space-y-6">
      <RecruitmentBreadcrumbs
        segments={[
          { label: t("vacanciesTitle"), href: "/recruitment/requisitions" },
          { label: vacancy.title },
        ]}
      />
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-tight">
              {vacancy.title}
            </h1>
            <Badge
              variant="secondary"
              className={
                vacancy.archived_at
                  ? "bg-muted text-muted-foreground"
                  : VACANCY_STATUS_COLORS[vacancy.status] || ""
              }
            >
              {vacancy.archived_at
                ? t("vacancyBadgeArchived")
                : vacancyStatusBadgeLabel(t, vacancy.status)}
            </Badge>
            {resolution && (
              <span
                className="text-sm text-muted-foreground"
                data-testid="vacancy-detail-resolution"
              >
                {resolution}
              </span>
            )}
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            {[
              vacancy.position_title,
              ...(vacancy.specializations ?? []).map((s) => s.title || s.id),
              ...(vacancy.grades ?? []).map((g) => g.title || g.id),
              vacancy.division_name,
              vacancy.location,
            ]
              .filter(Boolean)
              .join(" · ") || t("vacancyNoDetails")}
            {" · "}
            {vacancy.owner_name
              ? t("vacancyCreatedByLine", {
                  date: formatDate(vacancy.created_at),
                  owner: vacancy.owner_name,
                })
              : t("vacancyCreatedLine", {
                  date: formatDate(vacancy.created_at),
                })}
          </p>
          {/* HRP-801: the Coverage process this vacancy was opened from. */}
          <HireNeedOriginLine vacancyId={vacancy.id} className="mt-3 text-sm" />
        </div>
        {canManageSection("recruitment") && (
          <VacancyActionsMenu
            vacancy={vacancy}
            onChanged={() => {
              void loadVacancy();
            }}
          />
        )}
      </div>

      {vacancy.archived_at && (
        <div
          className={`rounded-md border p-3 text-sm ${ALERT_TONE.yellow}`}
          data-testid="vacancy-archived-banner"
        >
          {t("vacancyArchivedBanner")}
        </div>
      )}
      {statusReadOnly && !vacancy.archived_at && (
        <div
          className={`rounded-md border p-3 text-sm ${ALERT_TONE.yellow}`}
          data-testid="vacancy-status-readonly-banner"
        >
          {t("vacancyStatusReadOnlyBanner", {
            status: vacancyStatusOptionLabel(t, vacancy.status),
          })}
        </div>
      )}

      <RecruitmentSearch />

      <Tabs defaultValue={DEFAULT_VACANCY_TAB} value={tab} onValueChange={selectTab}>
        <TabsList data-testid="vacancy-tabs">
          {VACANCY_TAB_KEYS.map(({ value, testId, labelKey }) => (
            <TabsTrigger key={value} value={value} data-testid={testId}>
              {t(labelKey)}
            </TabsTrigger>
          ))}
        </TabsList>

        <TabsContent value="candidates" className="space-y-6">
          <VacancyCandidatesSection
            vacancyId={vacancy.id}
            count={vacancy.candidates_count ?? 0}
            readOnly={statusReadOnly}
            onCountChange={(n) => {
              // HRP-427: the first candidate opens a draft vacancy.
              if (n > 0 && vacancy.status === "draft") void loadVacancy();
            }}
          />
        </TabsContent>

        <TabsContent value="overview" className="space-y-6">
          <VacancyOverviewSection
            vacancy={vacancy}
            etag={etag}
            canEdit={canEdit}
            onSaved={handleSaved}
          />

          {/* HRP-186: Assessment scale picker (kept as standalone block until folded into Overview). */}
          <VacancyAssessmentScaleBlock
            vacancyId={id}
            initial={{
              id: vacancy.id,
              assessment_scale_id:
                (vacancy as { assessment_scale_id?: string | null })
                  .assessment_scale_id ?? null,
              assessment_scale_snapshot:
                (
                  vacancy as {
                    assessment_scale_snapshot?:
                      | { name?: string; levels?: { value: number; label: string; weight: number }[] }
                      | null;
                  }
                ).assessment_scale_snapshot ?? null,
            }}
            readOnly={statusReadOnly}
          />

          {/* HRP-846: context files for the profile prompt, back where the
              old Profile tab had them — right above the generated profile. */}
          <VacancyAttachments vacancyId={id} canEdit={canEdit} />

          <VacancyCompetencesSection
            vacancy={vacancy}
            profile={profile}
            canEdit={canEdit}
            onProfileChange={loadProfile}
          />
        </TabsContent>

        <TabsContent value="questions" className="space-y-4">
          {/* HRP-504: the tab loads its own candidates + competences from
              the vacancy-level question-sets endpoint. */}
          <VacancyQuestionsTab vacancyId={vacancy.id} />
        </TabsContent>

        <TabsContent value="assessments" className="space-y-4">
          <AssessmentsTab vacancyId={vacancy.id} />
        </TabsContent>

        <TabsContent value="reports" className="space-y-4">
          <ReportsTab vacancyId={vacancy.id} />
        </TabsContent>
        <TabsContent value="analytics" className="space-y-4">
          <VacancyAnalyticsTab vacancyId={vacancy.id} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
