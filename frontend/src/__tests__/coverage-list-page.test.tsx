// @vitest-environment jsdom
//
// HRP-810 REDO: the list of processes and projects names each owner the way
// every other screen shows a person - name, position, status chip when they
// are not active - or says there is no owner. HRP-859 REDO: once a filter is
// set, a Clear button resets them all, like /assessments. HRP-1194: the
// Already automated column explains its percent. HRP-1280: totals over the
// active work, people's time before → after per row, and one next step.
// HRP-1255: the archive stays out of the list until asked for, the status is
// a chip, and each total says it counts accepted work only.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { CoverageHours, CoverageListSummary, WorkContainer } from "@/lib/api/work";

const listContainers = vi.fn();
const updateContainer = vi.fn();
const deleteContainer = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { listContainers, updateContainer, deleteContainer },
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
    employee_id: null,
  },
  created_by_id: null,
  source: "manual",
  catalog_version: "v1.1",
  gap_default_label: "hire",
  my_access: "manage",
  preset_breakdown: null,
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

/** Ticks or unticks "Show archived (N)". */
async function toggleArchived() {
  await act(async () => {
    byId("coverage-show-archived")!.querySelector<HTMLElement>('[role="checkbox"]')!.click();
  });
}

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

  it("says under a question mark by each total that it counts accepted work only", async () => {
    // HRP-1255 (3): all three tiles add up the active processes alone. Each
    // hint names its tile first: three with one label would read to a
    // screen reader as the same phrase three times.
    await render([INBOUND, DRAFT]);

    expect(byId("coverage-totals-waiting")!.textContent).toContain(enMessages.coverage.listTotalWaiting);
    const labels = (
      [
        ["hours", enMessages.coverage.listTotalHours],
        ["automated", enMessages.coverage.colAutomated],
        ["waiting", enMessages.coverage.listTotalWaiting],
      ] as const
    ).map(([tile, title]) => {
      const label = byId(`coverage-totals-${tile}-hint`)!.getAttribute("aria-label");
      expect(label, tile).toBe(`${title}. ${enMessages.coverage.listTotalsTip}`);
      return label;
    });
    expect(new Set(labels).size).toBe(3);
  });

  it("drops Needs action while no summary carries open items, and the percents without hours", async () => {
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
    await toggleArchived();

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

  it("shows the status as the chip of the process page", async () => {
    // HRP-1255 (4.1): grey for a draft, green once accepted.
    await render([INBOUND, DRAFT]);

    const chip = (id: string) => byId(`coverage-row-${id}-status`)!;
    expect(chip("inbound").dataset.status).toBe("active");
    expect(chip("inbound").textContent).toBe(enMessages.coverage.status_active);
    expect(chip("inbound").className).toContain("bg-green-100");
    expect(chip("draft").dataset.status).toBe("draft");
    expect(chip("draft").className).toContain("bg-muted");
  });
});

