// @vitest-environment jsdom
//
// The hours editor of a process (HRP-861, HRP-868), rendered on its own -
// HRP-1280 opens it from the hours card or from a step's panel.
//
// HRP-861 - one number per reviewed step: the percent of its hours the
// checker keeps, prefilled with the effective one and never pinned when
// left alone.
//
// HRP-868 - a step may name its own hourly rate; the prefilled company rate
// left as it was keeps following the company.

import { NextIntlClientProvider, useTranslations } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Coverage, CoverageStep, WorkStep } from "@/lib/api/work";

const updateStep = vi.fn();
const toastError = vi.fn();
// HRP-622: the rate links go to the company profile, the admin role's page.
let canAdminister = true;

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { updateStep },
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ canViewSection: () => true, canAdminister }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: toastError } }));

const { HoursEditor } = await import("@/components/coverage/hours-editor");

function row(id: string, overrides: Partial<CoverageStep>): CoverageStep {
  return {
    step_id: id,
    position: 1,
    title: `Step ${id}`,
    state: "accepted",
    codes: [],
    required_codes: [],
    in_scope: true,
    mode: "draft_then_review",
    quality: "draft",
    verdict: "human",
    agent: null,
    human: null,
    human_backup: false,
    executors: [],
    accountable: null,
    needs_accountable: false,
    gap_label: null,
    hours_per_year: 10,
    hire_need: null,
    skill_status: "none",
    tentative: false,
    review_human_share: 50,
    ...overrides,
  };
}

function step(id: string, overrides: Partial<WorkStep> = {}): WorkStep {
  return {
    id,
    container_id: "c-1",
    position: 1,
    title: `Step ${id}`,
    description: null,
    phase: null,
    subject_area: null,
    responsibility: "none",
    reversibility: null,
    hours_per_run: 10,
    runs_per_year: 1,
    output_type: "draft",
    state: "accepted",
    gap_label: null,
    notes: null,
    executor_employee_ids: [],
    accountable_employee_id: null,
    review_human_share: null,
    manual_mode: null,
    manual_pack_id: null,
    hourly_rate: null,
    primitive_codes: [],
    capabilities: [],
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

// The process of the feedback thread.
const COVERAGE: Coverage = {
  container_id: "c-1",
  status: "active",
  mapping_pending: false,
  candidate_step_ids: ["default", "own", "agent"],
  shares: { moves: 2.3, to_review: 94.7, stays: 3 },
  hours: {
    total: 131,
    moves: 3,
    to_review: 124,
    stays: 4,
    unestimated: 0,
    to_review_after: 62,
    freed: 65,
    automated: 3,
  },
  quality: { no: 1, draft: 2, strong: 1, better_than_human: 0 },
  hourly_rate: null,
  hourly_rate_currency: null,
  money: null,
  review_human_share_default: 50,
  steps: [
    row("default", {}),
    row("own", { review_human_share: 30 }),
    row("agent", { mode: "automatable", review_human_share: null }),
  ],
};

const STEPS = [step("default"), step("own", { review_human_share: 30 }), step("agent")];

const onSaved = vi.fn();

/** The process view's side: the coverage catalog's `t`, as it hands it. */
function Editor({ steps, coverage }: { steps: WorkStep[]; coverage: Coverage }) {
  const t = useTranslations("coverage");
  return <HoursEditor steps={steps} coverage={coverage} t={t} onClose={() => {}} onSaved={onSaved} />;
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  canAdminister = true;
  updateStep.mockReset().mockImplementation(async (id: string, patch: Partial<WorkStep>) => ({
    ...STEPS.find((s) => s.id === id)!,
    ...patch,
  }));
  toastError.mockReset();
  onSaved.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render(coverage: Coverage = COVERAGE, steps: WorkStep[] = STEPS) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <Editor steps={steps} coverage={coverage} />
      </NextIntlClientProvider>,
    );
  });
}

// The dialog renders in a portal: look in the document, not the container.
const byTestId = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLElement;
const shareInput = (stepId: string) =>
  byTestId(`coverage-weights-step-${stepId}-input-review-share`) as HTMLInputElement | null;

