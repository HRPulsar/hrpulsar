// @vitest-environment jsdom
//
// HRP-810 REDO: the list of processes and projects names each owner the way
// every other screen shows a person - name, position, status chip when they
// are not active - or says there is no owner. HRP-859 REDO: once a filter is
// set, a Clear button resets them all, like /assessments. HRP-1194: the
// Already automated column explains its percent. HRP-1280: totals over the
// active work, people's time before → after per row, and one next step.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { CoverageHours, CoverageListSummary, WorkContainer } from "@/lib/api/work";

const listContainers = vi.fn();
const updateContainer = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { listContainers, updateContainer },
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ canCreateCoverage: false }),
}));

const { default: CoveragePage } = await import("@/app/(dashboard)/coverage/page");

const ROW: WorkContainer = {
  id: "c-1",
  tenant_id: "t-1",
  type: "process",
  title: "Month-end close",
  description: null,
  goal: null,
  status: "active",
  visibility: "company",
  owner_id: "u-1",
  owner: {
    user_id: "u-1",
    name: "Alice Adams",
    position_title: "Head of Finance",
    status: "on_leave",
    active: true,
  },
  created_by_id: null,
  source: "manual",
  catalog_version: "v1.1",
  gap_default_label: "hire",
  my_access: "manage",
  coverage_summary: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  listContainers.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render(items: WorkContainer[]) {
  listContainers.mockResolvedValue({ items, total: items.length });
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CoveragePage />
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

// HRP-1280: the owner is the last word of the row's meta line - with the
// status when they are not active - or "No owner".
it("names the owner and their status in the meta line, or says there is none", async () => {
  await render([
    ROW,
    { ...ROW, id: "c-2", title: "Hiring", type: "initiative", owner_id: null, owner: null },
  ]);

  const owner = byId("coverage-row-c-1-owner")!;
  expect(owner.textContent).toBe(`Alice Adams · ${enMessages.employees.statusOnLeave}`);
  expect(byId("coverage-row-c-2-owner")!.textContent).toBe(enMessages.coverage.accessOwnerNone);
});

const summary = (
  hours: Partial<CoverageHours>,
  rest: Partial<CoverageListSummary> = {},
): CoverageListSummary => ({
  hours: {
    total: 0,
    moves: 0,
    to_review: 0,
    stays: 0,
    unestimated: 0,
    to_review_after: 0,
    freed: 0,
    automated: 0,
    ...hours,
  },
  shares: null,
  automated_share: null,
  ...rest,
});

const INBOUND: WorkContainer = {
  ...ROW,
  id: "inbound",
  coverage_summary: summary(
    { total: 2376, to_review_after: 400, stays: 224, automated: 468 },
    {
      shares: { moves: 55.2, to_review: 36.9, stays: 7.9 },
      automated_share: 19.7,
      steps: 12,
      open: { people: 0, checkers: 4, bots: 1, instructions: 3 },
    },
  ),
};
const REPORTING: WorkContainer = {
  ...ROW,
  id: "reporting",
  coverage_summary: summary(
    { total: 966, to_review_after: 300, stays: 66, automated: 220 },
    { steps: 9, open: { people: 2, checkers: 6, bots: 0, instructions: 0 } },
  ),
};
// A draft counts in no total.
const DRAFT: WorkContainer = {
  ...ROW,
  id: "draft",
  status: "draft",
  coverage_summary: summary(
    { total: 1000, stays: 1000, automated: 500 },
    { steps: 4, open: { people: 0, checkers: 9, bots: 2, instructions: 5 } },
  ),
};
const NEVER_OPENED: WorkContainer = { ...ROW, id: "never", coverage_summary: null };
// Stored before 2.7.2: no step count, no open items.
const OLD: WorkContainer = { ...ROW, id: "old", coverage_summary: summary({ total: 0 }) };

describe("totals over the active work", () => {
  it("adds people's time, the automated hours and who is waiting", async () => {
    await render([INBOUND, REPORTING, DRAFT, NEVER_OPENED, OLD]);

    expect(byId("coverage-totals-hours")!.textContent).toContain("3,342 h → 990 h");
    expect(byId("coverage-totals-hours")!.textContent).toContain("a year · −70% with AI");
    expect(byId("coverage-totals-automated")!.textContent).toContain("688 h");
    expect(byId("coverage-totals-automated")!.textContent).toContain("a year · 21% of that time");
    expect(byId("coverage-totals-waiting")!.textContent).toContain("10 steps");
    expect(byId("coverage-totals-waiting")!.textContent).toContain(
      enMessages.coverage.listTotalWaitingSub,
    );
  });

  it("drops Waiting for you while no summary carries open items, and the percents without hours", async () => {
    await render([OLD]);

    expect(byId("coverage-totals-hours")!.textContent).toBe(
      `${enMessages.coverage.listTotalHours}0 h → 0 h${enMessages.coverage.aYear}`,
    );
    expect(byId("coverage-totals-automated")!.textContent).not.toContain("%");
    expect(byId("coverage-totals-waiting")).toBeNull();
  });

  it("shows no totals without an active process that has a summary", async () => {
    await render([DRAFT, NEVER_OPENED]);

    expect(byId("coverage-totals-hours")).toBeNull();
    expect(byId("coverage-totals-automated")).toBeNull();
    expect(byId("coverage-totals-waiting")).toBeNull();
  });
});

describe("a row", () => {
  it("reads the split, people's time before and after, and the automated hours", async () => {
    await render([INBOUND, NEVER_OPENED, OLD]);

    expect(byId("coverage-row-inbound")!.textContent).toContain("Process · Accepted · 12 steps");
    expect(byId("coverage-row-inbound-split")!.textContent).toBe(
      "55% AI · 37% with a check · 8% people",
    );
    expect(byId("coverage-row-inbound-hours")!.textContent).toBe("2,376 h → 624 h−74%");
    expect(byId("coverage-row-inbound-automated")!.textContent).toBe("468 h · 20%");

    // No summary says nothing of the steps: the process was not opened since.
    expect(byId("coverage-row-never")!.textContent).toContain("Process · Accepted");
    expect(byId("coverage-row-never")!.textContent).not.toContain("not broken down");
    expect(byId("coverage-row-never-split")!.textContent).toBe(enMessages.coverage.listNoSplit);
    expect(byId("coverage-row-never-hours")!.textContent).toBe("—");
    expect(byId("coverage-row-never-automated")!.textContent).toBe("—");
    // An old summary has no step count: the meta line says nothing of steps.
    expect(byId("coverage-row-old")!.textContent).toContain("Process · Accepted · Alice Adams");
    expect(byId("coverage-row-old-hours")!.textContent).toBe("—");
  });

  it("offers the first open item as the next step, linked to the steps it is open on", async () => {
    const ALL_DONE: WorkContainer = {
      ...ROW,
      id: "done",
      coverage_summary: summary(
        { total: 10 },
        { steps: 3, open: { people: 0, checkers: 0, bots: 0, instructions: 0 } },
      ),
    };
    await render([INBOUND, REPORTING, DRAFT, NEVER_OPENED, OLD, ALL_DONE]);
    const next = (id: string) => {
      const el = byId(`coverage-row-${id}-next`)!;
      const link = el.querySelector("a")!;
      return {
        key: el.dataset.key,
        href: link.getAttribute("href"),
        text: el.textContent,
      };
    };

    expect(next("inbound")).toEqual({
      key: "checkers",
      href: "/coverage/inbound?focus=checkers",
      text: "Name who checks4 steps",
    });
    // The screen's order: who checks comes before who does.
    expect(next("reporting")).toEqual({
      key: "checkers",
      href: "/coverage/reporting?focus=checkers",
      text: "Name who checks6 steps",
    });
    expect(next("draft")).toEqual({
      key: "checkers",
      href: "/coverage/draft?focus=checkers",
      text: "Name who checks9 steps",
    });
    // No summary yet (never opened since summaries were kept): nothing to
    // say about its steps, so just Open.
    expect(next("never")).toEqual({ key: "none", href: "/coverage/never", text: "Open" });
    expect(next("old")).toEqual({ key: "none", href: "/coverage/old", text: "Open" });
    expect(next("done")).toEqual({ key: "none", href: "/coverage/done", text: "Open" });
  });

  it("counts AI roles for the bots to connect", async () => {
    await render([
      {
        ...ROW,
        coverage_summary: summary(
          { total: 10 },
          { steps: 3, open: { people: 0, checkers: 0, bots: 2, instructions: 3 } },
        ),
      },
    ]);

    expect(byId("coverage-row-c-1-next")!.textContent).toBe("Connect bots2 AI roles");
    expect(byId("coverage-row-c-1-next")!.querySelector("a")!.getAttribute("href")).toBe(
      "/coverage/c-1?focus=bots",
    );
  });

  it("offers Break it down on a process with no steps yet", async () => {
    await render([{ ...ROW, coverage_summary: summary({}, { steps: 0, open: { people: 0, checkers: 0, bots: 0, instructions: 0 } }) }]);

    const next = byId("coverage-row-c-1-next")!;
    expect(next.dataset.key).toBe("none");
    expect(next.querySelector("a")!.getAttribute("href")).toBe("/coverage/c-1");
    expect(next.textContent).toBe(
      `${enMessages.coverage.listNextBreakDown}${enMessages.coverage.listNextBreakDownSub}`,
    );
    expect(byId("coverage-row-c-1")!.textContent).toContain(enMessages.coverage.listNotBrokenDown);
  });

  it("offers a reader and an archived process only Open, whatever is open on it", async () => {
    await render([
      { ...INBOUND, id: "read", my_access: "read" },
      { ...INBOUND, id: "gone", status: "archived" },
    ]);

    for (const id of ["read", "gone"]) {
      const next = byId(`coverage-row-${id}-next`)!;
      expect(next.dataset.key, id).toBe("none");
      expect(next.querySelector("a")!.getAttribute("href"), id).toBe(`/coverage/${id}`);
      expect(next.textContent, id).toBe("Open");
    }
  });

  it("shows no cut where AI frees nothing", async () => {
    await render([{ ...ROW, coverage_summary: summary({ total: 100, stays: 100 }, { steps: 2 }) }]);
    expect(byId("coverage-row-c-1-hours")!.textContent).toBe("100 h → 100 h");
  });
});

// HRP-1194: the column says what its percent counts.
it("explains the Already automated column behind a question mark by its header", async () => {
  await render([ROW]);

  expect(byId("coverage-col-automated-hint")!.getAttribute("aria-label")).toBe(
    enMessages.coverage.colAutomatedTip,
  );
});

// HRP-1207 (1): what the section does is said once, by the list.
it("says how it works in a window opened from the list", async () => {
  await render([ROW]);
  expect(byId("coverage-how-dialog")).toBeNull();

  await act(async () => byId("coverage-btn-how")!.click());
  expect(byId("coverage-how-dialog")!.textContent).toContain(
    enMessages.coverage.howItWorksBody,
  );

  await act(async () => byId("coverage-how-btn-ok")!.click());
  expect(byId("coverage-how-dialog")).toBeNull();
});

// HRP-1228: a row's actions sit behind a kebab, each by what the caller
// may do with that process - and a reader has no kebab at all.
it("puts a row's actions behind a kebab, by the caller's access", async () => {
  await render([
    ROW,
    { ...ROW, id: "c-edit", my_access: "edit" },
    { ...ROW, id: "c-read", my_access: "read" },
    { ...ROW, id: "c-old", status: "archived" },
  ]);
  const items = async (row: string) => {
    await act(async () => byId(`coverage-row-${row}-btn-actions`)!.click());
    const shown = ["edit", "access", "archive", "delete"].filter((name) =>
      byId(`coverage-row-${row}-btn-${name}`),
    );
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    return shown;
  };

  // The kebab's column has a name for a screen reader.
  expect([...document.querySelectorAll("th")].at(-1)!.textContent).toBe("Actions");
  expect(byId("coverage-row-c-read-btn-actions")).toBeNull();
  expect(await items("c-1")).toEqual(["edit", "access", "archive", "delete"]);
  expect(await items("c-edit")).toEqual(["edit", "access"]);
  expect(await items("c-old")).toEqual(["access", "delete"]);
}, 15_000);

it("archives from the row and reads the list again", async () => {
  await render([ROW]);
  updateContainer.mockResolvedValue({ ...ROW, status: "archived" });

  await act(async () => byId("coverage-row-c-1-btn-actions")!.click());
  await act(async () => byId("coverage-row-c-1-btn-archive")!.click());

  expect(updateContainer).toHaveBeenCalledExactlyOnceWith("c-1", { status: "archived" });
  expect(listContainers).toHaveBeenCalledTimes(2);
});

async function type(el: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

it("offers Clear only while a filter is set, and Clear resets them", async () => {
  await render([ROW, { ...ROW, id: "c-2", title: "Hiring", type: "initiative" }]);

  expect(byId("coverage-btn-clear-filters")).toBeNull();

  await type(byId("coverage-input-search") as HTMLInputElement, "month");
  expect(byId("coverage-row-c-2")).toBeNull();
  const clear = byId("coverage-btn-clear-filters")!;
  expect(clear.textContent).toContain(enMessages.common.clear);

  await act(async () => {
    clear.click();
  });
  expect(byId("coverage-btn-clear-filters")).toBeNull();
  expect((byId("coverage-input-search") as HTMLInputElement).value).toBe("");
  expect(byId("coverage-row-c-2")).not.toBeNull();
});