// HRP-1255 (2): the vacancy list's pattern - archived rows are hidden until
// "Show archived (N)" is ticked or the Archived status is asked for.
describe("the archive", () => {
  const GONE: WorkContainer = { ...ROW, id: "gone", title: "Old close", status: "archived" };
  const GONE_PROJECT: WorkContainer = {
    ...ROW,
    id: "gone-project",
    title: "Old launch",
    type: "initiative",
    status: "archived",
  };
  const rows = () =>
    [...document.querySelectorAll<HTMLElement>('tr[data-testid^="coverage-row-"]')].map((r) =>
      r.dataset.testid!.replace("coverage-row-", ""),
    );

  it("stays out of the list until the toggle is on, and reads light grey there", async () => {
    await render([ROW, GONE, GONE_PROJECT]);

    expect(rows()).toEqual(["c-1"]);
    expect(byId("coverage-count")!.textContent).toBe("1 process · 0 projects");
    expect(byId("coverage-show-archived")!.textContent).toBe("Show archived (2)");
    // The toggle is a filter: Clear is offered only once it is on.
    expect(byId("coverage-btn-clear-filters")).toBeNull();

    await toggleArchived();
    expect(rows()).toEqual(["c-1", "gone", "gone-project"]);
    expect(byId("coverage-row-gone")!.className).toContain("opacity-60");
    expect(byId("coverage-row-c-1")!.className).not.toContain("opacity-60");
    expect(byId("coverage-row-gone-status")!.dataset.status).toBe("archived");
    expect(byId("coverage-row-gone-status")!.className).toContain("text-muted-foreground");

    await act(async () => byId("coverage-btn-clear-filters")!.click());
    expect(rows()).toEqual(["c-1"]);
  });

  it("counts the archived rows the other filters leave", async () => {
    await render([ROW, GONE, GONE_PROJECT]);

    await type(byId("coverage-input-search") as HTMLInputElement, "launch");
    expect(byId("coverage-show-archived")!.textContent).toBe("Show archived (1)");
    expect(rows()).toEqual([]);
    await toggleArchived();
    expect(rows()).toEqual(["gone-project"]);
  });

  it("shows under the Archived status without the toggle, which goes meanwhile", async () => {
    await render([ROW, GONE]);

    await act(async () => byId("coverage-multi-statuses")!.click());
    await act(async () => byId("coverage-multi-statuses-option-archived")!.click());

    expect(rows()).toEqual(["gone"]);
    expect(byId("coverage-show-archived")).toBeNull();
  }, 15_000);

  it("shows the start screen once the last one is deleted, whatever filter was set", async () => {
    // The filters go with the list: with "Show archived" still on, the
    // screen must not say "nothing matches the filters" with no filter,
    // no Clear and no way to start in sight.
    deleteContainer.mockReset().mockResolvedValue(undefined);
    await render([GONE]);
    await toggleArchived();
    expect(rows()).toEqual(["gone"]);
    listContainers.mockResolvedValue({ items: [], total: 0 });

    await act(async () => byId("coverage-row-gone-btn-actions")!.click());
    await act(async () => byId("coverage-row-gone-btn-delete")!.click());
    await act(async () => byId("coverage-btn-delete-confirm")!.click());

    expect(deleteContainer).toHaveBeenCalledExactlyOnceWith("gone");
    expect(byId("coverage-empty")).not.toBeNull();
    expect(byId("coverage-empty-filtered")).toBeNull();
    expect(byId("coverage-show-archived")).toBeNull();
  }, 15_000);

  it("leaves the start screen, with the toggle over it, when everything is archived", async () => {
    await render([GONE]);

    expect(byId("coverage-empty")).not.toBeNull();
    expect(byId("coverage-empty-filtered")).toBeNull();
    expect(byId("coverage-show-archived")!.textContent).toBe("Show archived (1)");
    await toggleArchived();
    expect(rows()).toEqual(["gone"]);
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
  await toggleArchived();
  const items = async (row: string) => {
    await act(async () => byId(`coverage-row-${row}-btn-actions`)!.click());
    const shown = ["edit", "access", "archive", "restore", "delete"].filter((name) =>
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
  // HRP-1286: the archive is read-only - Restore where Archive was.
  expect(await items("c-old")).toEqual(["access", "restore", "delete"]);
}, 15_000);

it("archives from the row and reads the list again", async () => {
  await render([ROW]);
  updateContainer.mockResolvedValue({ ...ROW, status: "archived" });

  await act(async () => byId("coverage-row-c-1-btn-actions")!.click());
  await act(async () => byId("coverage-row-c-1-btn-archive")!.click());

  expect(updateContainer).toHaveBeenCalledExactlyOnceWith("c-1", { status: "archived" });
  expect(listContainers).toHaveBeenCalledTimes(2);
});

// HRP-1286: the list shows the restored row without a reload of the page.
it("restores from the row and reads the list again", async () => {
  updateContainer.mockReset();
  await render([{ ...ROW, status: "archived" }]);
  await toggleArchived();
  expect(byId("coverage-row-c-1-status")!.dataset.status).toBe("archived");
  updateContainer.mockResolvedValue({ ...ROW, status: "active" });
  listContainers.mockResolvedValue({ items: [ROW], total: 1 });

  await act(async () => byId("coverage-row-c-1-btn-actions")!.click());
  await act(async () => byId("coverage-row-c-1-btn-restore")!.click());

  expect(updateContainer).toHaveBeenCalledExactlyOnceWith("c-1", { status: "draft" });
  expect(listContainers).toHaveBeenCalledTimes(2);
  expect(byId("coverage-row-c-1-status")!.dataset.status).toBe("active");
  expect(byId("coverage-row-c-1")!.className).not.toContain("opacity-60");
}, 15_000);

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
