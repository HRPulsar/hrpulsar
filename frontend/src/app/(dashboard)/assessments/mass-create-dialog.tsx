"use client";

import { useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { api } from "@/lib/api";
import type { AssessmentGroupDetail } from "@/lib/types";
import { EmployeeMultiPicker } from "@/components/employee-multi-picker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { DatePicker } from "@/components/ui/date-picker";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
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
import { toast } from "sonner";
import { ArrowLeft, ArrowRight, Users } from "lucide-react";
import { isPastDeadline, todayLocalISO } from "@/lib/deadline";
import { formatDate } from "@/lib/date-format";

// HRP-723: one hint under the select explains all three formats at once
// (``typesUsageHint``) — the reporter's wording, so no per-type text here.
const TYPE_OPTION_KEYS = [
  { value: "self", labelKey: "typeSelf" },
  { value: "180", labelKey: "type180" },
  { value: "360", labelKey: "type360" },
];

interface MassCreateDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: () => void;
}

export function MassCreateDialog({
  open,
  onOpenChange,
  onCreated,
}: MassCreateDialogProps) {
  const t = useTranslations("assessments");
  const tc = useTranslations("common");
  const [step, setStep] = useState(1);
  const [saving, setSaving] = useState(false);

  // Step 1: basic info
  const [title, setTitle] = useState("");
  const [typeCode, setTypeCode] = useState("360");
  const [endedAt, setEndedAt] = useState("");

  // Step 2: employee selection
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  const typeOptions = useMemo(
    () => TYPE_OPTION_KEYS.map(({ value, labelKey }) => ({
      value,
      label: t(labelKey),
    })),
    [t],
  );

  function reset() {
    setStep(1);
    setTitle("");
    setTypeCode("360");
    setEndedAt("");
    setSelectedIds(new Set());
  }

  function handleClose(val: boolean) {
    if (!val) reset();
    onOpenChange(val);
  }

  async function handleCreate() {
    if (isPastDeadline(endedAt)) {
      toast.error(t("errorDeadlineInPast"));
      return;
    }
    setSaving(true);
    try {
      // HRP-37: backend partial-create surfaces created_count vs
      // requested_count so we can render a `Created M of N` snackbar
      // when some employees were at the active-assessment cap. If
      // everyone was capped the API returns 409 and we land in catch.
      const result = await api.post<AssessmentGroupDetail>("/assessment-groups", {
        title,
        employee_ids: Array.from(selectedIds),
        type_code: typeCode,
        ended_at: endedAt || null,
      });
      const created = result.created_count ?? selectedIds.size;
      const requested = result.requested_count ?? selectedIds.size;
      const capped = result.skipped_capped_count ?? 0;
      if (capped > 0) {
        toast.success(
          t("massCreatedCapped", { created, requested, capped }),
        );
      } else {
        toast.success(t("massCreated", { count: created }));
      }
      handleClose(false);
      onCreated();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("errorCreateFailed"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="sm:max-w-2xl" data-testid="assessments-modal-mass-create">
        <DialogHeader>
          <DialogTitle>
            {step === 1 && t("massStep1Title")}
            {step === 2 && t("massStep2Title")}
            {step === 3 && t("massStep3Title")}
          </DialogTitle>
        </DialogHeader>

        {step === 1 && (
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>{t("fieldTitle")}</Label>
              <Input
                data-testid="assessments-mass-input-title"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={t("massTitlePlaceholder")}
                maxLength={100}
              />
            </div>
            <div className="space-y-2">
              <Label>{t("fieldType")}</Label>
              <Select value={typeCode} onValueChange={setTypeCode}>
                <SelectTrigger className="w-full" data-testid="assessments-mass-select-type">
                  <SelectValue>
                    {typeOptions.find((t) => t.value === typeCode)?.label ?? ""}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {typeOptions.map((t) => (
                    <SelectItem key={t.value} value={t.value}>
                      {t.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p
                className="text-xs text-muted-foreground"
                data-testid="assessments-mass-type-hint"
              >
                {t("typesUsageHint")}
              </p>
            </div>
            <div className="space-y-2">
              <Label>{t("fieldEndDate")}</Label>
              {/* HRP-335: shared DatePicker (HRP-152) instead of the
                  native date input. */}
              <DatePicker
                data-testid="assessments-mass-input-end-date"
                min={todayLocalISO()}
                value={endedAt}
                onChange={setEndedAt}
              />
              {isPastDeadline(endedAt) && (
                <p className="text-xs text-destructive">{t("errorDeadlineInPast")}</p>
              )}
            </div>
          </div>
        )}

        {/* Mounted through every step, so going back finds the filters and
            the search text as they were left. */}
        <div className={step === 2 ? "min-w-0" : "hidden"}>
          <EmployeeMultiPicker
            value={selectedIds}
            onChange={setSelectedIds}
            testIdPrefix="assessments-mass"
          />
        </div>

        {step === 3 && (
          <div className="space-y-3">
            <div className="rounded-md border p-4 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-sm text-muted-foreground">{t("fieldTitle")}</span>
                <span className="text-sm font-medium">{title || tc("untitled")}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-sm text-muted-foreground">{t("fieldType")}</span>
                <Badge variant="secondary">
                  {typeOptions.find((t) => t.value === typeCode)?.label}
                </Badge>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-sm text-muted-foreground">{t("fieldEmployees")}</span>
                <span className="text-sm font-medium flex items-center gap-1">
                  <Users className="h-3.5 w-3.5" />
                  {selectedIds.size}
                </span>
              </div>
              {endedAt && (
                <div className="flex items-center justify-between">
                  <span className="text-sm text-muted-foreground">{t("fieldEndDate")}</span>
                  <span className="text-sm">
                    {formatDate(endedAt)}
                  </span>
                </div>
              )}
            </div>
            <p className="text-xs text-muted-foreground">
              {t("massConfirmHint", { count: selectedIds.size })}
            </p>
          </div>
        )}

        <DialogFooter className="gap-2">
          {step > 1 && (
            <Button
              variant="outline"
              onClick={() => setStep(step - 1)}
              disabled={saving}
            >
              <ArrowLeft className="mr-1 h-4 w-4" />
              {t("back")}
            </Button>
          )}
          <div className="flex-1" />
          {step === 1 && (
            <Button data-testid="assessments-mass-btn-next-1" onClick={() => setStep(2)} disabled={!title.trim()}>
              {t("next")}
              <ArrowRight className="ml-1 h-4 w-4" />
            </Button>
          )}
          {step === 2 && (
            <Button
              data-testid="assessments-mass-btn-next-2"
              onClick={() => setStep(3)}
              disabled={selectedIds.size === 0}
            >
              {t("nextCount", { count: selectedIds.size })}
              <ArrowRight className="ml-1 h-4 w-4" />
            </Button>
          )}
          {step === 3 && (
            <Button data-testid="assessments-mass-btn-submit" onClick={handleCreate} disabled={saving}>
              {saving
                ? t("creating")
                : t("massCreateSubmit", { count: selectedIds.size })}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
