"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { EmployeeName } from "@/components/employees/employee-name";
import { api } from "@/lib/api";
import { flattenTree } from "@/lib/utils";
import { formatDate } from "@/lib/date-format";
import type {
  Division,
  Employee,
  EmployeeList,
  PendingRoleDowngrade,
  Tenant,
} from "@/lib/types";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { FieldError, FormErrorBanner } from "@/components/ui/form-error";
import { Hint } from "@/components/ui/hint";
import {
  EMPTY_FORM_ERROR,
  parseFormError,
  type FormErrorState,
} from "@/lib/form-errors";
import { CompanyTabs } from "@/components/company/company-tabs";
import { usePermissions } from "@/hooks/use-permissions";
import { useAuth } from "@/context/auth-context";
import { headCandidates } from "@/lib/division-heads";
import { SubjectAreaSelect } from "@/components/subject-area-select";
import {
  areaAfterParentChange,
  inheritedSubjectArea,
  type SubjectArea,
} from "@/lib/subject-areas";
import { toast } from "sonner";
import Link from "next/link";
import { MoreHorizontal, Pencil, Plus, Trash2, Upload } from "lucide-react";

function DivisionNode({
  division,
  depth = 0,
  canEdit,
  canDelete,
  onEdit,
  onDelete,
  onAddChild,
}: {
  division: Division;
  depth?: number;
  // HRP-622: every action in the menu is gated server-side, and a button
  // that would 403 is never rendered. HRP-819: a division head edits only
  // the subtree they manage; deleting is admin-only on the API.
  canEdit: (id: string) => boolean;
  canDelete: boolean;
  onEdit: (d: Division) => void;
  onDelete: (d: Division) => void;
  onAddChild: (parentId: string) => void;
}) {
  const t = useTranslations("company");
  const tc = useTranslations("common");
  return (
    <div data-testid={`company-division-${division.id}`}>
      <div
        className="flex items-center gap-2 rounded-md px-3 py-2 hover:bg-muted transition-colors"
        style={{ paddingLeft: `${depth * 24 + 12}px` }}
      >
        {division.children.length > 0 ? (
          <svg
            className="h-4 w-4 text-muted-foreground"
            fill="none"
            viewBox="0 0 24 24"
            strokeWidth={1.5}
            stroke="currentColor"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="m19.5 8.25-7.5 7.5-7.5-7.5"
            />
          </svg>
        ) : (
          <div className="w-4" />
        )}
        <svg
          className="h-4 w-4 text-muted-foreground"
          fill="none"
          viewBox="0 0 24 24"
          strokeWidth={1.5}
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M2.25 12.75V12A2.25 2.25 0 0 1 4.5 9.75h15A2.25 2.25 0 0 1 21.75 12v.75m-8.69-6.44-2.12-2.12a1.5 1.5 0 0 0-1.061-.44H4.5A2.25 2.25 0 0 0 2.25 6v12a2.25 2.25 0 0 0 2.25 2.25h15A2.25 2.25 0 0 0 21.75 18V9a2.25 2.25 0 0 0-2.25-2.25h-5.379a1.5 1.5 0 0 1-1.06-.44Z"
          />
        </svg>
        {/* HRP-942: the description sits under the name, the head and the
            headcount on the right, and the menu shows without a hover. */}
        <div className="min-w-0 flex-1">
          <Link href={`/company/divisions/${division.id}`} className="text-sm font-medium hover:text-primary hover:underline">
            {division.name}
          </Link>
          {division.description && (
            <p
              className="line-clamp-2 text-xs text-muted-foreground"
              data-testid={`company-division-${division.id}-description`}
            >
              {division.description}
            </p>
          )}
        </div>
        <div
          className="hidden max-w-64 shrink-0 text-right text-xs text-muted-foreground md:block"
          data-testid={`company-division-${division.id}-heads`}
        >
          {division.manager_name && (
            <p className="truncate">
              {t.rich("treeManager", {
                name: division.manager_name,
                link: (chunks) => (
                  <EmployeeName
                    employeeId={division.manager_id}
                    linkClassName="hover:text-foreground hover:underline"
                    testId={`company-division-${division.id}-manager`}
                  >
                    {chunks}
                  </EmployeeName>
                ),
              })}
            </p>
          )}
          {division.deputy_manager_name && (
            <p className="truncate">
              {t.rich("treeDeputy", {
                name: division.deputy_manager_name,
                link: (chunks) => (
                  <EmployeeName
                    employeeId={division.deputy_manager_id}
                    linkClassName="hover:text-foreground hover:underline"
                    testId={`company-division-${division.id}-deputy`}
                  >
                    {chunks}
                  </EmployeeName>
                ),
              })}
            </p>
          )}
        </div>
        <span
          className="shrink-0 whitespace-nowrap text-right text-xs text-muted-foreground"
          data-testid={`company-division-${division.id}-employee-count`}
        >
          {t("drilldownEmployeeCount", { count: division.employee_count ?? 0 })}
        </span>
        {canEdit(division.id) || canDelete ? (
          <DropdownMenu>
            <DropdownMenuTrigger data-testid={`company-division-${division.id}-actions`} render={<Button variant="ghost" size="icon-xs" />}>
              <MoreHorizontal className="h-4 w-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {canEdit(division.id) && (
                <>
                  <DropdownMenuItem data-testid={`company-division-${division.id}-btn-add-child`} onClick={() => onAddChild(division.id)}>
                    <Plus className="mr-2 h-4 w-4" />
                    {t("addChild")}
                  </DropdownMenuItem>
                  <DropdownMenuItem data-testid={`company-division-${division.id}-btn-edit`} onClick={() => onEdit(division)}>
                    <Pencil className="mr-2 h-4 w-4" />
                    {t("edit")}
                  </DropdownMenuItem>
                </>
              )}
              {canDelete && (
                <DropdownMenuItem
                  data-testid={`company-division-${division.id}-btn-delete`}
                  variant="destructive"
                  onClick={() => onDelete(division)}
                >
                  <Trash2 className="mr-2 h-4 w-4" />
                  {tc("delete")}
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        ) : (
          <span aria-hidden className="size-6 shrink-0" />
        )}
      </div>
      {division.children.map((child) => (
        <DivisionNode
          key={child.id}
          division={child}
          depth={depth + 1}
          canEdit={canEdit}
          canDelete={canDelete}
          onEdit={onEdit}
          onDelete={onDelete}
          onAddChild={onAddChild}
        />
      ))}
    </div>
  );
}

