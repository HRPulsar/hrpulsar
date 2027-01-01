// @vitest-environment jsdom
// HRP-1281: the match drawer without the passing-score line; a competence
// assessed at or below the bar shows in amber, and the person's development plan
// is a click away - created from that assessment, or opened when one is live.
import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { MatchGroundsDrawer } from "@/components/coverage/match-grounds-drawer";
import type { CoverageHuman } from "@/lib/api/work";

import { makeHuman } from "./coverage-step-factory";

const apiGet = vi.fn();
let canManageDevelopment = true;

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api: { get: (...args: unknown[]) => apiGet(...args) },
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({
    canManageSection: (code: string) => code === "development" && canManageDevelopment,
  }),
}));

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  apiGet.mockReset();
  apiGet.mockResolvedValue([]);
  canManageDevelopment = true;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const PERSON: CoverageHuman = makeHuman({
  employee_id: "e-1",
  name: "Ann Lee",
  position: null,
  label: "developable",
  missing_codes: ["P6"],
  score: 60,
  grounds: [
    { competence_id: "c-ok", title: "Pricing", state: "assessed", percent: 80, passing_score: 75, assessment_id: "a-1", codes: ["P2"] },
    { competence_id: "c-low", title: "Negotiation", state: "below", percent: 60, passing_score: 75, assessment_id: "a-1", codes: ["P6"] },
    { competence_id: "c-old", title: "Closing", state: "below", percent: 50, passing_score: 75, assessment_id: "a-0", codes: ["P6"] },
    { competence_id: "c-grade", title: "Contracts", state: "expected", percent: null, passing_score: null, assessment_id: null, codes: ["P6"] },
  ],
});

async function open(person: CoverageHuman = PERSON, more: CoverageHuman[] = [], count?: number) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <MatchGroundsDrawer
          people={[person, ...more]}
          count={count}
          capabilityLabel={(c) => c}
          onClose={() => {}}
        />
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

describe("MatchGroundsDrawer", () => {
  it("says what the competences confirm, without a passing score", async () => {
    await open();
    const drawer = byId("coverage-grounds-drawer")!;
    expect(byId("coverage-grounds-drawer-text")!.textContent).toBe(
      "Each capability of this step can be confirmed by these competences:",
    );
    expect(drawer.textContent).not.toContain("Passing score");
  });

  it("calls developable people what they are, not a match", async () => {
    await open();
    expect(byId("coverage-grounds-drawer-title")!.textContent).toBe("Could be developed: Ann Lee");
    const bo = { ...PERSON, employee_id: "e-2", name: "Bo Chan" };
    await open(PERSON, [bo]);
    expect(byId("coverage-grounds-drawer-title")!.textContent).toBe("Could be developed: 2 people");
    await open(PERSON, [bo], 12);
    expect(byId("coverage-grounds-drawer-title")!.textContent).toBe(
      "Could be developed: the first 2 of 12 people",
    );
    await open({ ...PERSON, label: "assessed" });
    expect(byId("coverage-grounds-drawer-title")!.textContent).toBe("Match details: Ann Lee");
  });

  it("shows a competence below the bar with its score", async () => {
    await open();
    const below = byId("coverage-grounds-row-c-low")!;
    expect(below.dataset.state).toBe("below");
    expect(below.textContent).toContain("60%");
    expect(byId("coverage-grounds-row-c-ok")!.dataset.state).toBe("assessed");
  });

  it("creates a plan from the assessment with the competences below the bar", async () => {
    await open();
    const link = byId("coverage-grounds-create-plan-e-1") as HTMLAnchorElement;
    expect(link.textContent).toBe("Create development plan");
    const href = new URL(link.href);
    expect(href.pathname).toBe("/development");
    expect(href.searchParams.get("assessment_id")).toBe("a-1");
    expect(href.searchParams.get("competence_ids")).toBe("c-low");
    expect(apiGet).toHaveBeenCalledWith("/pdp?employee_id=e-1");
  });

  it("opens the live plan made from that assessment", async () => {
    apiGet.mockResolvedValue([
      { id: "p-done", assessment_id: "a-1", status: "done" },
      { id: "p-live", assessment_id: "a-1", status: "in_progress" },
    ]);
    await open();
    const link = byId("coverage-grounds-open-plan-e-1") as HTMLAnchorElement;
    expect(link.textContent).toBe("Open development plan");
    expect(new URL(link.href).pathname).toBe("/development/p-live");
    expect(byId("coverage-grounds-create-plan-e-1")).toBeNull();
  });

  it("still offers to create a plan when the plans cannot be read", async () => {
    apiGet.mockRejectedValue(new Error("boom"));
    await open();
    expect(byId("coverage-grounds-create-plan-e-1")).not.toBeNull();
  });

  it("offers no plan without the right to make one", async () => {
    canManageDevelopment = false;
    await open();
    expect(byId("coverage-grounds-create-plan-e-1")).toBeNull();
    expect(byId("coverage-grounds-open-plan-e-1")).toBeNull();
    expect(apiGet).not.toHaveBeenCalled();
  });

  it("offers no plan to a person with nothing below the bar", async () => {
    await open({ ...PERSON, grounds: PERSON.grounds!.filter((g) => g.state !== "below") });
    expect(byId("coverage-grounds-create-plan-e-1")).toBeNull();
    expect(apiGet).not.toHaveBeenCalled();
  });
});
