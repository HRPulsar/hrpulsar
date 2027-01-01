// @vitest-environment jsdom
//
// The hours arithmetic of the Coverage feedback wave (HRP-858), what is left
// of it outside the process screen (HRP-1280 moved that to its own tests).
//
// HRP-862 — the hours an agent of the company already does: a percent in
// the list that the list itself never computes.
//
// HRP-861 / HRP-868 — the bounds the hours editor keeps in the browser.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { CoverageHours, WorkContainer } from "@/lib/api/work";

const getCoverage = vi.fn();
const listContainers = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { getCoverage, listContainers },
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ canCreateCoverage: false, canViewSection: () => true }),
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { parseShare, rateOutOfRange, shareOutOfRange } = await import(
  "@/components/coverage/hours-fields"
);
const { default: CoveragePage } = await import("@/app/(dashboard)/coverage/page");

// The process of the feedback thread.
const HOURS: CoverageHours = {
  total: 131,
  moves: 3,
  to_review: 124,
  stays: 4,
  unestimated: 0,
  to_review_after: 62,
  freed: 65,
  automated: 3,
  fact_30d: null,
};

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  getCoverage.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const byTestId = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement;

async function type(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

describe("rateOutOfRange", () => {
  it("takes empty as the company rate and keeps the backend's bounds", () => {
    expect(["", "0.01", "50", "99999999"].some(rateOutOfRange)).toBe(false);
    // Below a cent the backend's Numeric(10, 2) would keep 0.00.
    expect(["0", "0.004", "-5", "100000000", "abc"].every(rateOutOfRange)).toBe(true);
  });
});

describe("parseShare", () => {
  it("reads empty as not set and keeps the bounds the backend has", () => {
    expect(parseShare("")).toBeNull();
    expect(parseShare("0")).toBe(0);
    expect(["0", "100", ""].some(shareOutOfRange)).toBe(false);
    expect(["-1", "101", "12.5", "abc"].every(shareOutOfRange)).toBe(true);
  });
});

describe("the list", () => {
  const listed = (id: string, summary: WorkContainer["coverage_summary"]): WorkContainer => ({
    id,
    tenant_id: "t-1",
    type: "process",
    title: `Process ${id}`,
    description: null,
    goal: null,
    status: "active",
    owner_id: null,
    created_by_id: null,
    source: "manual",
    catalog_version: "v1.1",
    gap_default_label: "hire",
    visibility: "company",
    my_access: "read",
    coverage_summary: summary,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    owner: null,
    preset_breakdown: null,
  });

  it("shows the stored percent and a dash where there is none", async () => {
    listContainers.mockResolvedValue({
      items: [
        listed("done", { hours: HOURS, shares: null, automated_share: 38.46 }),
        listed("no-hours", { hours: HOURS, shares: null, automated_share: null }),
        listed("never-opened", null),
      ],
      total: 3,
    });
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale="en" messages={enMessages}>
          <CoveragePage />
        </NextIntlClientProvider>,
      );
    });

    // HRP-1280: the hours first, then the percent.
    expect(byTestId("coverage-row-done-automated").textContent).toBe("3 h · 38%");
    expect(byTestId("coverage-row-done-automated").dataset.share).toBe("38.46");
    expect(byTestId("coverage-row-no-hours-automated").textContent).toBe("—");
    expect(byTestId("coverage-row-never-opened-automated").textContent).toBe("—");
    // The list asks for the list, and for no coverage of any container.
    expect(getCoverage).not.toHaveBeenCalled();
  });

  it("counts both types under the title and searches by title (HRP-859 REDO)", async () => {
    listContainers.mockResolvedValue({
      items: [
        listed("hiring", null),
        listed("close", null),
        { ...listed("launch", null), type: "initiative" as const, title: "Launch the portal" },
      ],
      total: 3,
    });
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale="en" messages={enMessages}>
          <CoveragePage />
        </NextIntlClientProvider>,
      );
    });

    expect(byTestId("coverage-count").textContent).toBe("2 processes · 1 project");
    await type(byTestId("coverage-input-search") as HTMLInputElement, "PORTAL");
    expect(byTestId("coverage-row-launch")).not.toBeNull();
    expect(document.querySelector('[data-testid="coverage-row-hiring"]')).toBeNull();
    // HRP-1056: the count follows the filters, like the Talent Market's.
    expect(byTestId("coverage-count").textContent).toBe("0 processes · 1 project");

    await type(byTestId("coverage-input-search") as HTMLInputElement, "nothing like it");
    expect(byTestId("coverage-empty-filtered").textContent).toBe(enMessages.coverage.emptyFiltered);
    expect(byTestId("coverage-count").textContent).toBe("0 processes · 0 projects");
  });
});