const emptyTenantForm = { name: "", slug: "" };
const emptyDivisionForm = {
  name: "",
  description: "",
  subject_area: "" as SubjectArea | "",
  parent_id: "",
  manager_id: "",
  deputy_manager_id: "",
};

// HRP-59: Base UI's <Select.Value> serializes the raw value (a UUID)
// when the children expression returns `undefined` AND no <SelectItem>
// in the registry matches the value yet — which happens whenever the
// employees list is still loading or has been trimmed by API
// pagination. Always returning a string keeps the trigger label
// readable; we fall back to the snapshot name from the division
// record when the picker hasn't materialized that row yet.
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

export default function CompanyPage() {
  const t = useTranslations("company");
  const tSections = useTranslations("sections");
  const tc = useTranslations("common");
  const [tenant, setTenant] = useState<Tenant | null>(null);
  const [divisions, setDivisions] = useState<Division[]>([]);
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [loading, setLoading] = useState(true);

  // Tenant edit
  const [tenantDialogOpen, setTenantDialogOpen] = useState(false);
  const [tenantForm, setTenantForm] = useState(emptyTenantForm);

  // Division create/edit
  const [divDialogOpen, setDivDialogOpen] = useState(false);
  const [divDialogMode, setDivDialogMode] = useState<"create" | "edit">("create");
  const [divError, setDivError] = useState<FormErrorState>(EMPTY_FORM_ERROR);
  const [tenantError, setTenantError] = useState<FormErrorState>(EMPTY_FORM_ERROR);
  const [divForm, setDivForm] = useState(emptyDivisionForm);
  const [editingDivId, setEditingDivId] = useState<string | null>(null);
  // HRP-1281: the area in the field was put there by the form, not picked.
  const [areaAuto, setAreaAuto] = useState(false);
  // Snapshot of the names attached to the division being edited; lets
  // the Manager/Deputy <Select> show a readable label even when the
  // picker list hasn't loaded the corresponding employee yet (HRP-59).
  const [editingDivManagerName, setEditingDivManagerName] = useState<string | null>(null);
  const [editingDivDeputyName, setEditingDivDeputyName] = useState<string | null>(null);

  // Delete
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deletingDiv, setDeletingDiv] = useState<Division | null>(null);

  // EMP3: pending role downgrade after manager unassignment
  const [pendingDowngrade, setPendingDowngrade] = useState<
    PendingRoleDowngrade[]
  >([]);
  const [downgradeIndex, setDowngradeIndex] = useState(0);
  const [downgrading, setDowngrading] = useState(false);

  const [saving, setSaving] = useState(false);

  const { canAssignRoles, canImport, canManageSection, isAdmin, isAdminLevel } = usePermissions();
  // HRP-819: the divisions the caller may write — everything for an
  // admin-level role, the managed subtree for anyone else. HRP-828: only at
  // `manage` on the section.
  const [editableIds, setEditableIds] = useState<Set<string>>(new Set());
  const managesChart = canManageSection("company");
  const canEditDivision = (id: string) =>
    managesChart && (isAdmin || editableIds.has(id));
  // A top-level division sits in nobody's subtree.
  const canAddRootDivision = managesChart && isAdminLevel;
  const { user } = useAuth();
  const heads = headCandidates(employees, {
    adminLevel: isAdminLevel,
    scopeIds: editableIds,
    userId: user?.id,
  });
  const seatFromElsewhere = (id: string) =>
    !isAdminLevel && Boolean(id) && !heads.some((e) => e.id === id);

  async function load() {
    const [tRes, dRes, empRes, scopeRes] = await Promise.allSettled([
      api.get<Tenant>("/company"),
      api.get<Division[]>("/divisions"),
      // ponytail: one page of people, as on the division page - a head past
      // the 500th reads as "from elsewhere"; page the list if a tenant grows.
      api.get<EmployeeList>("/employees?limit=500"),
      api.get<{ id: string }[]>("/divisions/scope"),
    ]);
    if (tRes.status === "fulfilled") setTenant(tRes.value);
    if (dRes.status === "fulfilled") setDivisions(dRes.value);
    if (scopeRes.status === "fulfilled")
      setEditableIds(new Set(scopeRes.value.map((d) => d.id)));
    if (empRes.status === "fulfilled") setEmployees(empRes.value.items);
    setLoading(false);
  }

  useEffect(() => {
    load();
  }, []);

  // Tenant
  function openEditTenant() {
    if (!tenant) return;
    setTenantForm({ name: tenant.name, slug: tenant.slug });
    setTenantError(EMPTY_FORM_ERROR);
    setTenantDialogOpen(true);
  }

  async function saveTenant() {
    setSaving(true);
    setTenantError(EMPTY_FORM_ERROR);
    try {
      await api.put("/company", tenantForm);
      toast.success(t("toastCompanyUpdated"));
      setTenantDialogOpen(false);
      await load();
    } catch (err) {
      setTenantError(parseFormError(err));
    } finally {
      setSaving(false);
    }
  }

  // Division create
  function openCreateDivision(parentId?: string) {
    // HRP-1281: a child starts under its parent's area; top level has none.
    const parentArea = inheritedSubjectArea(flatDivisions, parentId);
    setAreaAuto(parentArea !== null);
    setDivDialogMode("create");
    setDivForm({
      name: "",
      description: "",
      subject_area: parentArea ?? "",
      parent_id: parentId || "",
      manager_id: "",
      deputy_manager_id: "",
    });
    setEditingDivId(null);
    setEditingDivManagerName(null);
    setEditingDivDeputyName(null);
    setDivError(EMPTY_FORM_ERROR);
    setDivDialogOpen(true);
  }

  function openEditDivision(d: Division) {
    setAreaAuto(false);
    setDivDialogMode("edit");
    setDivForm({
      name: d.name,
      description: d.description || "",
      subject_area: d.subject_area ?? "",
      parent_id: d.parent_id || "",
      manager_id: d.manager_id || "",
      deputy_manager_id: d.deputy_manager_id || "",
    });
    setEditingDivId(d.id);
    setEditingDivManagerName(d.manager_name ?? null);
    setEditingDivDeputyName(d.deputy_manager_name ?? null);
    setDivError(EMPTY_FORM_ERROR);
    setDivDialogOpen(true);
  }

  async function saveDivision() {
    setSaving(true);
    setDivError(EMPTY_FORM_ERROR);
    try {
      const payload = {
        ...divForm,
        subject_area: divForm.subject_area || null,
        parent_id: divForm.parent_id || null,
        manager_id: divForm.manager_id || null,
        deputy_manager_id: divForm.deputy_manager_id || null,
      };
      let result: Division;
      if (divDialogMode === "create") {
        result = await api.post<Division>("/divisions", payload);
        toast.success(t("toastDivisionCreated"));
      } else {
        result = await api.put<Division>(`/divisions/${editingDivId}`, payload);
        toast.success(t("toastDivisionUpdated"));
      }
      setDivDialogOpen(false);
      const pending = result.pending_role_downgrade ?? [];
      // HRP-196: server auto-downgrades the previous manager — the FE
      // shows a toast and only falls through to the confirm dialog for
      // entries that were NOT yet auto-applied (legacy / explicit confirm).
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
      // HRP-829: the downgrade is PUT /employees/{id}/role - the admin
      // role's; anyone else leaves the role as it is (HRP-857).
      if (manual.length > 0 && canAssignRoles) {
        setPendingDowngrade(manual);
        setDowngradeIndex(0);
      }
      await load();
    } catch (err) {
      setDivError(parseFormError(err, ["name"]));
    } finally {
      setSaving(false);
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

  function advanceDowngrade() {
    if (downgradeIndex + 1 >= pendingDowngrade.length) {
      setPendingDowngrade([]);
      setDowngradeIndex(0);
    } else {
      setDowngradeIndex(downgradeIndex + 1);
    }
  }

  // Delete
  function openDeleteDivision(d: Division) {
    setDeletingDiv(d);
    setDeleteOpen(true);
  }

  async function confirmDelete() {
    if (!deletingDiv) return;
    setSaving(true);
    try {
      await api.delete(`/divisions/${deletingDiv.id}`);
      toast.success(t("toastDivisionDeleted"));
      setDeleteOpen(false);
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("toastDeleteFailed"));
    } finally {
      setSaving(false);
    }
  }

  const flatDivisions = flattenTree(divisions);

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12 text-muted-foreground">
        {tc("loading")}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <div className="flex items-center gap-2">
            <h1 className="text-2xl font-semibold tracking-tight">{t("title")}</h1>
            <Hint
              text={tSections("company.hint")}
              data-testid="company-hint-title"
            />
          </div>
          <p className="text-sm text-muted-foreground">{t("subtitle")}</p>
        </div>
        {canImport && (
          <Button data-testid="company-btn-import" variant="outline" size="sm" render={<Link href="/settings/import" />}>
            <Upload className="mr-1 h-4 w-4" />
            {t("import")}
          </Button>
        )}
      </div>

      <CompanyTabs />

      {tenant && (
        <Card data-testid="company-card-info">
          <CardHeader className="flex-row items-center justify-between">
            <CardTitle data-testid="company-name">{tenant.name}</CardTitle>
            {isAdmin && (
              <Button data-testid="company-btn-edit" variant="ghost" size="icon-sm" onClick={openEditTenant}>
                <Pencil className="h-4 w-4" />
              </Button>
            )}
          </CardHeader>
          <CardContent className="text-sm text-muted-foreground">
            <p>{t("slugLabel", { slug: tenant.slug })}</p>
            <p>{t("createdLabel", { date: formatDate(tenant.created_at) })}</p>
          </CardContent>
        </Card>
      )}

      <Card data-testid="company-divisions-card">
        <CardHeader className="flex-row items-center justify-between">
          <CardTitle className="text-base">{t("divisions")}</CardTitle>
          {canAddRootDivision && (
            <Button data-testid="company-divisions-btn-add" size="sm" onClick={() => openCreateDivision()}>
              <Plus className="mr-1 h-4 w-4" />
              {t("addDivision")}
            </Button>
          )}
        </CardHeader>
        <CardContent>
          {divisions.length === 0 ? (
            <p className="py-4 text-center text-sm text-muted-foreground">
              {t("noDivisions")}
            </p>
          ) : (
            <div data-testid="company-divisions-tree" className="-mx-3">
              {divisions.map((div) => (
                <DivisionNode
                  key={div.id}
                  division={div}
                  canEdit={canEditDivision}
                  canDelete={isAdmin}
                  onEdit={openEditDivision}
                  onDelete={openDeleteDivision}
                  onAddChild={(parentId) => openCreateDivision(parentId)}
                />
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Tenant edit dialog */}
      <Dialog open={tenantDialogOpen} onOpenChange={setTenantDialogOpen}>
        <DialogContent data-testid="company-modal-edit">
          <DialogHeader>
            <DialogTitle>{t("editCompany")}</DialogTitle>
          </DialogHeader>
          <FormErrorBanner
            message={tenantError.message}
            testId="company-modal-edit-error"
          />
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>{t("name")}</Label>
              <Input
                data-testid="company-modal-edit-input-name"
                value={tenantForm.name}
                onChange={(e) =>
                  setTenantForm({ ...tenantForm, name: e.target.value })
                }
              />
            </div>
            <div className="space-y-2">
              <Label>{t("slug")}</Label>
              <Input
                data-testid="company-modal-edit-input-slug"
                value={tenantForm.slug}
                onChange={(e) =>
                  setTenantForm({ ...tenantForm, slug: e.target.value })
                }
              />
            </div>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setTenantDialogOpen(false)}
              disabled={saving}
            >
              {tc("cancel")}
            </Button>
            <Button data-testid="company-modal-edit-btn-submit" onClick={saveTenant} disabled={saving}>
              {saving ? t("saving") : t("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Division create/edit dialog */}
      <Dialog open={divDialogOpen} onOpenChange={setDivDialogOpen}>
        <DialogContent data-testid="company-modal-division">
          <DialogHeader>
            <DialogTitle>
              {divDialogMode === "create"
                ? t("addDivision")
                : t("editDivision")}
            </DialogTitle>
          </DialogHeader>
          <FormErrorBanner
            message={divError.message}
            testId="company-modal-division-error"
          />
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>{t("name")}</Label>
              <Input
                data-testid="company-modal-division-input-name"
                value={divForm.name}
                onChange={(e) =>
                  setDivForm({ ...divForm, name: e.target.value })
                }
              />
              <FieldError
                message={divError.fields.name}
                testId="company-modal-division-error-name"
              />
            </div>
            <div className="space-y-2">
              <Label>{t("description")}</Label>
              <Textarea
                data-testid="company-modal-division-input-description"
                value={divForm.description}
                onChange={(e) =>
                  setDivForm({ ...divForm, description: e.target.value })
                }
                rows={2}
              />
            </div>
            <div className="space-y-2">
              <Label>{t("subjectArea")}</Label>
              <SubjectAreaSelect
                value={divForm.subject_area || null}
                onChange={(area) => {
                  setDivForm({ ...divForm, subject_area: area ?? "" });
                  setAreaAuto(false);
                }}
                noneLabel={t("subjectAreaNone")}
                testId="company-modal-division-select-subject-area"
              />
              <p className="text-xs text-muted-foreground">
                {t("subjectAreaHint")}
              </p>
            </div>
            <div className="space-y-2">
              <Label>{t("parentDivision")}</Label>
              <Select
                value={divForm.parent_id}
                // HRP-1281: a new parent brings its area, when it has one;
                // one without takes back what the form had put in the field.
                onValueChange={(val) => {
                  if (val === divForm.parent_id) return;
                  // Undefined in the create window: nothing is saved yet.
                  const saved = flatDivisions.find((d) => d.id === editingDivId);
                  const area = areaAfterParentChange(
                    { value: divForm.subject_area, auto: areaAuto },
                    inheritedSubjectArea(flatDivisions, val),
                    saved?.subject_area ?? "",
                    Boolean(saved) && val === (saved?.parent_id ?? ""),
                  );
                  setDivForm({ ...divForm, parent_id: val, subject_area: area.value });
                  setAreaAuto(area.auto);
                }}
              >
                <SelectTrigger className="w-full" data-testid="company-modal-division-select-parent">
                  <SelectValue placeholder={t("noneTopLevel")}>
                    {(() => { if (!divForm.parent_id) return undefined; const d = flatDivisions.find((d) => d.id === divForm.parent_id); return d ? `${"—".repeat(d.depth)} ${d.name}` : undefined; })()}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {/* HRP-819: below the admin level a parent comes from the
                      caller's subtree - "top level" sits in nobody's, and
                      the API refuses both; the current parent stays listed. */}
                  {(isAdminLevel || !divForm.parent_id) && (
                    <SelectItem value="">{t("noneTopLevel")}</SelectItem>
                  )}
                  {flatDivisions
                    .filter(
                      (d) =>
                        d.id !== editingDivId &&
                        (isAdminLevel ||
                          editableIds.has(d.id) ||
                          d.id === divForm.parent_id),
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
                value={divForm.manager_id}
                // HRP-857: a seat an admin gave someone from elsewhere is the
                // admin's to change.
                disabled={seatFromElsewhere(divForm.manager_id)}
                onValueChange={(val) =>
                  setDivForm({ ...divForm, manager_id: val })
                }
              >
                <SelectTrigger className="w-full" data-testid="company-modal-division-select-manager">
                  <SelectValue placeholder={t("none")}>
                    {employeeLabel(divForm.manager_id, employees, editingDivManagerName, t("none"))}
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
              {seatFromElsewhere(divForm.manager_id) && (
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
                value={divForm.deputy_manager_id}
                // HRP-857: a seat an admin gave someone from elsewhere is the
                // admin's to change.
                disabled={seatFromElsewhere(divForm.deputy_manager_id)}
                onValueChange={(val) =>
                  setDivForm({ ...divForm, deputy_manager_id: val })
                }
              >
                <SelectTrigger className="w-full" data-testid="company-modal-division-select-deputy-manager">
                  <SelectValue placeholder={t("none")}>
                    {employeeLabel(divForm.deputy_manager_id, employees, editingDivDeputyName, t("none"))}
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
              {seatFromElsewhere(divForm.deputy_manager_id) && (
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
            <Button
              variant="outline"
              onClick={() => setDivDialogOpen(false)}
              disabled={saving}
            >
              {tc("cancel")}
            </Button>
            <Button data-testid="company-modal-division-btn-submit" onClick={saveDivision} disabled={saving}>
              {saving
                ? t("saving")
                : divDialogMode === "create"
                  ? t("create")
                  : t("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete confirmation */}
      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={t("deleteDivision")}
        description={t("deleteDivisionConfirm", {
          name: deletingDiv?.name ?? "",
        })}
        onConfirm={confirmDelete}
        loading={saving}
      />

      {/* EMP3: role downgrade confirmation after manager unassignment */}
      <Dialog
        open={pendingDowngrade.length > 0}
        onOpenChange={(open) => {
          if (!open) advanceDowngrade();
        }}
      >
        <DialogContent
          className="sm:max-w-md"
          data-testid="role-downgrade-dialog"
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
              data-testid="role-downgrade-keep"
            >
              {t("keepManager")}
            </Button>
            <Button
              onClick={confirmDowngrade}
              disabled={downgrading}
              data-testid="role-downgrade-confirm"
            >
              {downgrading ? t("downgrading") : t("downgrade")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
