// @vitest-environment jsdom
//
// HRP-1280: the phase of a step is edited in the Steps tab like its title -
// saved on blur, trimmed, empty is no phase - and the list names each phase
// once, above the first step of its run. A step without a phase stays in the
// run before it, the same rule as the process map's phase headers.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { WorkStep } from "@/lib/api/work";

const updateStep = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { updateStep },
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { StepsEditor } = await import("@/components/coverage/steps-editor");

const STEP: WorkStep = {
  id: "s-1",
  container_id: "c-1",
  position: 1,
  title: "Read the request",
  description: null,
  phase: "Intake",
  subject_area: null,
  responsibility: "none",
  reversibility: null,
  hours_per_run: null,
  runs_per_year: null,
  output_type: "draft",
  state: "system_suggested",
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
};

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  updateStep.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render(steps: WorkStep[], canEdit = true) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <StepsEditor
          containerId="c-1"
          steps={steps}
          primitives={[]}
          canEdit={canEdit}
          canAccept={canEdit}
          onStepsChange={() => {}}
          onAccepted={() => {}}
        />
      </NextIntlClientProvider>,
    );
  });
}

const phaseInput = (id = "s-1") =>
  container.querySelector<HTMLInputElement>(`[data-testid="coverage-step-input-phase-${id}"]`)!;

async function typeAndLeave(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => {
    el.focus();
    el.blur();
  });
}

it("edits the phase under its label and saves it trimmed on blur", async () => {
  updateStep.mockResolvedValue({ ...STEP, phase: "Review" });
  await render([STEP]);
  const input = phaseInput();

  expect(input.value).toBe("Intake");
  expect(input.placeholder).toBe(enMessages.coverage.stepPhasePlaceholder);
  expect(input.maxLength).toBe(80);
  expect(input.closest("label")!.textContent).toContain(enMessages.coverage.stepPhase);

  await typeAndLeave(input, "  Review ");
  expect(updateStep).toHaveBeenCalledExactlyOnceWith("s-1", { phase: "Review" });
});

it("saves an emptied phase as none, and sends nothing when it did not change", async () => {
  updateStep.mockResolvedValue({ ...STEP, phase: null });
  await render([STEP]);

  await typeAndLeave(phaseInput(), "Intake");
  expect(updateStep).not.toHaveBeenCalled();

  await typeAndLeave(phaseInput(), "   ");
  expect(updateStep).toHaveBeenCalledExactlyOnceWith("s-1", { phase: null });
});

it("shows the phase to a reader as text, with no field to change it", async () => {
  await render([STEP], false);

  expect(document.querySelector('[data-testid="coverage-step-input-phase-s-1"]')).toBeNull();
  expect(document.querySelector('[data-testid="coverage-step-phase-s-1"]')!.textContent).toBe("Phase: Intake");
});

it("names each phase once, above the first step of its run", async () => {
  const step = (id: string, phase: string | null): WorkStep => ({ ...STEP, id, phase });
  await render([
    step("a", null),
    step("b", "Intake"),
    step("c", null),
    step("d", "Intake"),
    step("e", "Review"),
    step("f", null),
  ]);

  const captions = [...container.querySelectorAll('[data-testid^="coverage-steps-phase-"]')];
  expect(captions.map((c) => [c.getAttribute("data-testid"), c.textContent])).toEqual([
    ["coverage-steps-phase-b", "Intake"],
    ["coverage-steps-phase-e", "Review"],
  ]);
  // Each caption sits right above the step that opens the run.
  expect(captions[0].nextElementSibling!.getAttribute("data-testid")).toBe("coverage-step-row-b");
});

it("adds no caption to a breakdown without phases", async () => {
  await render([{ ...STEP, phase: null }, { ...STEP, id: "s-2", phase: null }]);

  expect(container.querySelector('[data-testid^="coverage-steps-phase-"]')).toBeNull();
  expect(phaseInput().value).toBe("");
});