async function type(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function save() {
  await act(async () => {
    byTestId("coverage-btn-weights-save").click();
  });
}

describe("the hours editor", () => {
  it("offers a share on the reviewed steps only, prefilled with the effective one", async () => {
    await render();

    expect(shareInput("default")!.value).toBe("50");
    expect(shareInput("own")!.value).toBe("30");
    expect(shareInput("agent")).toBeNull();
    // The default comes off the payload and reaches the hint whole.
    expect(byTestId("coverage-weights-review-share-hint").textContent).toContain("50%");
  });

  it("does not pin the default nobody touched", async () => {
    await render();
    await save();

    expect(updateStep).not.toHaveBeenCalled();
  });

  it("sends the share that was typed, and null for the one that was cleared", async () => {
    await render();
    await type(shareInput("default")!, "20");
    await type(shareInput("own")!, "");
    await save();

    expect(updateStep.mock.calls).toEqual([
      ["default", { review_human_share: 20 }],
      ["own", { review_human_share: null }],
    ]);
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect([...onSaved.mock.calls[0][0].keys()]).toEqual(["default", "own"]);
  });

  it("refuses a share the backend would refuse, and sends nothing", async () => {
    await render();
    await type(shareInput("default")!, "12.5");
    await save();

    expect(updateStep).not.toHaveBeenCalled();
    expect(toastError).toHaveBeenCalledWith(enMessages.coverage.reviewShareRangeError);
  });
});

describe("the step rate in the hours editor", () => {
  const rateInput = (stepId: string) =>
    byTestId(`coverage-weights-step-${stepId}-input-rate`) as HTMLInputElement;
  const PRICED: Coverage = { ...COVERAGE, hourly_rate: 50, hourly_rate_currency: "EUR" };

  it("prefills the company rate a step falls back to, and keeps following it", async () => {
    await render(PRICED);

    // HRP-859 REDO: the value, not a grey placeholder next to an empty field.
    expect(rateInput("default").value).toBe("50");
    expect(rateInput("default").disabled).toBe(false);
    expect(rateInput("default").closest("label")!.textContent).toBe("Hourly rate, EUR");
    expect(byTestId("coverage-weights-rate-unset")).toBeNull();
    const hint = byTestId("coverage-weights-rate-hint");
    expect(hint.textContent).toContain("50.00 EUR/h");
    expect(hint.querySelector("a")!.getAttribute("href")).toBe("/company/profile");
    expect(hint.querySelector("a")!.textContent).toBe(enMessages.coverage.roiRateEdit);

    // Left as prefilled, it is not a choice: nothing is pinned to today's rate.
    await save();
    expect(updateStep).not.toHaveBeenCalled();
  });

  it("takes a rate on a step no bot will ever take", async () => {
    // A step a person keeps by its mode still has hours and a rate, but no
    // review share: it is in no review bucket. Which steps the editor lists
    // is the process view's choice (coverage-process-screen.test.tsx).
    await render(
      { ...PRICED, steps: [...COVERAGE.steps, row("blocked", { mode: "blocked_judgment", review_human_share: null })] },
      [...STEPS, step("blocked")],
    );

    expect(byTestId("coverage-weights-step-blocked")).not.toBeNull();
    expect(shareInput("blocked")).toBeNull();
    await type(rateInput("blocked"), "90");
    await save();

    expect(updateStep.mock.calls).toEqual([["blocked", { hourly_rate: 90 }]]);
  });

  it("leaves a company rate of 0 out of the field, so the hours still save", async () => {
    // The company takes 0, a step does not: prefilled, it would block Save.
    await render({ ...PRICED, hourly_rate: 0 });

    expect(rateInput("default").value).toBe("");
    await save();
    expect(toastError).not.toHaveBeenCalled();
    expect(updateStep).not.toHaveBeenCalled();
  });

  it("sends the rate that was typed, and nothing for the steps left alone", async () => {
    await render(PRICED);
    await type(rateInput("agent"), "120");
    await save();

    expect(updateStep.mock.calls).toEqual([["agent", { hourly_rate: 120 }]]);
  });

  it("refuses a rate the backend would refuse", async () => {
    await render(PRICED);
    await type(rateInput("agent"), "0");
    await save();

    expect(updateStep).not.toHaveBeenCalled();
    expect(toastError).toHaveBeenCalledTimes(1);
  });

  it("names the company rate without a link below the admin role (HRP-622)", async () => {
    canAdminister = false;
    await render(PRICED);
    const hint = byTestId("coverage-weights-rate-hint");
    expect(hint.textContent).toContain("50.00 EUR/h");
    expect(hint.querySelector("a")).toBeNull();
  });

  it("takes a step rate without a company rate, and links to where that is set", async () => {
    await render(); // COVERAGE: no company rate

    expect(rateInput("default").disabled).toBe(false);
    expect(rateInput("default").value).toBe("");
    expect(rateInput("default").closest("label")!.textContent).toBe("Hourly rate");
    const hint = byTestId("coverage-weights-rate-unset");
    expect(byTestId("coverage-weights-rate-hint")).toBeNull();
    expect(hint.textContent).toContain(enMessages.coverage.weightsRateUnset);
    expect(hint.querySelector("a")!.getAttribute("href")).toBe("/company/profile");
    expect(hint.querySelector("a")!.textContent).toBe(enMessages.coverage.roiRateSet);

    await type(rateInput("default"), "90");
    await save();
    expect(updateStep.mock.calls).toEqual([["default", { hourly_rate: 90 }]]);
  });

  it("keeps a rate the step already carries removable without a company rate", async () => {
    // Set while the company had a rate, which was cleared since: locking the
    // field now would leave a value nobody can take off.
    await render(COVERAGE, [step("default"), step("own", { hourly_rate: 80 }), step("agent")]);

    expect(rateInput("own").disabled).toBe(false);
    expect(rateInput("own").value).toBe("80");
    await type(rateInput("own"), "");
    await save();

    expect(updateStep.mock.calls).toEqual([["own", { hourly_rate: null }]]);
  });
});
