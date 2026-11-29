// @vitest-environment jsdom
//
// HRP-913: several people hold every capability of a step, confirmed by an
// assessment. The row names none of them by the alphabet - "Jane Doe and 1
// more" - and the click lists them all in the picker's order, each with the
// assessed score and the steps of the process already on them. An editor's
// tick assigns the person; a reader's list cannot. The grounds chip opens
// one drawer for all of them. One candidate stays one name.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Coverage, CoverageHuman, CoverageStep } from "@/lib/api/work";

const getCoverage = vi.fn();
const updateStep = vi.fn();
const listPacks = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { getCoverage, updateStep, listPacks },
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { CoverageTab } = await import("@/components/coverage/coverage-tab");

function candidate(id: string, name: string, score: number, assigned: number, matched: number): CoverageHuman {
  return {
    employee_id: id,
    name,
    position: "Controller",
    label: "assessed",
    missing_codes: [],
    passing_score: 75,
    grounds: [{ competence_id: `k-${id}`, title: `Judgement ${id}`, state: "assessed", percent: score, codes: ["P6"] }],
    score,
    load_assigned: assigned,
    load_matched: matched,
  };
}

const PEOPLE = [candidate("e-1", "Jane Doe", 82, 1, 1), candidate("e-2", "Ivan Roe", 95, 0, 0)];

const STEP: CoverageStep = {
  step_id: "s-1",
  position: 1,
  title: "Decide on the credit hold",
  state: "accepted",
  codes: ["P6"],
  required_codes: ["P6"],
  in_scope: true,
  mode: "blocked_judgment",
  quality: "no",
  verdict: "human",
  agent: null,
  human: null,
  human_backup: false,
  candidates: PEOPLE,
  candidates_count: 2,
  executors: [],
  accountable: null,
  needs_accountable: false,
  gap_label: null,
  hours_per_year: null,
  hire_need: null,
  skill_status: "none",
  tentative: false,
  review_human_share: null,
};

let container: HTMLDivElement;
let root: Root;
const onStepsChanged = vi.fn();

beforeEach(() => {
  for (const fn of [getCoverage, updateStep, listPacks, onStepsChanged]) fn.mockReset();
  updateStep.mockResolvedValue({ id: "s-1" });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render(step: CoverageStep, canEdit: boolean) {
  const coverage: Coverage = {
    container_id: "c-1",
    status: "active",
    mapping_pending: false,
    candidate_step_ids: [],
    shares: null,
    hours: { total: 0, moves: 0, to_review: 0, stays: 0, unestimated: 1, to_review_after: 0, freed: 0, automated: 0 },
    quality: { no: 1, draft: 0, strong: 0, better_than_human: 0 },
    hourly_rate: null,
    hourly_rate_currency: null,
    money: null,
    review_human_share_default: 50,
    steps: [step],
  };
  getCoverage.mockResolvedValue(coverage);
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CoverageTab
          containerId="c-1"
          steps={[]}
          primitives={[]}
          canEdit={canEdit}
          canOpenHireNeed={false}
          canRegisterAgent={false}
          onStepsChanged={onStepsChanged}
        />
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

async function click(id: string) {
  await act(async () => byId(id)!.click());
}

it("names the first and counts the rest, listing everyone with score and load", async () => {
  await render(STEP, false);

  const line = byId("coverage-human-s-1")!;
  expect(line.textContent).toContain("Jane Doe");
  expect(byId("coverage-candidates-s-1-more")!.textContent).toBe("and 1 more");
  expect(line.textContent).not.toContain("Ivan Roe");

  await click("coverage-candidates-s-1-more");
  const popover = byId("coverage-candidates-s-1-popover")!;
  // The backend's order, the executor picker's.
  expect([...popover.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
    expect.stringContaining("Jane Doe"),
    expect.stringContaining("Ivan Roe"),
  ]);
  const load = byId("coverage-candidates-s-1-option-e-1-aside")!;
  expect(load.textContent).toBe("82% · 2 steps");
  // Review 27.11: both parts of the load, on hover.
  expect(load.getAttribute("title")).toBe("Assigned in the processes you can open: 1, matched in this one: 1");
  expect(byId("coverage-candidates-s-1-option-e-2-aside")!.textContent).toBe("95% · 0 steps");
  // A reader compares: no boxes to tick, nothing dimmed.
  expect(byId("coverage-candidates-s-1-option-e-1")).toBeNull();
  expect(popover.querySelector(".opacity-50")).toBeNull();
  expect(popover.textContent).not.toContain("Tick one to assign");
  expect(byId("coverage-candidates-s-1-beyond")).toBeNull();
});

it("assigns the ticked candidate for an editor", async () => {
  await render(STEP, true);

  await click("coverage-candidates-s-1-more");
  expect(byId("coverage-candidates-s-1-popover")!.textContent).toContain("Tick one to assign");
  await click("coverage-candidates-s-1-option-e-2");

  expect(updateStep).toHaveBeenCalledWith("s-1", { executor_employee_ids: ["e-2"] });
  expect(onStepsChanged).toHaveBeenCalled();
  // The coverage is read again, so the row turns into the executor.
  expect(getCoverage).toHaveBeenCalledTimes(2);
});

it("opens the grounds of every candidate in one drawer", async () => {
  await render(STEP, false);

  await click("coverage-btn-grounds-s-1");
  expect(byId("coverage-grounds-drawer-title")!.textContent).toBe("Match details: 2 people");
  expect(byId("coverage-grounds-person-e-1")!.textContent).toContain("Jane Doe");
  expect(byId("coverage-grounds-person-e-2")!.textContent).toContain("95%");
  // One id per person: the same competence may stand behind both.
  expect(byId("coverage-grounds-row-e-2-k-e-2")!.textContent).toContain("95%");
  expect(byId("coverage-grounds-drawer-threshold-e-1")).not.toBeNull();
  expect(byId("coverage-grounds-drawer-threshold")).toBeNull();
});

it("counts everyone the match found and points to the picker for the rest", async () => {
  await render({ ...STEP, candidates_count: 12 }, false);

  expect(byId("coverage-candidates-s-1-more")!.textContent).toBe("and 11 more");
  await click("coverage-candidates-s-1-more");
  expect(byId("coverage-candidates-s-1-popover")!.querySelectorAll("li")).toHaveLength(2);
  expect(byId("coverage-candidates-s-1-beyond")!.textContent).toBe(
    "And 10 more — all of them are listed under Assign",
  );
});

it("says the drawer holds the first of everyone the match found", async () => {
  // Review N2: the drawer counts what the match found, not the rows it got.
  await render({ ...STEP, candidates_count: 12 }, false);

  await click("coverage-btn-grounds-s-1");
  expect(byId("coverage-grounds-drawer-title")!.textContent).toBe("Match details: the first 2 of 12 people");
  expect(byId("coverage-grounds-drawer-beyond")!.textContent).toBe(
    "And 10 more — all of them are listed under Assign",
  );
});

it("keeps one candidate as one name", async () => {
  await render({ ...STEP, human: PEOPLE[0], candidates: [PEOPLE[0]], candidates_count: 1 }, false);

  expect(byId("coverage-human-s-1")!.textContent).toContain("Jane Doe");
  expect(byId("coverage-candidates-s-1-more")).toBeNull();
});
