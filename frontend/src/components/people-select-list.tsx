"use client";

import { useState } from "react";
import { Checkbox } from "@/components/ui/checkbox";

/** One selectable person. `disabled` rows render greyed out with a note
 *  (Exams uses it for employees already assigned to the test). */
export interface PersonRow {
  id: string;
  name: string;
  subtitle?: string | null;
  disabled?: boolean;
  disabledNote?: string;
  /** A short note on the right of the row (a match percent). */
  aside?: string | null;
  /** What the note stands for, on hover (HRP-913: the parts of a load). */
  asideTitle?: string;
}

interface Props {
  rows: PersonRow[];
  isSelected?: (id: string) => boolean;
  /** Without it the list is read-only: no checkboxes, nothing dimmed
   *  (HRP-913: the candidates of a step, as a reader sees them). */
  onToggle?: (id: string) => void;
  loading?: boolean;
  loadingLabel: string;
  emptyLabel: string;
  /** Header row with a "select all" checkbox — omit for a plain list. */
  selectAll?: {
    label: string;
    checked: boolean;
    disabled?: boolean;
    onToggle: () => void;
    testId?: string;
  };
  /** A click anywhere on a row picks it, not on its checkbox alone, and the
   *  rows are one Tab stop with arrows, Home and End between them: hundreds
   *  of them must not stand between the search and what follows the list.
   *  Leave it out where a pick saves at once (HRP-1409). */
  wholeRow?: boolean;
  className?: string;
  testId?: string;
  rowTestId?: (id: string) => string | undefined;
}

/** The row's own markup, inside a <label> when a click on it should pick.
 *  That click focuses Base UI's hidden input, which is `position: fixed` and
 *  so sat at the top of a dialog: the dialog scrolled there. `contain-layout`
 *  keeps the input inside its row. */
function RowBody({
  pickable,
  children,
}: {
  pickable: boolean;
  children: React.ReactNode;
}) {
  return pickable ? (
    <label className="flex cursor-pointer items-center gap-3 p-2 contain-layout hover:bg-muted">
      {children}
    </label>
  ) : (
    <div className="flex items-center gap-3 p-2">{children}</div>
  );
}

/** HRP-386/387: the employee-picker list shared by Exams → Assign
 *  employees and the interview Interviewer(s) fields, so the two stay the
 *  same control instead of drifting as two hand-rolled copies. */
export function PeopleSelectList({
  rows,
  isSelected,
  onToggle,
  loading,
  loadingLabel,
  emptyLabel,
  selectAll,
  wholeRow = false,
  className,
  testId,
  rowTestId,
}: Props) {
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const reachable = rows.filter((row) => !row.disabled);
  const tabStop = reachable.find((row) => row.id === focusedId) ?? reachable[0];

  function moveFocus(e: React.KeyboardEvent<HTMLUListElement>) {
    const boxes = [
      ...e.currentTarget.querySelectorAll<HTMLElement>(
        '[role="checkbox"]:not([aria-disabled="true"])',
      ),
    ];
    const at = boxes.indexOf(e.target as HTMLElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: boxes.length - 1 }[e.key];
    if (at < 0 || to === undefined) return;
    e.preventDefault();
    boxes[to]?.focus();
  }

  return (
    <div
      className={`max-h-80 overflow-y-auto rounded-md border ${className ?? ""}`}
      data-testid={testId}
    >
      {selectAll && (
        <div className="border-b">
          <RowBody pickable={wholeRow && !selectAll.disabled}>
            <Checkbox
              aria-label={selectAll.label}
              data-testid={selectAll.testId}
              checked={selectAll.checked}
              disabled={selectAll.disabled}
              onCheckedChange={selectAll.onToggle}
            />
            <span className="text-sm text-muted-foreground">
              {selectAll.label}
            </span>
          </RowBody>
        </div>
      )}
      {loading ? (
        <p className="p-4 text-center text-sm text-muted-foreground">
          {loadingLabel}
        </p>
      ) : rows.length === 0 ? (
        <p className="p-4 text-center text-sm text-muted-foreground">
          {emptyLabel}
        </p>
      ) : (
        <ul className="divide-y" onKeyDown={wholeRow ? moveFocus : undefined}>
          {rows.map((row) => (
            <li
              key={row.id}
              className={`text-sm ${row.disabled ? "opacity-50" : ""}`}
            >
              <RowBody pickable={wholeRow && !!onToggle && !row.disabled}>
                {onToggle && (
                  <Checkbox
                    // The name sits in a sibling paragraph, so the box itself
                    // reads as "checkbox" to a screen reader without this.
                    aria-label={row.name}
                    checked={isSelected?.(row.id) ?? false}
                    disabled={row.disabled}
                    onCheckedChange={() => onToggle(row.id)}
                    {...(wholeRow && {
                      tabIndex: row === tabStop ? 0 : -1,
                      onFocus: () => setFocusedId(row.id),
                    })}
                    data-testid={rowTestId?.(row.id)}
                  />
                )}
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium">{row.name}</p>
                  {row.subtitle && (
                    <p className="truncate text-xs text-muted-foreground">
                      {row.subtitle}
                    </p>
                  )}
                </div>
                {row.disabled && row.disabledNote && (
                  <span className="text-xs text-muted-foreground">
                    {row.disabledNote}
                  </span>
                )}
                {row.aside && (
                  <span
                    className="shrink-0 text-xs tabular-nums text-muted-foreground"
                    title={row.asideTitle}
                    data-testid={rowTestId?.(row.id) && `${rowTestId(row.id)}-aside`}
                  >
                    {row.aside}
                  </span>
                )}
              </RowBody>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
