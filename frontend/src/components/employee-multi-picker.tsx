"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { usePermissions } from "@/hooks/use-permissions";
import { dictionaryItemLabel } from "@/lib/reference-labels";
import type {
  DictionaryItem,
  Division,
  EmployeeList,
  PositionList,
} from "@/lib/types";
import { PeopleSelectList, type PersonRow } from "@/components/people-select-list";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

const NOBODY: ReadonlySet<string> = new Set();
const ACTIVE = ["active"];

interface Option {
  id: string;
  label: string;
  depth?: number;
}

/** The tree as an indented list; with `scope`, only the divisions in it. */
function flattenDivisions(divisions: Division[], scope: Set<string> | null, depth = 0): Option[] {
  return divisions.flatMap((d) => {
    const own = !scope || scope.has(d.id);
    return [
      ...(own ? [{ id: d.id, label: d.name, depth }] : []),
      ...flattenDivisions(d.children ?? [], scope, own ? depth + 1 : depth),
    ];
  });
}

function FilterSelect({
  value,
  onChange,
  placeholder,
  allLabel,
  options,
  testId,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
  allLabel: string;
  options: Option[];
  testId: string;
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="w-full min-w-0" data-testid={testId}>
        <SelectValue placeholder={placeholder}>
          {value ? options.find((o) => o.id === value)?.label : undefined}
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="">{allLabel}</SelectItem>
        {options.map((o) => (
          <SelectItem key={o.id} value={o.id}>
            {"\u00a0\u00a0".repeat(o.depth ?? 0)}
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

interface Props {
  /** The picked employee ids. The caller owns them, so a pick outlives any
   *  change of the filters or the search text. */
  value: ReadonlySet<string>;
  /** `shown` is what the list had on screen: the names of the just picked. */
  onChange: (next: Set<string>, shown: PersonRow[]) => void;
  /** Employment statuses to offer. */
  statuses?: string[];
  /** Employees left out of the list altogether. */
  excludeIds?: ReadonlySet<string>;
  /** Employees shown greyed out, with `disabledNote` on the right. */
  disabledIds?: ReadonlySet<string>;
  disabledNote?: string;
  /** Shown instead of the list when `excludeIds` leaves nobody at all, as
   *  opposed to nobody matching the filters. */
  nobodyLeftLabel?: string;
  testIdPrefix: string;
}

/** HRP-1409: picking several employees - filters, search, select-all. One
 *  control for the mass assessment, a test's assignment and the 360
 *  participants. Filters and search live here and reset on unmount, i.e.
 *  when the dialog around it closes. */
export function EmployeeMultiPicker({
  value,
  onChange,
  statuses = ACTIVE,
  excludeIds = NOBODY,
  disabledIds = NOBODY,
  disabledNote,
  nobodyLeftLabel,
  testIdPrefix,
}: Props) {
  const t = useTranslations("exams");
  const tc = useTranslations("common");
  const tRef = useTranslations("reference");

  // `/employees` answers a division head with their own branch, so the other
  // divisions would always be empty. Whoever gets the company directory
  // instead keeps the whole tree: their scope is empty, the directory is not.
  const { isAdminLevel, canViewEmployeeRecords } = usePermissions();
  const scoped = canViewEmployeeRecords && !isAdminLevel;
  const [divisions, setDivisions] = useState<Option[]>([]);
  const [positions, setPositions] = useState<Option[]>([]);
  const [specializations, setSpecializations] = useState<DictionaryItem[]>([]);
  useEffect(() => {
    Promise.all([
      api.get<Division[]>("/divisions"),
      scoped ? api.get<{ id: string }[]>("/divisions/scope").catch(() => null) : null,
    ])
      .then(([tree, scope]) =>
        setDivisions(flattenDivisions(tree, scope && new Set(scope.map((d) => d.id)))),
      )
      .catch(() => {});
    api
      .get<PositionList>("/positions?limit=500&is_active=true")
      .then((r) => setPositions(r.items.map((p) => ({ id: p.id, label: p.title }))))
      .catch(() => {});
    api
      .get<DictionaryItem[]>("/dictionaries/specialization")
      .then(setSpecializations, () => {});
  }, [scoped]);

  const [division, setDivision] = useState("");
  const [position, setPosition] = useState("");
  const [specialization, setSpecialization] = useState("");
  const [search, setSearch] = useState("");
  const text = search.trim();
  const [settledText, setSettledText] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setSettledText(text), 300);
    return () => clearTimeout(timer);
  }, [text]);

  const params = new URLSearchParams();
  for (const status of statuses) params.append("status", status);
  params.set("limit", "500");
  if (division) params.set("division_id", division);
  if (position) params.set("position_id", position);
  if (specialization) params.set("specialization_id", specialization);
  const filterQuery = params.toString();

  // The filters whose cohort does not fit one response. Only then the text
  // goes to the server too, or nobody past row 500 could be found by it.
  const [crowd, setCrowd] = useState<{ query: string; total: number } | null>(null);
  const crowded = crowd?.query === filterQuery;
  if (crowded && settledText) params.set("q", settledText);
  const query = params.toString();

  // `text` is what the server searched the items by, "" when it did not.
  const [list, setList] = useState<(EmployeeList & { text: string }) | null>(null);
  const [answered, setAnswered] = useState<{ query: string; failed: boolean } | null>(null);
  const loading = answered?.query !== query || (crowded && settledText !== text);
  // The list on screen is then the previous one, of other filters.
  const failed = !loading && !!answered?.failed;

  useEffect(() => {
    // Filter changes can race: a superseded response must not land, or
    // select-all would act on the wrong cohort.
    let stale = false;
    const searchedBy = new URLSearchParams(query).get("q") ?? "";
    api
      .get<EmployeeList>(`/employees?${query}`)
      .then((data) => {
        if (stale) return;
        setList({ ...data, text: searchedBy });
        if (!searchedBy) {
          setCrowd(
            data.total > data.items.length ? { query: filterQuery, total: data.total } : null,
          );
        }
        setAnswered({ query, failed: false });
      })
      .catch((err) => {
        if (stale) return;
        toast.error(err instanceof Error ? err.message : t("errorLoadEmployees"));
        setAnswered({ query, failed: true });
      });
    return () => {
      stale = true;
    };
  }, [query, filterQuery, t]);

  const offered = (list?.items ?? []).filter((e) => !excludeIds.has(e.id));
  const words = text.toLowerCase().split(/\s+/);
  // Each word on its own, so "last name first name" finds a person too. The
  // server's match stands as it is.
  const visible =
    !text || list?.text === text
      ? offered
      : offered.filter((e) =>
          words.every((word) =>
            [e.user_name, e.user_email, e.position_title, e.division_name].some((v) =>
              v?.toLowerCase().includes(word),
            ),
          ),
        );
  const rows: PersonRow[] = visible.map((e) => ({
    id: e.id,
    name: e.user_name?.trim() || e.user_email || e.id.slice(0, 8),
    subtitle: [e.position_title, e.division_name].filter(Boolean).join(" · "),
    disabled: disabledIds.has(e.id),
    disabledNote,
  }));
  const selectable = rows.filter((row) => !row.disabled);
  const allSelected = selectable.length > 0 && selectable.every((e) => value.has(e.id));

  // The server does not match the text against divisions: "nobody" there is
  // not the last word, so the whole cohort is named as the total.
  const total =
    (list?.total || crowd?.total || 0) - ((list?.items.length ?? 0) - offered.length);
  const partial = crowded && !loading && !failed && total > visible.length;

  function toggle(id: string) {
    const next = new Set(value);
    if (!next.delete(id)) next.add(id);
    onChange(next, rows);
  }

  function toggleAll() {
    const next = new Set(value);
    for (const e of selectable) {
      if (allSelected) next.delete(e.id);
      else next.add(e.id);
    }
    onChange(next, rows);
  }

  const nobodyLeft =
    !!nobodyLeftLabel &&
    !!list &&
    !loading &&
    !failed &&
    !crowded &&
    !text &&
    !division &&
    !position &&
    !specialization &&
    offered.length === 0;

  return (
    <div className="min-w-0 space-y-3">
      <Input
        className="text-ellipsis"
        placeholder={t("employeeSearchPlaceholder")}
        aria-label={t("employeeSearchPlaceholder")}
        maxLength={255}
        autoComplete="off"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
        data-testid={`${testIdPrefix}-input-search`}
      />
      <div className="grid gap-2 sm:grid-cols-3">
        <FilterSelect
          value={division}
          onChange={setDivision}
          placeholder={t("filterDivision")}
          allLabel={t("allDivisions")}
          options={divisions}
          testId={`${testIdPrefix}-select-division`}
        />
        <FilterSelect
          value={position}
          onChange={setPosition}
          placeholder={t("filterPosition")}
          allLabel={t("allPositions")}
          options={positions}
          testId={`${testIdPrefix}-select-position`}
        />
        <FilterSelect
          value={specialization}
          onChange={setSpecialization}
          placeholder={t("filterSpecialization")}
          allLabel={t("allSpecializations")}
          options={specializations.map((s) => ({ id: s.id, label: dictionaryItemLabel(tRef, s) }))}
          testId={`${testIdPrefix}-select-specialization`}
        />
      </div>
      {nobodyLeft ? (
        <p
          className="rounded-md border p-4 text-center text-sm text-muted-foreground"
          data-testid={`${testIdPrefix}-select-empty`}
        >
          {nobodyLeftLabel}
        </p>
      ) : (
        <PeopleSelectList
          rows={rows}
          isSelected={(id) => value.has(id)}
          onToggle={toggle}
          wholeRow
          loading={loading}
          loadingLabel={tc("loading")}
          emptyLabel={failed ? tc("loadFailed") : t("noEmployeesMatch")}
          selectAll={{
            label: t("selectAll", { count: selectable.length }),
            checked: allSelected,
            disabled: loading || failed || selectable.length === 0,
            onToggle: toggleAll,
            testId: `${testIdPrefix}-checkbox-select-all`,
          }}
          testId={`${testIdPrefix}-select-employee`}
          rowTestId={(id) => `${testIdPrefix}-row-${id}`}
        />
      )}
      {partial && (
        <p className="text-xs text-muted-foreground" data-testid={`${testIdPrefix}-shown-count`}>
          {t("employeesShownOfTotal", { shown: visible.length, total })}
        </p>
      )}
      <p className="text-xs text-muted-foreground" data-testid={`${testIdPrefix}-selected-count`}>
        {t("selectedCount", { count: value.size })}
      </p>
    </div>
  );
}
