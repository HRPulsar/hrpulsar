"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { Command } from "cmdk";
import { Check, ChevronsUpDown } from "lucide-react";
import { api } from "@/lib/api";
import type { Employee, EmployeeList } from "@/lib/types";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { cn } from "@/lib/utils";

const label = (e: Employee) =>
  e.user_name?.trim() || e.user_email || e.position_title;

interface Props {
  /** The whole employee, so one outside the listed page still has a name. */
  value: Employee | null;
  onValueChange: (employee: Employee) => void;
  placeholder: string;
  disabled?: boolean;
  "data-testid": string;
}

/** HRP-1409: one employee, found by the server by name, email or position.
 *  People on leave are on offer; the dismissed and the inactive cannot sign
 *  in, so they are not. */
export function EmployeeCombobox({
  value,
  onValueChange,
  placeholder,
  disabled,
  "data-testid": testId,
}: Props) {
  const tc = useTranslations("common");
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const text = search.trim();
  const [answer, setAnswer] = useState<(EmployeeList & { text: string; failed?: boolean }) | null>(
    null,
  );
  // Only the answer to what is typed: Enter must not pick from the last one.
  const current = answer?.text === text ? answer : null;
  const items = current?.items ?? [];
  const status = !current
    ? tc("loading")
    : current.failed
      ? tc("loadFailed")
      : !items.length
        ? tc("noResults")
        : current.total > items.length
          ? tc("employeesShownOfTotal", { shown: items.length, total: current.total })
          : null;

  useEffect(() => {
    if (!open) return;
    let stale = false;
    const params = new URLSearchParams([
      ["status", "active"],
      ["status", "on_leave"],
      ["limit", "50"],
    ]);
    if (text) params.set("q", text);
    const timer = setTimeout(
      () =>
        api
          .get<EmployeeList>(`/employees?${params}`)
          .catch(() => ({ items: [], total: 0, failed: true }))
          .then((found) => {
            if (!stale) setAnswer({ ...found, text });
          }),
      text ? 200 : 0,
    );
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [open, text]);

  function handleOpenChange(next: boolean) {
    if (next) {
      setSearch("");
      setAnswer(null);
    }
    setOpen(next);
  }

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <PopoverTrigger
        disabled={disabled}
        type="button"
        role="combobox"
        aria-expanded={open}
        aria-label={tc("employee")}
        data-testid={testId}
        className={cn(
          "flex h-8 w-full items-center justify-between rounded-lg border border-input bg-transparent px-2.5 py-2 text-sm transition-colors focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-input/30 dark:hover:bg-input/50",
          !value && "text-muted-foreground",
        )}
      >
        {/* w-0: a long name must not stretch the dialog around the field. */}
        <span className="w-0 flex-1 truncate text-left">
          {value ? label(value) : placeholder}
        </span>
        <ChevronsUpDown className="h-4 w-4 shrink-0 opacity-50" />
      </PopoverTrigger>

      <PopoverContent align="start" className="w-(--anchor-width)">
        <Command
          shouldFilter={false}
          label={tc("searchEmployeePlaceholder")}
          className="flex flex-col"
        >
          <div className="flex items-center border-b px-3">
            <Command.Input
              value={search}
              onValueChange={setSearch}
              maxLength={255}
              placeholder={tc("searchEmployeePlaceholder")}
              data-testid={`${testId}-search`}
              className="flex h-9 w-full bg-transparent text-sm text-ellipsis outline-none placeholder:text-muted-foreground"
            />
          </div>
          <Command.List label={tc("employee")} className="max-h-52 overflow-y-auto p-1">
            {items.map((e) => (
              <Command.Item
                key={e.id}
                value={e.id}
                onSelect={() => {
                  if (e.id !== value?.id) onValueChange(e);
                  setOpen(false);
                }}
                data-testid={`${testId}-option-${e.id}`}
                className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm aria-selected:bg-accent aria-selected:text-accent-foreground"
              >
                <Check
                  className={cn(
                    "h-4 w-4 shrink-0",
                    value?.id === e.id ? "opacity-100" : "opacity-0",
                  )}
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate">{label(e)}</span>
                  {e.position_title && e.position_title !== label(e) && (
                    <span className="block truncate text-xs opacity-70">
                      {e.position_title}
                    </span>
                  )}
                </span>
              </Command.Item>
            ))}
          </Command.List>
          {/* Stays mounted, outside the listbox: that is how a screen reader
              hears what the search came to while the focus is in the input. */}
          <div
            role="status"
            data-testid={`${testId}-status`}
            className={cn(
              "text-center text-xs text-muted-foreground",
              status && "px-2 py-3",
              status && items.length > 0 && "border-t",
            )}
          >
            {status}
          </div>
        </Command>
      </PopoverContent>
    </Popover>
  );
}
