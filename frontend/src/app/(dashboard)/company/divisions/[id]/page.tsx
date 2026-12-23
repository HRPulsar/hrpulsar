"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { EmployeeName } from "@/components/employees/employee-name";
import { api } from "@/lib/api";
import { fetchAllPages } from "@/lib/api/paginate";
import { flattenTree } from "@/lib/utils";
import { formatDate } from "@/lib/date-format";
import type {
  Division,
  Employee,
  EmployeeList as EmployeeListResponse,
  PendingRoleDowngrade,
  PositionList as PositionListResponse,
  SpecializationDivision,
} from "@/lib/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { EmployeeList } from "@/components/employees/EmployeeListRow";
import { AddEmployeeDialog } from "@/components/employees/AddEmployeeDialog";
import type { Position } from "@/lib/types";
import {
  EMPTY_FILTERS,
  activeFilterCount,
  allFullRows,
  applyDivisionFilters,
  collectDivisionSubtreeIds,
  deriveGradeOptions,
  derivePositionOptions,
  deriveSpecializationOptions,
  deriveSpecializationTiles,
  hasActiveDivisionFilters,
  reconcileDivisionFilters,
  type DivisionEmployeeFilters,
} from "@/lib/division-employee-filters";
import { Checkbox } from "@/components/ui/checkbox";
import { usePermissions } from "@/hooks/use-permissions";
import { useAuth } from "@/context/auth-context";
import { headCandidates } from "@/lib/division-heads";
import { SubjectAreaSelect } from "@/components/subject-area-select";
import {
  areaAfterParentChange,
  inheritedSubjectArea,
  type SubjectArea,
} from "@/lib/subject-areas";
import { holdsAdminLevel } from "@/lib/user-role-label";
import { ArrowLeft, Pencil, Users, X } from "lucide-react";
import { toast } from "sonner";
import { gradeTitleLabel } from "@/lib/reference-labels";

const emptyDivisionForm = {
  name: "",
  description: "",
  subject_area: "" as SubjectArea | "",
  parent_id: "",
  manager_id: "",
  deputy_manager_id: "",
};

// HRP-59: Base UI's <Select.Value> falls back to serializing the raw
// `value` (a UUID) when the children expression returns `undefined`
// AND no rendered `<SelectItem>` matches it — which happens before the
// dropdown is opened. Always returning a string from the children
// keeps the trigger label readable even when the employees list is
// still loading or has been trimmed by API pagination.
function employeeLabel(
  id: string,
  employees: Employee[],
  fallback: string | null | undefined,
  noneLabel: string,
): string {
  if (!id) return noneLabel;
  const emp = employees.find((e) => e.id === id);
  if (emp) return emp.user_name?.trim() || emp.user_email || "—";
  return fallback?.trim() || "—";
}

