"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { api } from "@/lib/api";
import type { Vacancy, VacancyList } from "@/lib/types";
import { formatDate } from "@/lib/date-format";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { LoadErrorState } from "@/components/load-error-state";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Hint } from "@/components/ui/hint";
import { Pagination } from "@/components/pagination";
import { usePermissions } from "@/hooks/use-permissions";
import { RecruitmentBreadcrumbs, RecruitmentTabs } from "@/components/recruitment";
import { RecruitmentSearch } from "@/components/recruitment/recruitment-search";
import { Briefcase, Plus, X } from "lucide-react";
import { VacancyActionsMenu } from "./_components/VacancyActionsMenu";
import {
  VACANCY_STATUS_COLORS,
  VACANCY_STATUS_OPTIONS,
  vacancyResolutionLabel,
  vacancyStatusBadgeLabel,
  vacancyStatusOptionLabel,
} from "@/lib/vacancy-status";

const PAGE_SIZE = 25;

export default function VacancyListPage() {
  const router = useRouter();
  const t = useTranslations("recruitment");
  const tSections = useTranslations("sections");
  const tc = useTranslations("common");
  const [vacancies, setVacancies] = useState<Vacancy[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [filterStatus, setFilterStatus] = useState("");
  // HRP-417: archived vacancies stay out of the list until asked for.
  const [showArchived, setShowArchived] = useState(false);
  const [archivedCount, setArchivedCount] = useState(0);

  // HRP-830: creating and the row actions are `manage` on recruitment -
  // `canManage` (admin/manager) showed them to a manager who got 403 and
  // hid them from the recruiter who runs hiring.
  const canManage = usePermissions().canManageSection("recruitment");

  const isArchivedView = filterStatus === "__archived__";

  const loadVacancies = useCallback(async () => {
    try {
      const params = new URLSearchParams();
      params.set("page", String(page));
      params.set("page_size", String(PAGE_SIZE));
      if (filterStatus === "__archived__") {
        params.set("archived", "only");
      } else {
        if (filterStatus) params.set("status", filterStatus);
        // HRP-417: archived rows are hidden until "Show archived (N)" is on
        // (supersedes HRP-363, which folded them into "All statuses").
        params.set("archived", showArchived ? "include" : "exclude");
      }
      const data = await api.get<VacancyList>(`/recruitment/vacancies?${params}`);
      setVacancies(data.items);
      setTotal(data.total);
      setArchivedCount(data.archived_count ?? 0);
      setLoadError(false);
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [page, filterStatus, showArchived]);

  useEffect(() => {
    loadVacancies();
  }, [loadVacancies]);

  function applyFilter(status: string) {
    setFilterStatus(status);
    setPage(1);
  }

  function clearFilters() {
    setFilterStatus("");
    setShowArchived(false);
    setPage(1);
  }

  const hasFilters = filterStatus || showArchived;

  // HRP-290 follow-up: the status/archived filter is applied server-side, so
  // the server `total` already respects it and covers all pages — the header
  // shows it, not the loaded page's length. HRP-1322: the search is its own
  // request over every vacancy and candidate, so it filters nothing here.
  const displayCount = total;

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        {tc("loading")}
      </div>
    );
  }

  return (
    <div data-testid="recruitment-vacancy-list" className="space-y-6">
      <RecruitmentBreadcrumbs segments={[{ label: t("vacanciesTitle") }]} />
      <RecruitmentTabs />
      <div className="flex items-center justify-between">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-2xl font-semibold tracking-tight">
              {t("vacanciesTitle")}
            </h1>
            <Hint
              text={tSections("recruitment.hint")}
              data-testid="recruitment-hint-title"
            />
          </div>
          {/* HRP-290: counter respects active filters (Assessments parity). */}
          <p
            className="text-sm text-muted-foreground"
            data-testid="recruitment-vacancy-count"
          >
            {t("vacancyCount", { count: displayCount })}
          </p>
        </div>
        {canManage && (
          <Button
            data-testid="recruitment-btn-create-vacancy"
            size="sm"
            onClick={() => router.push("/recruitment/requisitions/new")}
          >
            <Plus className="mr-1 h-4 w-4" />
            {t("vacancyCreateButton")}
          </Button>
        )}
      </div>

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-3">
        {/* Wide enough for the placeholder in every locale - from the
            small breakpoint up; on a phone it takes the row as it is. */}
        <div className="flex-1 sm:min-w-80">
          <RecruitmentSearch />
        </div>
        <Select value={filterStatus} onValueChange={(val) => applyFilter(val)}>
          <SelectTrigger
            className="w-36"
            data-testid="vacancy-status-filter"
          >
            <SelectValue placeholder={t("filterAllStatuses")}>
              {filterStatus === "__archived__"
                ? t("statusArchived")
                : filterStatus
                  ? vacancyStatusOptionLabel(t, filterStatus)
                  : t("filterAllStatuses")}
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="">{t("filterAllStatuses")}</SelectItem>
            {VACANCY_STATUS_OPTIONS.map((s) => (
              <SelectItem key={s} value={s}>
                {vacancyStatusOptionLabel(t, s)}
              </SelectItem>
            ))}
            <SelectItem value="__archived__">{t("statusArchived")}</SelectItem>
          </SelectContent>
        </Select>
        {!isArchivedView && (
          <label
            className="flex items-center gap-2 text-sm"
            data-testid="recruitment-vacancies-show-archived"
          >
            <Checkbox
              checked={showArchived}
              onCheckedChange={(checked) => {
                setShowArchived(!!checked);
                setPage(1);
              }}
            />
            {t("vacanciesShowArchived", { count: archivedCount })}
          </label>
        )}
        {hasFilters && (
          <Button variant="ghost" size="sm" onClick={clearFilters}>
            <X className="mr-1 h-3 w-3" />
            {t("actionClear")}
          </Button>
        )}
      </div>

      {loadError ? (
        <LoadErrorState
          testIdPrefix="recruitment-vacancy"
          onRetry={() => {
            setLoading(true);
            void loadVacancies();
          }}
        />
      ) : vacancies.length === 0 ? (
        <div
          data-testid="recruitment-vacancy-empty"
          className="rounded-lg border border-dashed p-12 text-center text-muted-foreground"
        >
          <Briefcase className="mx-auto mb-3 h-10 w-10 opacity-40" />
          <p className="text-sm font-medium">
            {isArchivedView
              ? t("vacanciesEmptyArchived")
              : hasFilters
                ? t("vacanciesEmptyFiltered")
                : t("vacanciesEmpty")}
          </p>
          {!hasFilters && canManage && (
            <p className="mt-1 text-xs">{t("vacanciesEmptyHint")}</p>
          )}
        </div>
      ) : (
        <>
          {/* HRP-1331: fits its box from 768 px up. Measured minimum in ru,
              the widest: 816 px with every column, 719 without Created, 588
              without Division too - so Created goes below 840 px of box and
              Division below 740 (a 768 px screen). */}
          <div className="@container rounded-lg border">
            <Table data-testid="recruitment-vacancy-table">
              <TableHeader>
                <TableRow>
                  <TableHead>{t("columnTitle")}</TableHead>
                  <TableHead>{t("columnPosition")}</TableHead>
                  <TableHead className="@max-[740px]:hidden">{t("columnDivision")}</TableHead>
                  <TableHead>{t("columnStatus")}</TableHead>
                  <TableHead>{t("candidatesTitle")}</TableHead>
                  <TableHead>{t("columnOwner")}</TableHead>
                  <TableHead className="@max-[840px]:hidden">{t("columnCreated")}</TableHead>
                  <TableHead className="w-12 text-right"></TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {vacancies.map((vacancy) => {
                  const isArchived = !!vacancy.archived_at;
                  // HRP-836: the close resolution rides next to the status.
                  const resolution =
                    vacancy.status === "closed"
                      ? vacancyResolutionLabel(t, vacancy.close_resolution)
                      : null;
                  return (
                    <TableRow
                      key={vacancy.id}
                      data-testid={`vacancy-list-row-${vacancy.id}`}
                      className={isArchived ? "opacity-60" : ""}
                    >
                      {/* HRP-1331: the shared cell does not wrap; long
                          values here wrap inside their own cell, so the
                          table fits its box in every locale (see above). */}
                      <TableCell className="font-medium whitespace-normal">
                        <Link
                          href={`/recruitment/requisitions/${vacancy.id}`}
                          className="hover:underline"
                          data-testid={`recruitment-vacancy-row-${vacancy.id}-title`}
                        >
                          {vacancy.title}
                        </Link>
                      </TableCell>
                      <TableCell className="text-muted-foreground whitespace-normal">
                        {vacancy.position_title || "—"}
                      </TableCell>
                      <TableCell className="text-muted-foreground whitespace-normal @max-[740px]:hidden">
                        {vacancy.division_name || "—"}
                      </TableCell>
                      <TableCell className="whitespace-normal">
                        {/* The chip and its hint stay on one line. */}
                        <span className="inline-flex items-center gap-1 align-middle">
                          <Badge
                            variant="secondary"
                            className={
                              isArchived
                                ? "bg-muted text-muted-foreground"
                                : VACANCY_STATUS_COLORS[vacancy.status] || ""
                            }
                          >
                            {isArchived
                              ? t("vacancyBadgeArchived")
                              : vacancyStatusBadgeLabel(t, vacancy.status)}
                          </Badge>
                          {/* HRP-1322: a draft says why it is not in live
                              hiring yet - the one thing Publish refuses on.
                              HRP-1331 (QA 18.12): as a hint on the chip, not
                              a line in the cell; competences are added on
                              the vacancy page. Hover, keyboard focus and a
                              tap open it. */}
                          {vacancy.status === "draft" && !isArchived && (
                            <span
                              className="inline-flex"
                              data-testid={`vacancy-list-row-${vacancy.id}-blocker`}
                              data-blocker={vacancy.publish_blocker ?? "none"}
                            >
                              <Hint
                                text={
                                  vacancy.publish_blocker === "no_competences"
                                    ? t("vacancyBlockerNoCompetences")
                                    : t("vacancyReadyToPublish")
                                }
                              />
                            </span>
                          )}
                        </span>
                        {resolution && (
                          <span
                            className="ml-2 text-xs text-muted-foreground"
                            data-testid={`vacancy-list-row-${vacancy.id}-resolution`}
                          >
                            {resolution}
                          </span>
                        )}
                      </TableCell>
                      <TableCell className="text-muted-foreground">
                        {vacancy.candidates_count ?? 0}
                      </TableCell>
                      <TableCell className="text-muted-foreground whitespace-normal">
                        {vacancy.owner_name || "—"}
                      </TableCell>
                      <TableCell className="text-muted-foreground @max-[840px]:hidden">
                        {formatDate(vacancy.created_at)}
                      </TableCell>
                      <TableCell className="text-right">
                        {canManage && (
                          <VacancyActionsMenu
                            vacancy={vacancy}
                            onChanged={loadVacancies}
                          />
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
          <Pagination page={page} pageSize={PAGE_SIZE} total={total} onPageChange={setPage} />
        </>
      )}
    </div>
  );
}
