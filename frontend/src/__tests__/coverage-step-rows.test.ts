// HRP-1396: the frontend's column of the coverage rows both sides read.
// `backend/tests/unit/snapshots/coverage_step_rows.json` holds real rows of
// `coverage.compute` - written by `backend/tests/unit/test_coverage_step_rows.py`,
// which says where they come from - and beside each what the backend says of
// the step and what this side does: its lane, what is still open on it,
// whether AI does it. Each side checks its own column.
//
// This side's column was written while `process-lanes.ts` still worked the
// three out of the row's other fields. It reads them off the row now
// (`lane`, `open_items`, `ai_step`), and the column is what holds the reading to
// what the screen showed before: on every row the two must be the same.
//
// Accepting a change of this side's answers (the run that rewrites the file
// fails; the next one, without the variable, is the green one):
//
//   UPDATE_SNAPSHOTS=1 npx vitest run src/__tests__/coverage-step-rows.test.ts

import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import { agentGroups } from "@/components/coverage/agent-guide";
import { type Lane, botNames, laneOf, stepTodos, toFinish } from "@/components/coverage/process-lanes";
import type { CoverageStep, TodoKey } from "@/lib/api/work";

const FILE = resolve(__dirname, "../../../backend/tests/unit/snapshots/coverage_step_rows.json");

interface RowAnswers {
  ai_step: boolean;
  lane: Lane;
  todos: TodoKey[];
}
interface RowEntry {
  demo: boolean;
  row: CoverageStep;
  backend: unknown;
  frontend: RowAnswers | null;
}
interface ProcessAnswers {
  open: Partial<Record<TodoKey, number>>;
}
interface ProcessEntry {
  demo: boolean;
  rows: string[];
  backend: unknown;
  frontend: ProcessAnswers | null;
}
interface Table {
  rows: Record<string, RowEntry>;
  processes: Record<string, ProcessEntry>;
}

/** The one form of the file, the same from either writer: sorted keys, one
 * field a line (`_dump` of the pytest side). A key that reads as a whole
 * number would break it: `Object.fromEntries` puts such keys first, whatever
 * the sort, and Python sorts them as text. The file has none - its keys are
 * names. */
function dump(value: unknown): string {
  const sorted = (v: unknown): unknown =>
    Array.isArray(v)
      ? v.map(sorted)
      : v && typeof v === "object"
        ? Object.fromEntries(
            Object.entries(v)
              .sort(([a], [b]) => (a < b ? -1 : 1))
              .map(([k, x]) => [k, sorted(x)]),
          )
        : v;
  return JSON.stringify(sorted(value), null, 2) + "\n";
}

/** Whether the step is an AI step, as `process-lanes.ts` takes it: `botNames`
 * lists a step code does by its code's name when, and only when, it is one. */
function aiStep(row: CoverageStep): boolean {
  return botNames([{ ...row, code_does: true, code_name: "probe" }]).length === 1;
}

function rowAnswers(entry: RowEntry): RowAnswers {
  return {
    ai_step: aiStep(entry.row),
    lane: laneOf(entry.row),
    todos: stepTodos(entry.row),
  };
}

/** To finish as the process page counts it: steps an item, AI roles for the
 * bots. On a demo the bots item is not listed, so it is not here either. */
function processAnswers(entry: ProcessEntry, rows: Table["rows"]): ProcessAnswers {
  const items = toFinish(
    entry.rows.map((key) => rows[key].row),
    { botsRequired: !entry.demo },
  );
  return { open: Object.fromEntries(items.map((i) => [i.key, i.key === "bots" ? i.roles : i.stepIds.length])) };
}

const text = readFileSync(FILE, "utf-8");
const table: Table = JSON.parse(text);

describe("the coverage rows both sides read", () => {
  it("reads back as it is written, so either writer changes only what it means to", () => {
    expect(Object.keys(table.rows).length).toBeGreaterThan(100);
    expect(dump(table)).toBe(text);
  });

  it("holds what this side says of every row and of every process", () => {
    const now: Table = {
      // Whatever else the file holds is not this side's to write.
      ...table,
      rows: Object.fromEntries(
        Object.entries(table.rows).map(([key, entry]) => [key, { ...entry, frontend: rowAnswers(entry) }]),
      ),
      processes: Object.fromEntries(
        Object.entries(table.processes).map(([key, entry]) => [
          key,
          { ...entry, frontend: processAnswers(entry, table.rows) },
        ]),
      ),
    };
    const off = (["rows", "processes"] as const).flatMap((section) =>
      Object.keys(table[section])
        .filter((key) => dump(table[section][key].frontend) !== dump(now[section][key].frontend))
        .map((key) => ({ [`${section}[${key}]`]: { file: table[section][key].frontend, now: now[section][key].frontend } })),
    );
    if (off.length > 0 && process.env.UPDATE_SNAPSHOTS === "1") {
      writeFileSync(FILE, dump(now), "utf-8");
      expect.fail(`coverage_step_rows.json: ${off.length} answers rewritten - review the diff and re-run without UPDATE_SNAPSHOTS`);
    }
    expect(off).toEqual([]);
  });

  it("has the AI step the same wherever this side asks for it", () => {
    // The roles guide; and what the step panel spelled before it read the
    // field - the verdict and the lane, two halves of the rule.
    const off = Object.entries(table.rows)
      .filter(([, { row }]) => {
        const rule = aiStep(row);
        const guide = agentGroups([{ ...row, code_does: false }]).length === 1;
        const panel = row.verdict === "agent" && !!row.agent && laneOf(row) !== "people";
        return guide !== rule || panel !== rule;
      })
      .map(([key]) => key);
    expect(off).toEqual([]);
  });
});