export default function DivisionDetailPage() {
  const t = useTranslations("company");
  const tRef = useTranslations("reference");
  const tc = useTranslations("common");
  const { id } = useParams<{ id: string }>();
  const {
    canAssignRoles,
    canManageSection,
    canViewEmployeeRecords: canViewHrData,
    isAdmin,
    isAdminLevel,
  } = usePermissions();
  // HRP-819: a division head edits only the subtree they manage; the API
  // answers 403 outside it, so the button is not rendered there. HRP-828:
  // only at `manage` on the section.
  const [inWriteScope, setInWriteScope] = useState(false);
  const [scopeIds, setScopeIds] = useState<Set<string>>(new Set());
  const canEditDivision =
    canManageSection("company") && (isAdmin || inWriteScope);
  // HRP-829: adding someone here writes their record - `manage` on
  // employees, and this division must be in the caller's subtree.
  const canAddEmployee =
    canManageSection("employees") && (isAdminLevel || inWriteScope);
  const [division, setDivision] = useState<Division | null>(null);
  const [allDivisions, setAllDivisions] = useState<Division[]>([]);
  const [allEmployees, setAllEmployees] = useState<Employee[]>([]);
  // HRP-829: below the admin level nobody moves themselves or an
  // admin-level colleague - the API refuses both.
  const { user } = useAuth();
  const heads = headCandidates(allEmployees, {
    adminLevel: isAdminLevel,
    scopeIds,
    userId: user?.id,
  });
  const seatFromElsewhere = (id: string) =>
    !isAdminLevel && Boolean(id) && !heads.some((e) => e.id === id);
  const writableEmployees = isAdminLevel
    ? allEmployees
    : allEmployees.filter((e) => e.user_id !== user?.id && !holdsAdminLevel(e.roles));
  const [specializations, setSpecializations] = useState<SpecializationDivision[]>([]);
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [loading, setLoading] = useState(true);
  // HRP-58: filter state for the Employees block. Specialization plates
  // already wrote to `filterSpecId` — keep the same path but extend with
  // position + grade (AND-combined). The filters object is opaque to the
  // page, so the matcher / option deriver live in a tiny pure module.
  const [filters, setFilters] = useState<DivisionEmployeeFilters>(EMPTY_FILTERS);
  const filterSpecId = filters.specializationId;
  const [editOpen, setEditOpen] = useState(false);
  const [editForm, setEditForm] = useState(emptyDivisionForm);
  // HRP-1281: the area in the field was put there by the form, not picked.
  const [areaAuto, setAreaAuto] = useState(false);
  const [saving, setSaving] = useState(false);
  const [pendingDowngrade, setPendingDowngrade] = useState<PendingRoleDowngrade[]>([]);
  const [downgradeIndex, setDowngradeIndex] = useState(0);
  const [downgrading, setDowngrading] = useState(false);
  // HRP-174: state for the contextual "Add employee" modal opened from
  // the Employees block (header button + empty-state CTA).
  const [addEmployeeOpen, setAddEmployeeOpen] = useState(false);
  const [allPositions, setAllPositions] = useState<Position[]>([]);
  // HRP-58 REDO: divisions nest without a depth limit and the people who
  // hold a specialization usually sit in the leaf departments. Counting
  // only the division's own rows made every parent — and any level whose
  // specializations are mapped further up — report "Specializations (0)".
  // The page now loads the whole subtree and lets the operator narrow it
  // back down to the division itself.
  const [includeSubDivisions, setIncludeSubDivisions] = useState(true);

  const load = useCallback(async () => {
    try {
      // HRP-174: positions are needed so the Add-employee modal can
      // surface them as an optional picker. Pull alongside the existing
      // payloads to avoid an extra round-trip when the modal opens.
      const [div, specs, empList, divsAll, empsAll, posAll, scope] =
        await Promise.allSettled([
          api.get<Division>(`/divisions/${id}`),
          // HRP-571: the subtree's mappings, not just this division's —
          // a child department that is mapped but not yet staffed has
          // specializations to show, and the tiles below scope the rows
          // back down with the same toggle the employees use.
          api.get<SpecializationDivision[]>(
            `/divisions/${id}/specializations?include_sub_divisions=true`,
          ),
          // HRP-58: `include_sub_divisions` widens the filter to the
          // division subtree server-side, so nested departments are in
          // the payload once and the scope toggle stays a client-side
          // narrowing (no refetch, no second round-trip).
          //
          // Drained page by page rather than a single capped request:
          // every counter on this page is computed from this array, and
          // a silently truncated one undercounts the plates and can show
          // an empty table for a division that has people.
          //
          // HRP-1057: `tenant_wide` - without it a manager's list stays
          // inside the managed subtree, and a division outside it reads
          // as empty. Out-of-subtree people come back as directory rows.
          fetchAllPages<Employee>((skip, limit) =>
            api.get<EmployeeListResponse>(
              `/employees?division_id=${id}&include_sub_divisions=true&tenant_wide=true` +
                `&skip=${skip}&limit=${limit}`,
            ),
          ),
          api.get<Division[]>("/divisions"),
          api.get<EmployeeListResponse>("/employees?limit=500"),
          api.get<PositionListResponse>("/positions?lifecycle_status=active"),
          api.get<{ id: string }[]>("/divisions/scope"),
        ]);
      if (div.status === "fulfilled") setDivision(div.value);
      if (specs.status === "fulfilled") setSpecializations(specs.value);
      if (empList.status === "fulfilled") setEmployees(empList.value.items);
      if (divsAll.status === "fulfilled") setAllDivisions(divsAll.value);
      if (empsAll.status === "fulfilled") setAllEmployees(empsAll.value.items);
      if (posAll.status === "fulfilled") setAllPositions(posAll.value.items);
      if (scope.status === "fulfilled") {
        setInWriteScope(scope.value.some((d) => d.id === id));
        setScopeIds(new Set(scope.value.map((d) => d.id)));
      }
      if (div.status === "rejected") toast.error(t("toastDivisionLoadFailed"));
    } finally {
      setLoading(false);
    }
  }, [id, t]);

  useEffect(() => {
    load();
  }, [load]);

  // HRP-58 REDO: the subtree ids only gate the scope control — the
  // employee payload itself is already scoped by the API.
  const subtreeIds = useMemo(
    () => collectDivisionSubtreeIds(allDivisions, id),
    [allDivisions, id],
  );
  const hasSubDivisions = subtreeIds.length > 1;
  // HRP-1057: outside a manager's subtree the rows are directory rows -
  // no specialization / position / grade ids, no hire date - so the tiles,
  // the filters and the HR columns follow the rows, not the role.
  const hrView = canViewHrData && allFullRows(employees);

  // Every block on this page reads the same scoped set, so the tiles, the
  // dropdown options, the counters and the table can never disagree —
  // the desync QA reported on the third nesting level.
  const scopedEmployees = useMemo(
    () =>
      includeSubDivisions
        ? employees
        : employees.filter((e) => e.division_id === id),
    [employees, includeSubDivisions, id],
  );

  const scopedSpecializations = useMemo(
    () =>
      includeSubDivisions
        ? specializations
        : specializations.filter((s) => s.division_id === id),
    [specializations, includeSubDivisions, id],
  );

  const specializationTiles = useMemo(
    () => deriveSpecializationTiles(scopedSpecializations, scopedEmployees),
    [scopedSpecializations, scopedEmployees],
  );

  const filteredEmployees = useMemo(
    () => applyDivisionFilters(scopedEmployees, filters),
    [scopedEmployees, filters],
  );

  // HRP-58: dropdown options are derived from the actual division
  // employees so the picker never offers a value that yields zero rows.
  const positionOptions = useMemo(
    () => derivePositionOptions(scopedEmployees),
    [scopedEmployees],
  );
  const gradeOptions = useMemo(
    () =>
      // HRP-735: deriveGradeOptions sorts on the stored English title, so
      // re-sort once the labels are localized or the picker reads jumbled.
      deriveGradeOptions(scopedEmployees)
        .map((o) => ({ ...o, title: gradeTitleLabel(tRef, o.title) }))
        .sort((a, b) => a.title.localeCompare(b.title)),
    [scopedEmployees, tRef],
  );
  // HRP-58 REDO: union of the division's mapped specializations (what the
  // tiles render, zero-employee ones included) and the specializations the
  // loaded employees actually carry. An employee's specialization follows
  // their position, so it need not be mapped to the division — taking only
  // the catalogue would make those rows unreachable by this filter, and
  // taking only the employees would leave a tile with no matching option.
  const specializationOptions = useMemo(
    () => deriveSpecializationOptions(scopedSpecializations, scopedEmployees),
    [scopedSpecializations, scopedEmployees],
  );
  // HRP-58: narrowing the scope shrinks the option lists, so a value
  // picked under the wider one would linger as a dangling id — "Unknown"
  // on the chip and an empty table. Clear whatever is no longer offered.
  useEffect(() => {
    setFilters((prev) =>
      reconcileDivisionFilters(prev, {
        specializations: specializationOptions,
        positions: positionOptions,
        grades: gradeOptions,
      }),
    );
  }, [specializationOptions, positionOptions, gradeOptions]);

  const flatDivisions = useMemo(() => flattenTree(allDivisions), [allDivisions]);

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        {tc("loading")}
      </div>
    );
  }

  if (!division) {
    return (
      <div className="space-y-4">
        <Button variant="ghost" size="sm" render={<Link href="/company" />}>
          <ArrowLeft className="mr-1 h-4 w-4" />
          {t("backToCompany")}
        </Button>
        <div className="py-12 text-center text-muted-foreground">
          {t("divisionNotFound")}
        </div>
      </div>
    );
  }

  // HRP-58 REDO: resolve from the union (catalogue + employee-held), not
  // from the mapping catalogue alone — otherwise filtering on a
  // specialization that nobody mapped to this division shows "Unknown".
  const filterSpecTitle = filterSpecId
    ? specializationOptions.find((o) => o.id === filterSpecId)?.title ??
      tc("unknown")
    : null;

  function openEditDialog() {
    if (!division) return;
    setAreaAuto(false);
    setEditForm({
      name: division.name,
      description: division.description || "",
      subject_area: division.subject_area ?? "",
      parent_id: division.parent_id || "",
      manager_id: division.manager_id || "",
      deputy_manager_id: division.deputy_manager_id || "",
    });
    setEditOpen(true);
  }

  async function saveDivision() {
    if (!division) return;
    setSaving(true);
    try {
      const payload = {
        ...editForm,
        subject_area: editForm.subject_area || null,
        parent_id: editForm.parent_id || null,
        manager_id: editForm.manager_id || null,
        deputy_manager_id: editForm.deputy_manager_id || null,
      };
      const result = await api.put<Division>(`/divisions/${division.id}`, payload);
      toast.success(t("toastDivisionUpdated"));
      setEditOpen(false);
      const pending = result.pending_role_downgrade ?? [];
      // HRP-196: the server now auto-downgrades the previous manager
      // when they lose their last division. Surfacing the affected names
      // in a toast keeps the operator informed without an extra prompt.
      // Anything not flagged `downgraded` (legacy clients / future opt-in
      // confirm flow) still falls through to the existing confirm dialog.
      const auto = pending.filter((p) => p.downgraded);
      const manual = pending.filter((p) => !p.downgraded);
      if (auto.length > 0) {
        const names = auto
          .map((p) => p.user_name)
          .filter((n): n is string => Boolean(n));
        if (names.length > 0) {
          toast.success(
            names.length === 1
              ? t("toastDowngradedNamed", { name: names[0] })
              : t("toastDowngradedCount", { count: names.length }),
          );
        } else {
          toast.success(t("toastPreviousManagerDowngraded"));
        }
      }
      // HRP-196: the same flow auto-upgrades employees just put in a
      // manager seat. Surfacing the upgrade keeps the operator's mental
      // model in sync with the actual role graph instead of leaving the
      // promotion invisible until they navigate to another page.
      const upgrades = result.role_upgrades ?? [];
      if (upgrades.length > 0) {
        const names = upgrades
          .map((u) => u.user_name)
          .filter((n): n is string => Boolean(n));
        if (names.length > 0) {
          toast.success(
            names.length === 1
              ? t("toastPromotedNamed", { name: names[0] })
              : t("toastPromotedCount", { count: names.length }),
          );
        } else {
          toast.success(t("toastUserPromoted"));
        }
      }
      // HRP-829: the downgrade is PUT /employees/{id}/role - the admin
      // role's; anyone else leaves the role as it is (HRP-857).
      if (manual.length > 0 && canAssignRoles) {
        setPendingDowngrade(manual);
        setDowngradeIndex(0);
      }
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("toastSaveFailed"));
    } finally {
      setSaving(false);
    }
  }

  function advanceDowngrade() {
    if (downgradeIndex + 1 >= pendingDowngrade.length) {
      setPendingDowngrade([]);
      setDowngradeIndex(0);
    } else {
      setDowngradeIndex(downgradeIndex + 1);
    }
  }

  async function confirmDowngrade() {
    const target = pendingDowngrade[downgradeIndex];
    if (!target) return;
    setDowngrading(true);
    try {
      await api.put(`/employees/${target.employee_id}/role`, {
        role_code: "employee",
      });
      toast.success(
        target.user_name
          ? t("toastDowngradedNamed", { name: target.user_name })
          : t("toastRoleDowngraded"),
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("toastDowngradeFailed"));
    } finally {
      setDowngrading(false);
      advanceDowngrade();
    }
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center gap-4">
        <Button variant="ghost" size="icon-sm" render={<Link href="/company" />}>
          <ArrowLeft className="h-4 w-4" />
        </Button>
        <div className="flex-1">
          <h1 className="text-2xl font-semibold tracking-tight">{division.name}</h1>
          {division.description && (
            <p className="text-sm text-muted-foreground">{division.description}</p>
          )}
        </div>
        {canEditDivision && (
          <Button
            variant="outline"
            size="sm"
            data-testid="division-detail-btn-edit"
            onClick={openEditDialog}
          >
            <Pencil className="mr-1 h-4 w-4" />
            {t("edit")}
          </Button>
        )}
      </div>

      {/* Info card */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t("divisionInfo")}</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 gap-4 text-sm md:grid-cols-4">
            <div>
              <p className="text-muted-foreground">{t("manager")}</p>
              <p className="font-medium">
                {division.manager_name ? (
                  <EmployeeName
                    employeeId={division.manager_id}
                    linkClassName="hover:underline"
                    testId="division-detail-manager"
                  >
                    {division.manager_name}
                  </EmployeeName>
                ) : (
                  t("notAssigned")
                )}
              </p>
            </div>
            <div>
              <p className="text-muted-foreground">{t("deputyManager")}</p>
              <p className="font-medium">
                {division.deputy_manager_name ? (
                  <EmployeeName
                    employeeId={division.deputy_manager_id}
                    linkClassName="hover:underline"
                    testId="division-detail-deputy"
                  >
                    {division.deputy_manager_name}
                  </EmployeeName>
                ) : (
                  t("notAssigned")
                )}
              </p>
            </div>
            <div>
              <p className="text-muted-foreground">
                {hasSubDivisions && includeSubDivisions
                  ? t("employeesWithSubDivisions")
                  : t("employees")}
              </p>
              <p className="font-medium" data-testid="division-detail-headcount">
                {scopedEmployees.length}
              </p>
            </div>
            <div>
              <p className="text-muted-foreground">{t("created")}</p>
              <p className="font-medium">{formatDate(division.created_at)}</p>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Specializations — HRP-623: the tiles count employees by
          specialization, a field the directory schema does not carry, so
          for a rank-and-file caller every tile would read 0 while the
          table below lists the whole department. */}
      {hrView && (
      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            {t("specializationsWithCount", {
              count: specializationTiles.length,
            })}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {specializationTiles.length === 0 ? (
            <p className="py-4 text-center text-sm text-muted-foreground">
              {t("divisionNoSpecializations")}
            </p>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {specializationTiles.map((tile) => {
                const active = filterSpecId === tile.specializationId;
                return (
                  <button
                    type="button"
                    key={tile.specializationId}
                    data-testid={`division-spec-${tile.specializationId}-filter`}
                    aria-pressed={active}
                    onClick={() =>
                      setFilters((prev) => ({
                        ...prev,
                        specializationId: active ? null : tile.specializationId,
                      }))
                    }
                    className={`flex items-center justify-between rounded-lg border p-3 text-left transition-colors hover:bg-accent ${
                      active ? "border-primary bg-accent" : ""
                    }`}
                  >
                    <span className="text-sm font-medium">{tile.title}</span>
                    <Badge variant="secondary" className="gap-1">
                      <Users className="h-3 w-3" />
                      {tile.count}
                    </Badge>
                  </button>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>
      )}

      {/* Employees list */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <CardTitle
              className="text-base"
              // HRP-58: aria-live so screen readers announce the
              // updated visible/total count when filters change.
              aria-live="polite"
            >
              {t("employees")}{" "}
              <span className="text-muted-foreground">
                {hasActiveDivisionFilters(filters)
                  ? t("employeesVisibleOfTotal", {
                      visible: filteredEmployees.length,
                      total: scopedEmployees.length,
                    })
                  : t("employeesVisible", {
                      visible: filteredEmployees.length,
                    })}
              </span>
            </CardTitle>
            <div className="flex flex-wrap items-center gap-2">
              {/* HRP-58 REDO: scope switch. Nested departments are in the
                  payload already, so this narrows client-side and every
                  block above and below follows it in the same render. It
                  only appears when the division actually has children. */}
              {hasSubDivisions ? (
                <label className="flex items-center gap-2 text-sm text-muted-foreground">
                  <Checkbox
                    checked={includeSubDivisions}
                    onCheckedChange={() => setIncludeSubDivisions((v) => !v)}
                    data-testid="division-employees-include-sub"
                    aria-label={t("includeSubDivisions")}
                  />
                  {t("includeSubDivisions")}
                </label>
              ) : null}
              {hrView && (
              <>
              {/* HRP-58: Position filter — dropdown, options derived from
                  the loaded employees so the picker never offers a value
                  that yields zero rows. The explicit children inside
                  <SelectValue> defeat Base UI's fallback to the raw
                  value (UUID) when no <SelectItem> matches the current
                  selection yet (see HRP-59 note above). */}
              <Select
                value={filters.positionId ?? ""}
                onValueChange={(val) =>
                  setFilters((prev) => ({ ...prev, positionId: val || null }))
                }
              >
                <SelectTrigger
                  className="h-8 w-[200px]"
                  data-testid="division-employees-position-filter"
                  aria-label={t("filterByPosition")}
                >
                  <SelectValue placeholder={t("allPositions")}>
                    {filters.positionId
                      ? positionOptions.find(
                          (o) => o.id === filters.positionId,
                        )?.title ?? t("allPositions")
                      : t("allPositions")}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="">{t("allPositions")}</SelectItem>
                  {positionOptions.map((opt) => (
                    <SelectItem key={opt.id} value={opt.id}>
                      {opt.title}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {/* HRP-58 REDO: Specialization filter — the third dropdown.
                  It stays in sync with the specialization tiles above:
                  both write the same `filters.specializationId`, so
                  clicking a tile selects it here and vice versa. Same
                  <SelectValue> explicit-children guard as Position. */}
              <Select
                value={filters.specializationId ?? ""}
                onValueChange={(val) =>
                  setFilters((prev) => ({
                    ...prev,
                    specializationId: val || null,
                  }))
                }
              >
                <SelectTrigger
                  className="h-8 w-[200px]"
                  data-testid="division-employees-specialization-filter"
                  aria-label={t("filterBySpecialization")}
                >
                  <SelectValue placeholder={t("filterAllSpecializations")}>
                    {filters.specializationId
                      ? specializationOptions.find(
                          (o) => o.id === filters.specializationId,
                        )?.title ?? t("filterAllSpecializations")
                      : t("filterAllSpecializations")}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="">
                    {t("filterAllSpecializations")}
                  </SelectItem>
                  {specializationOptions.map((opt) => (
                    <SelectItem key={opt.id} value={opt.id}>
                      {opt.title}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {/* HRP-58: Grade filter — same pattern as Position. */}
              <Select
                value={filters.gradeId ?? ""}
                onValueChange={(val) =>
                  setFilters((prev) => ({ ...prev, gradeId: val || null }))
                }
              >
                <SelectTrigger
                  className="h-8 w-[160px]"
                  data-testid="division-employees-grade-filter"
                  aria-label={t("filterByGrade")}
                >
                  <SelectValue placeholder={t("allGrades")}>
                    {filters.gradeId
                      ? gradeOptions.find((o) => o.id === filters.gradeId)
                          ?.title ?? t("allGrades")
                      : t("allGrades")}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="">{t("allGrades")}</SelectItem>
                  {gradeOptions.map((opt) => (
                    <SelectItem key={opt.id} value={opt.id}>
                      {opt.title}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              </>
              )}
              {/* HRP-174: Add employee — opens a contextual modal so HR
                  can add existing or create a new employee without
                  leaving the division detail page. */}
              {canAddEmployee ? (
                <Button
                  size="sm"
                  data-testid="division-detail-btn-add-employee"
                  onClick={() => setAddEmployeeOpen(true)}
                >
                  {t("addEmployee")}
                </Button>
              ) : null}
            </div>
          </div>
          {hasActiveDivisionFilters(filters) ? (
            <div className="flex flex-wrap items-center gap-2 pt-1 text-xs">
              {filters.specializationId ? (
                <Badge
                  variant="outline"
                  className="gap-1 pr-1"
                  data-testid="division-employees-specialization-filter-chip"
                >
                  {t("chipSpecialization", {
                    value: filterSpecTitle ?? tc("unknown"),
                  })}
                  <button
                    type="button"
                    data-testid="division-employees-filter-clear"
                    className="ml-1 inline-flex h-4 w-4 items-center justify-center rounded-full hover:bg-muted"
                    onClick={() =>
                      setFilters((prev) => ({ ...prev, specializationId: null }))
                    }
                    aria-label={t("clearSpecializationFilter")}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </Badge>
              ) : null}
              {filters.positionId ? (
                <Badge
                  variant="outline"
                  className="gap-1 pr-1"
                  data-testid="division-employees-position-filter-chip"
                >
                  {t("chipPosition", {
                    value:
                      positionOptions.find((o) => o.id === filters.positionId)
                        ?.title ?? tc("unknown"),
                  })}
                  <button
                    type="button"
                    data-testid="division-employees-position-filter-clear"
                    className="ml-1 inline-flex h-4 w-4 items-center justify-center rounded-full hover:bg-muted"
                    onClick={() =>
                      setFilters((prev) => ({ ...prev, positionId: null }))
                    }
                    aria-label={t("clearPositionFilter")}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </Badge>
              ) : null}
              {filters.gradeId ? (
                <Badge
                  variant="outline"
                  className="gap-1 pr-1"
                  data-testid="division-employees-grade-filter-chip"
                >
                  {t("chipGrade", {
                    value:
                      gradeOptions.find((o) => o.id === filters.gradeId)
                        ?.title ?? tc("unknown"),
                  })}
                  <button
                    type="button"
                    data-testid="division-employees-grade-filter-clear"
                    className="ml-1 inline-flex h-4 w-4 items-center justify-center rounded-full hover:bg-muted"
                    onClick={() =>
                      setFilters((prev) => ({ ...prev, gradeId: null }))
                    }
                    aria-label={t("clearGradeFilter")}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </Badge>
              ) : null}
              {activeFilterCount(filters) >= 2 ? (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-6 px-2 text-xs"
                  data-testid="division-employees-filter-clear-all"
                  onClick={() => setFilters(EMPTY_FILTERS)}
                >
                  {t("clearAll")}
                </Button>
              ) : null}
            </div>
          ) : null}
        </CardHeader>
        <CardContent>
          {hasActiveDivisionFilters(filters) && filteredEmployees.length === 0 ? (
            <div
              data-testid="division-detail-employees-empty"
              className="space-y-3 py-6 text-center"
            >
              <p className="text-sm text-muted-foreground">
                {t("divisionEmployeesNoMatches")}
              </p>
              <Button
                variant="outline"
                size="sm"
                data-testid="division-employees-empty-clear-all"
                onClick={() => setFilters(EMPTY_FILTERS)}
              >
                {t("clearAllFilters")}
              </Button>
            </div>
          ) : filteredEmployees.length === 0 ? (
            <div
              data-testid="division-detail-employees-empty"
              className="space-y-3 py-6 text-center"
            >
              <p className="text-sm text-muted-foreground">
                {t("divisionNoEmployees")}
              </p>
              {canAddEmployee ? (
                <Button
                  variant="outline"
                  size="sm"
                  data-testid="division-detail-empty-add-employee"
                  onClick={() => setAddEmployeeOpen(true)}
                >
                  {t("addEmployee")}
                </Button>
              ) : null}
            </div>
          ) : (
            /* HRP-175: unified 7-column EmployeeList (Name → Position →
               Specialization → Grade → Division → Status → Hire Date)
               matches the positions drilldown so the layout is the same
               wherever a list of employees appears. */
            <div className="overflow-x-auto rounded-lg border">
              <EmployeeList
                employees={filteredEmployees}
                testIdPrefix="division-detail-employees-row"
                hrColumns={hrView}
              />
            </div>
          )}
        </CardContent>
      </Card>

      <Dialog open={editOpen} onOpenChange={setEditOpen}>
        <DialogContent data-testid="division-detail-modal-edit">
          <DialogHeader>
            <DialogTitle>{t("editDivision")}</DialogTitle>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>{t("name")}</Label>
              <Input
                data-testid="division-detail-modal-edit-input-name"
                value={editForm.name}
                onChange={(e) => setEditForm({ ...editForm, name: e.target.value })}
              />
            </div>
            <div className="space-y-2">
              <Label>{t("description")}</Label>
              <Textarea
                data-testid="division-detail-modal-edit-input-description"
                value={editForm.description}
                onChange={(e) =>
                  setEditForm({ ...editForm, description: e.target.value })
                }
                rows={2}
              />
            </div>
            <div className="space-y-2">
              <Label>{t("subjectArea")}</Label>
              <SubjectAreaSelect
                value={editForm.subject_area || null}
                onChange={(area) => {
                  setEditForm({ ...editForm, subject_area: area ?? "" });
                  setAreaAuto(false);
                }}
                noneLabel={t("subjectAreaNone")}
                testId="division-detail-modal-edit-select-subject-area"
              />
              <p className="text-xs text-muted-foreground">
                {t("subjectAreaHint")}
              </p>
            </div>
            <div className="space-y-2">
              <Label>{t("parentDivision")}</Label>
              <Select
                value={editForm.parent_id}
                // HRP-1281: a new parent brings its area, when it has one;
                // one without, and the saved parent, take back what the form
                // had put in the field.
                onValueChange={(val) => {
                  if (val === editForm.parent_id) return;
                  const area = areaAfterParentChange(
                    { value: editForm.subject_area, auto: areaAuto },
                    inheritedSubjectArea(flatDivisions, val),
                    division.subject_area ?? "",
                    val === (division.parent_id ?? ""),
                  );
                  setEditForm({ ...editForm, parent_id: val, subject_area: area.value });
                  setAreaAuto(area.auto);
                }}
              >
                <SelectTrigger
                  className="w-full"
                  data-testid="division-detail-modal-edit-select-parent"
                >
                  <SelectValue placeholder={t("noneTopLevel")}>
                    {(() => {
                      if (!editForm.parent_id) return undefined;
                      const d = flatDivisions.find((x) => x.id === editForm.parent_id);
                      return d ? `${"—".repeat(d.depth)} ${d.name}` : undefined;
                    })()}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {/* HRP-819: below the admin level a parent comes from the
                      caller's subtree - "top level" sits in nobody's, and
                      the API refuses both; the current parent stays listed. */}
                  {(isAdminLevel || !editForm.parent_id) && (
                    <SelectItem value="">{t("noneTopLevel")}</SelectItem>
                  )}
                  {flatDivisions
                    .filter(
                      (d) =>
                        d.id !== division.id &&
                        (isAdminLevel ||
                          scopeIds.has(d.id) ||
                          d.id === editForm.parent_id),
                    )
                    .map((d) => (
                      <SelectItem key={d.id} value={d.id}>
                        {"—".repeat(d.depth)} {d.name}
                      </SelectItem>
                    ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label>{t("manager")}</Label>
              <Select
                value={editForm.manager_id}
                // HRP-857: a seat an admin gave someone from elsewhere is the
                // admin's to change.
                disabled={seatFromElsewhere(editForm.manager_id)}
                onValueChange={(val) => setEditForm({ ...editForm, manager_id: val })}
              >
                <SelectTrigger
                  className="w-full"
                  data-testid="division-detail-modal-edit-select-manager"
                >
                  <SelectValue placeholder={t("none")}>
                    {employeeLabel(
                      editForm.manager_id,
                      allEmployees,
                      division.manager_name,
                      t("none"),
                    )}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="">{t("none")}</SelectItem>
                  {heads.map((emp) => (
                    <SelectItem key={emp.id} value={emp.id}>
                      {emp.user_name?.trim() || emp.user_email || "—"}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {seatFromElsewhere(editForm.manager_id) && (
                <p
                  className="text-xs text-muted-foreground"
                  data-testid="company-division-manager-from-elsewhere"
                >
                  {t("seatFromElsewhere")}
                </p>
              )}
            </div>
            <div className="space-y-2">
              <Label>{t("deputyManager")}</Label>
              <Select
                value={editForm.deputy_manager_id}
                // HRP-857: a seat an admin gave someone from elsewhere is the
                // admin's to change.
                disabled={seatFromElsewhere(editForm.deputy_manager_id)}
                onValueChange={(val) =>
                  setEditForm({ ...editForm, deputy_manager_id: val })
                }
              >
                <SelectTrigger
                  className="w-full"
                  data-testid="division-detail-modal-edit-select-deputy-manager"
                >
                  <SelectValue placeholder={t("none")}>
                    {employeeLabel(
                      editForm.deputy_manager_id,
                      allEmployees,
                      division.deputy_manager_name,
                      t("none"),
                    )}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="">{t("none")}</SelectItem>
                  {heads.map((emp) => (
                    <SelectItem key={emp.id} value={emp.id}>
                      {emp.user_name?.trim() || emp.user_email || "—"}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {seatFromElsewhere(editForm.deputy_manager_id) && (
                <p
                  className="text-xs text-muted-foreground"
                  data-testid="company-division-deputy-from-elsewhere"
                >
                  {t("seatFromElsewhere")}
                </p>
              )}
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditOpen(false)} disabled={saving}>
              {tc("cancel")}
            </Button>
            <Button
              data-testid="division-detail-modal-edit-btn-submit"
              onClick={saveDivision}
              disabled={saving}
            >
              {saving ? t("saving") : t("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={pendingDowngrade.length > 0}
        onOpenChange={(open) => {
          if (!open) advanceDowngrade();
        }}
      >
        <DialogContent
          className="sm:max-w-md"
          data-testid="division-detail-role-downgrade-dialog"
        >
          <DialogHeader>
            <DialogTitle>{t("downgradeTitle")}</DialogTitle>
          </DialogHeader>
          <div className="space-y-2 text-sm text-muted-foreground">
            <p>
              {pendingDowngrade[downgradeIndex]?.user_name
                ? t("downgradeBodyNamed", {
                    name: pendingDowngrade[downgradeIndex]!.user_name!,
                  })
                : t("downgradeBodyGeneric")}
            </p>
            <p>{t("downgradeQuestion")}</p>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={advanceDowngrade}
              disabled={downgrading}
              data-testid="division-detail-role-downgrade-keep"
            >
              {t("keepAsManager")}
            </Button>
            <Button
              onClick={confirmDowngrade}
              disabled={downgrading}
              data-testid="division-detail-role-downgrade-confirm"
            >
              {downgrading ? t("downgrading") : t("downgrade")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* HRP-174: contextual Add-employee modal lives here so the
          Employees block can open it from both the header button and
          the empty-state CTA. */}
      <AddEmployeeDialog
        open={addEmployeeOpen}
        onOpenChange={setAddEmployeeOpen}
        divisionId={division.id}
        divisionName={division.name}
        allEmployees={writableEmployees.map((e) => ({
          id: e.id,
          user_id: e.user_id,
          user_name: e.user_name,
          user_email: e.user_email,
          division_id: e.division_id,
          division_name: e.division_name,
        }))}
        positions={allPositions
          // HRP-829: below the admin level a seat of this division or a
          // workspace-wide one - another department's is refused.
          .filter((p) => isAdminLevel || !p.division_id || p.division_id === division.id)
          .map((p) => ({ id: p.id, title: p.title }))}
        onRefresh={async () => {
          await load();
        }}
      />
    </div>
  );
}
