// 2.0.0 review §3 — two helpers of the Steps tab.
//
// `hoursOutOfRange` keeps a number the backend answers with 422 on every
// blur inside the browser; `mergeReordered` keeps the answer of a PATCH
// that landed while the reorder request was in flight.

import { expect, it } from "vitest";

import { makeWorkStep } from "./coverage-step-factory";
import { hoursOutOfRange, parseHours, parseRate } from "@/components/coverage/hours-fields";
import { mergeReordered } from "@/components/coverage/steps-editor";
import type { WorkStep } from "@/lib/api/work";

const STEP: WorkStep = makeWorkStep();

it("accepts an empty, a typical and a boundary estimate", () => {
  expect(hoursOutOfRange({ hours: "", runs: "" })).toBe(false);
  expect(hoursOutOfRange({ hours: "0.5", runs: "50" })).toBe(false);
  // The backend's own bounds: 0.01 h and one run a year are legal.
  expect(hoursOutOfRange({ hours: "0.01", runs: "1" })).toBe(false);
  expect(hoursOutOfRange({ hours: "200", runs: "1000000" })).toBe(false);
});

it("reads hours and rates as the database keeps them, two decimals", () => {
  expect(parseHours({ hours: "0.333", runs: "3" })).toEqual({ hours_per_run: 0.33, runs_per_year: 3 });
  expect(parseHours({ hours: "1.5", runs: "" })).toEqual({ hours_per_run: 1.5, runs_per_year: null });
  expect(parseRate("49.999")).toBe(50);
  expect(parseRate("")).toBeNull();
  // Less than half a hundredth is no time at all.
  expect(hoursOutOfRange({ hours: "0.004", runs: "" })).toBe(true);
});

it("refuses a number the backend would refuse", () => {
  expect(hoursOutOfRange({ hours: "0", runs: "" })).toBe(true);
  expect(hoursOutOfRange({ hours: "201", runs: "" })).toBe(true);
  expect(hoursOutOfRange({ hours: "", runs: "0" })).toBe(true);
  expect(hoursOutOfRange({ hours: "", runs: "1000001" })).toBe(true);
  expect(hoursOutOfRange({ hours: "-1", runs: "" })).toBe(true);
});

it("takes the order from the server and the fields from the state", () => {
  const local = [
    { ...STEP, id: "a", position: 1, title: "Edited while dragging" },
    { ...STEP, id: "b", position: 2, title: "B" },
  ];
  // What the reorder answered with: the same rows, swapped, and with the
  // title as it was before the concurrent PATCH.
  const fresh = [
    { ...STEP, id: "b", position: 1, title: "B" },
    { ...STEP, id: "a", position: 2, title: "Stale title" },
  ];

  expect(mergeReordered(local, fresh).map((s) => [s.id, s.position, s.title])).toEqual([
    ["b", 1, "B"],
    ["a", 2, "Edited while dragging"],
  ]);
});

it("keeps a row the state has never seen", () => {
  const fresh = [{ ...STEP, id: "new", position: 1, title: "Added elsewhere" }];
  expect(mergeReordered([], fresh)).toEqual(fresh);
});
