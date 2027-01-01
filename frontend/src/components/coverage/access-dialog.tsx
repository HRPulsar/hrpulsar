"use client";

// HRP-810: who reads a process besides the section's managers. The owner
// and the managers set the visibility and the rules; only a manager hands
// the process to another owner. Every change lands in the history.
// HRP-1361: the bot-skill page opens the same dialog over its own calls.

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { X } from "lucide-react";

import { PeopleSelectList } from "@/components/people-select-list";
import { PositionCombobox } from "@/components/position-combobox";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmployeeSummaryLine } from "@/components/employee/employee-summary-line";
import {
  Dialog,
  DialogContent,
  DialogDescription,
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
import { useUnsavedChangesGuard } from "@/hooks/use-unsaved-changes-guard";
import { errorText } from "@/lib/api";
import type { SkillAccessRule, SkillRuleRoleCode } from "@/lib/api/bot-skills";
import {
  type AccessLogEntry,
  type AccessRule,
  type ContainerOwner,
  type ProcessPerson,
  RULE_ROLE_CODES,
  type Visibility,
  workApi,
} from "@/lib/api/work";
import { formatDateTime } from "@/lib/date-format";
import { SYSTEM_ROLE_KEYS } from "@/lib/user-role-label";

type RuleKind = "role" | "position" | "employee";
const KINDS: RuleKind[] = ["role", "position", "employee"];
const KIND_KEY: Record<RuleKind, string> = {
  role: "accessKindRole",
  position: "accessKindPosition",
  employee: "accessKindEmployee",
};
const VISIBILITIES: Visibility[] = ["company", "restricted"];
const VISIBILITY_KEY: Record<Visibility, string> = {
  company: "accessVisibilityCompany",
  restricted: "accessVisibilityRestricted",
};

interface AccessData {
  visibility: Visibility;
  owner: ContainerOwner | null;
  rules: SkillAccessRule[];
  /** Absent where no history is kept: the section is absent too. */
  history?: AccessLogEntry[];
}

/** Whose access the dialog edits. The default is a Coverage process. */
export interface AccessSource {
  getAccess(id: string): Promise<AccessData>;
  setAccess(
    id: string,
    body: { visibility: Visibility; rules: SkillAccessRule[] },
  ): Promise<unknown>;
  listPeople(id: string): Promise<ProcessPerson[]>;
  changeOwner(id: string, userId: string): Promise<unknown>;
  roleCodes: SkillRuleRoleCode[];
}

const PROCESS_ACCESS: AccessSource = {
  getAccess: (id) => workApi.getAccess(id),
  // Its rules carry the codes of `roleCodes` below, and nothing else.
  setAccess: (id, body) => workApi.setAccess(id, { ...body, rules: body.rules as AccessRule[] }),
  listPeople: (id) => workApi.listPeople(id),
  changeOwner: (id, userId) => workApi.updateContainer(id, { owner_id: userId }),
  roleCodes: RULE_ROLE_CODES,
};

/** What the dialog says; the default speaks of a process. */
export interface AccessTexts {
  title: string;
  description: string;
  rules: string;
  /** Below the visibility while the whole company is chosen. */
  companyNote?: string;
  /** Below the rules while they decide and one names the role everybody
   * has. */
  everyoneNote?: string;
  /** Below everything, whatever is chosen. */
  note?: string;
}

function ruleKey(rule: SkillAccessRule): string {
  if (rule.role_code) return `role-${rule.role_code}`;
  if (rule.position_id) return `position-${rule.position_id}`;
  return `employee-${rule.employee_id}`;
}

export function AccessDialog({
  containerId,
  canChangeOwner,
  onClose,
  onOwnerChanged,
  source = PROCESS_ACCESS,
  texts,
  testIdPrefix = "coverage-access",
}: {
  /** The process, or whatever `source` keeps the access of. */
  containerId: string;
  canChangeOwner: boolean;
  onClose: () => void;
  onOwnerChanged: () => void;
  /** Must be stable between renders: a new one is asked again. */
  source?: AccessSource;
  texts?: AccessTexts;
  testIdPrefix?: string;
}) {
  const t = useTranslations("coverage");
  const tc = useTranslations("common");
  const tRole = useTranslations("sidebar");
  const [data, setData] = useState<AccessData | null>(null);
  const [failed, setFailed] = useState(false);
  const [visibility, setVisibility] = useState<Visibility>("restricted");
  const [rules, setRules] = useState<SkillAccessRule[]>([]);
  const [kind, setKind] = useState<RuleKind>("role");
  const [people, setPeople] = useState<ProcessPerson[] | null>(null);
  // HRP-728: a failed people call is an error with a retry, not the "no
  // match" empty state - the `people !== null` guard below would otherwise
  // never let the effect run again.
  const [peopleFailed, setPeopleFailed] = useState(false);
  // One box per picker: typing in the owner search used to filter the rule
  // picker as well, and the other way round.
  const [ownerSearch, setOwnerSearch] = useState("");
  const [ruleSearch, setRuleSearch] = useState("");
  const [pickOwner, setPickOwner] = useState(false);
  const [saving, setSaving] = useState(false);
  // Remounts the position picker after each add: it keeps the last pick.
  const [positionPickerKey, setPositionPickerKey] = useState(0);

  function apply(next: AccessData) {
    setData(next);
    setVisibility(next.visibility);
    setRules(next.rules);
  }

  useEffect(() => {
    let cancelled = false;
    source
      .getAccess(containerId)
      .then((next) => !cancelled && apply(next))
      .catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
    };
  }, [source, containerId]);

  // The employee list is loaded once, and only when a picker needs it.
  const needPeople = kind === "employee" || pickOwner;
  useEffect(() => {
    if (!needPeople || people !== null || peopleFailed) return;
    let cancelled = false;
    // The process's own list: the directory is scoped for a division head.
    source
      .listPeople(containerId)
      .then((res) => !cancelled && setPeople(res))
      .catch(() => !cancelled && setPeopleFailed(true));
    return () => {
      cancelled = true;
    };
  }, [needPeople, people, peopleFailed, source, containerId]);

  const rowsFor = useCallback(
    (query: string, onlyAssignable: boolean) => {
      const q = query.trim().toLowerCase();
      return (people ?? [])
        .filter((p) => !onlyAssignable || p.assignable)
        .filter(
          (p) =>
            !q ||
            [p.name, p.email, p.position_title].some((v) => v?.toLowerCase().includes(q)),
        )
        .map((p) => ({
          id: p.employee_id,
          name: p.name || p.email || p.employee_id,
          subtitle: p.position_title ?? p.email,
        }));
    },
    [people],
  );

  // Nothing is unsaved before the stored access is there to compare with; a
  // rule taken off and put back is the same rule.
  const keysOf = (list: SkillAccessRule[]) => list.map(ruleKey).sort().join();
  useUnsavedChangesGuard(
    data !== null && (visibility !== data.visibility || keysOf(rules) !== keysOf(data.rules)),
  );

  function roleLabel(code: string): string {
    const key = SYSTEM_ROLE_KEYS[code];
    return key ? tRole(key) : code;
  }

  function ruleLabel(rule: SkillAccessRule): string {
    if (rule.role_code) return roleLabel(rule.role_code);
    // A person with no name on record still has to be readable - and
    // removable - so the chip falls back to what identifies them.
    return rule.label || rule.employee_id || rule.position_id || "";
  }

  function add(rule: SkillAccessRule) {
    setRules((prev) => (prev.some((r) => ruleKey(r) === ruleKey(rule)) ? prev : [...prev, rule]));
  }

  async function save() {
    setSaving(true);
    try {
      await source.setAccess(containerId, {
        visibility,
        rules: rules.map(({ role_code, position_id, employee_id }) => ({
          role_code,
          position_id,
          employee_id,
        })),
      });
      toast.success(t("accessSaved"));
      // HRP-810 REDO: a saved dialog is done - it closes like any other form.
      onClose();
    } catch (err) {
      toast.error(errorText(err, t("saveFailed")));
      setSaving(false);
    }
  }

  async function changeOwner(employeeId: string) {
    const person = people?.find((p) => p.employee_id === employeeId);
    if (!person) return;
    setSaving(true);
    try {
      await source.changeOwner(containerId, person.user_id);
      // Owner and history only: visibility and rules may hold unsaved edits.
      setData(await source.getAccess(containerId));
      setPickOwner(false);
      onOwnerChanged();
    } catch (err) {
      toast.error(errorText(err, t("saveFailed")));
    } finally {
      setSaving(false);
    }
  }

  function logLine(entry: AccessLogEntry): string {
    const payload = entry.payload ?? {};
    const to = payload.to === "company" || payload.to === "restricted" ? payload.to : null;
    const ownerName = (name: string | null | undefined) => name || t("accessOwnerNone");
    return t(`accessLog_${entry.action}`, {
      actor: entry.actor_name ?? t("accessSomeone"),
      to: entry.action === "owner_changed" ? ownerName(payload.to_name) : to ? t(VISIBILITY_KEY[to]) : "",
      from: ownerName(payload.from_name),
      label: payload.role_code ? roleLabel(payload.role_code) : (payload.label ?? ""),
    });
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !saving && onClose()}>
      <DialogContent className="sm:max-w-xl" data-testid={`${testIdPrefix}-dialog`}>
        <DialogHeader>
          <DialogTitle>{texts?.title ?? t("accessTitle")}</DialogTitle>
          <DialogDescription>{texts?.description ?? t("accessText")}</DialogDescription>
        </DialogHeader>

        {failed ? (
          <p className="text-sm text-destructive">{tc("loadFailed")}</p>
        ) : !data ? (
          <p className="text-sm text-muted-foreground">{tc("loading")}</p>
        ) : (
          // While a change is on its way there is nothing to edit: the window
          // closes on the answer, and what was edited meanwhile with it.
          <fieldset disabled={saving} className="min-w-0 space-y-5">
            {peopleFailed && (
              <div className="flex flex-wrap items-center gap-2 text-sm text-destructive">
                <span>{tc("loadFailed")}</span>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setPeopleFailed(false)}
                  data-testid={`${testIdPrefix}-people-retry`}
                >
                  {tc("tryAgain")}
                </Button>
              </div>
            )}
            <section className="space-y-2">
              <Label>{t("accessOwner")}</Label>
              <div className="flex flex-wrap items-center gap-2" data-testid={`${testIdPrefix}-owner`}>
                {/* HRP-810 REDO: the owner like any employee - name, position
                    under it, status chip when they are not active. */}
                {data.owner ? (
                  <EmployeeSummaryLine
                    employeeId={data.owner.employee_id}
                    employee={{
                      user_name: data.owner.name,
                      position_title: data.owner.position_title,
                      status: data.owner.status,
                    }}
                    data-testid={`${testIdPrefix}-owner-summary`}
                  />
                ) : (
                  <span>{t("accessOwnerNone")}</span>
                )}
                {canChangeOwner && (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setPickOwner((v) => !v)}
                    data-testid={`${testIdPrefix}-btn-owner`}
                  >
                    {t("accessOwnerChange")}
                  </Button>
                )}
              </div>
              {pickOwner && (
                <>
                <Input
                  value={ownerSearch}
                  onChange={(e) => setOwnerSearch(e.target.value)}
                  placeholder={t("assignSearchPlaceholder")}
                  data-testid={`${testIdPrefix}-owner-search`}
                />
                <PeopleSelectList
                  // Only people at work can own a process, the same rule
                  // the executor picker follows.
                  rows={rowsFor(ownerSearch, true).map((row) => ({ ...row, disabled: saving }))}
                  isSelected={() => false}
                  onToggle={(id) => void changeOwner(id)}
                  loading={people === null && !peopleFailed}
                  loadingLabel={tc("loading")}
                  emptyLabel={peopleFailed ? tc("loadFailed") : t("assignNoMatch")}
                  className="max-h-56"
                  testId={`${testIdPrefix}-owner-list`}
                  rowTestId={(id) => `${testIdPrefix}-owner-option-${id}`}
                />
                </>
              )}
            </section>

            <section className="space-y-2">
              <Label>{t("accessVisibility")}</Label>
              <div className="flex gap-1" role="group" aria-label={t("accessVisibility")}>
                {VISIBILITIES.map((v) => (
                  <Button
                    key={v}
                    size="sm"
                    variant={visibility === v ? "default" : "outline"}
                    onClick={() => setVisibility(v)}
                    data-testid={`${testIdPrefix}-visibility-${v}`}
                  >
                    {t(VISIBILITY_KEY[v])}
                  </Button>
                ))}
              </div>
              {visibility === "company" && texts?.companyNote && (
                <p
                  className="text-sm text-muted-foreground"
                  data-testid={`${testIdPrefix}-note-company`}
                >
                  {texts.companyNote}
                </p>
              )}
              {/* HRP-1363: a skill takes the process's access when it is made
                  and does not follow it later. */}
              {visibility === "restricted" && !texts && (
                <p
                  className="text-sm text-muted-foreground"
                  data-testid={`${testIdPrefix}-note-bot-skills`}
                >
                  {t("accessBotSkillsNote")}
                </p>
              )}
            </section>

            <section className="space-y-2">
              <Label>{texts?.rules ?? t("accessRules")}</Label>
              {rules.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("accessRulesEmpty")}</p>
              ) : (
                <ul className="flex flex-wrap gap-2" data-testid={`${testIdPrefix}-rules`}>
                  {rules.map((rule) => (
                    <li key={ruleKey(rule)}>
                      <Badge
                        variant="secondary"
                        className="gap-1"
                        data-testid={`${testIdPrefix}-rule-${ruleKey(rule)}`}
                      >
                        {ruleLabel(rule)}
                        <button
                          type="button"
                          aria-label={t("accessRemoveRule")}
                          onClick={() =>
                            setRules((prev) => prev.filter((r) => ruleKey(r) !== ruleKey(rule)))
                          }
                          data-testid={`${testIdPrefix}-rule-remove-${ruleKey(rule)}`}
                        >
                          <X className="size-3" />
                        </button>
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
              {visibility === "restricted" &&
                texts?.everyoneNote &&
                rules.some((r) => r.role_code === "employee") && (
                  <p
                    className="text-sm text-muted-foreground"
                    data-testid={`${testIdPrefix}-note-everyone`}
                  >
                    {texts.everyoneNote}
                  </p>
                )}
              <div className="flex flex-wrap items-center gap-2">
                <Select value={kind} onValueChange={(v) => setKind((v as RuleKind) || "role")}>
                  <SelectTrigger className="w-40" data-testid={`${testIdPrefix}-add-kind`}>
                    <SelectValue>{t(KIND_KEY[kind])}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {KINDS.map((k) => (
                      <SelectItem key={k} value={k} data-testid={`${testIdPrefix}-add-kind-${k}`}>
                        {t(KIND_KEY[k])}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {kind === "role" && (
                  <Select
                    value=""
                    onValueChange={(code) =>
                      code &&
                      add({ role_code: code as SkillRuleRoleCode, position_id: null, employee_id: null })
                    }
                  >
                    <SelectTrigger className="w-48" data-testid={`${testIdPrefix}-add-role`}>
                      <SelectValue placeholder={t("accessAddKind")} />
                    </SelectTrigger>
                    <SelectContent>
                      {source.roleCodes.map((code) => (
                        <SelectItem key={code} value={code} data-testid={`${testIdPrefix}-add-role-${code}`}>
                          {roleLabel(code)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                )}
                {kind === "position" && (
                  <PositionCombobox
                    key={positionPickerKey}
                    value={null}
                    allowCreate={false}
                    onValueChange={(id, title) => {
                      if (!id) return;
                      add({ role_code: null, position_id: id, employee_id: null, label: title });
                      setPositionPickerKey((k) => k + 1);
                    }}
                    data-testid={`${testIdPrefix}-add-position`}
                  />
                )}
              </div>
              {kind === "employee" && (
                <>
                  <Input
                    value={ruleSearch}
                    onChange={(e) => setRuleSearch(e.target.value)}
                    placeholder={t("assignSearchPlaceholder")}
                    data-testid={`${testIdPrefix}-add-employee-search`}
                  />
                  <PeopleSelectList
                    // Reading is not doing: someone who has left can still
                    // be named in a rule.
                    rows={rowsFor(ruleSearch, false)}
                    isSelected={(id) => rules.some((r) => r.employee_id === id)}
                    onToggle={(id) => {
                      // A checked box unchecks: the same rule the chip's X
                      // drops. Role and position rules have no employee_id.
                      if (rules.some((r) => r.employee_id === id)) {
                        setRules((prev) => prev.filter((r) => r.employee_id !== id));
                        return;
                      }
                      const person = people?.find((p) => p.employee_id === id);
                      add({
                        role_code: null,
                        position_id: null,
                        employee_id: id,
                        label: person?.name || person?.email || null,
                      });
                    }}
                    loading={people === null && !peopleFailed}
                    loadingLabel={tc("loading")}
                    emptyLabel={peopleFailed ? tc("loadFailed") : t("assignNoMatch")}
                    className="max-h-56"
                    testId={`${testIdPrefix}-add-employee`}
                    rowTestId={(id) => `${testIdPrefix}-add-employee-option-${id}`}
                  />
                </>
              )}
            </section>

            {data.history && (
              <section className="space-y-1" data-testid={`${testIdPrefix}-history`}>
                <Label>{t("accessHistory")}</Label>
                {data.history.length === 0 ? (
                  <p className="text-sm text-muted-foreground">{t("accessHistoryEmpty")}</p>
                ) : (
                  <ul className="max-h-40 space-y-1 overflow-y-auto text-sm">
                    {data.history.map((entry, i) => (
                      <li key={`${entry.created_at}-${i}`} className="flex justify-between gap-3">
                        <span>{logLine(entry)}</span>
                        <span className="shrink-0 text-muted-foreground">
                          {formatDateTime(entry.created_at)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            )}
            {texts?.note && (
              <p className="text-sm text-muted-foreground" data-testid={`${testIdPrefix}-note`}>
                {texts.note}
              </p>
            )}
          </fieldset>
        )}

        <DialogFooter>
          <Button variant="outline" disabled={saving} onClick={onClose} data-testid={`${testIdPrefix}-btn-cancel`}>
            {t("cancel")}
          </Button>
          <Button
            disabled={!data || saving}
            onClick={() => void save()}
            data-testid={`${testIdPrefix}-btn-save`}
          >
            {t("accessSave")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
