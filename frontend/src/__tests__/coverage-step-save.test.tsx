// @vitest-environment jsdom
//
// HRP-1417: one way a step is saved on the process page. `useSaveSteps`
// itself - in turn, stopped by the first failure, the page told once - and
// the panel's side of it: whatever control changed the step, every one of
// them is off until the step's row is read again. How the page takes a save
// is in coverage-process-wiring.test.tsx.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeHuman, makeStep } from "./coverage-step-factory";
import type { AgentPack, CoverageBot, CoverageStep, StepPatch } from "@/lib/api/work";

const updateStep = vi.fn();
const toastError = vi.fn();

vi.setConfig({ testTimeout: 15_000 });
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { updateStep },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: toastError } }));
// The panel's wiring is under test, not the popup.
vi.mock("@/components/subject-area-select", () => ({
  SubjectAreaSelect: ({
    onChange,
    disabled,
    testId,
  }: {
    onChange: (value: string | null) => void;
    disabled?: boolean;
    testId: string;
  }) => <button type="button" data-testid={testId} disabled={disabled} onClick={() => onChange("legal")} />,
}));

const { StepPanel } = await import("@/components/coverage/step-panel");
const { useSaveStep, useSaveSteps } = await import("@/components/coverage/process-context");
const { InProcess } = await import("./coverage-process-harness");

let container: HTMLDivElement;
let root: Root;
const stepsSaved = vi.fn();

beforeEach(() => {
  for (const fn of [updateStep, toastError, stepsSaved]) fn.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render(node: ReactNode, rows?: unknown) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <InProcess canEdit canRegisterAgent stepsSaved={stepsSaved} rows={rows}>
          {node}
        </InProcess>
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
async function click(id: string) {
  const el = byId(id);
  expect(el, id).toBeTruthy();
  await act(async () => el!.click());
}

describe("saving steps", () => {
  let saves: { steps: ReturnType<typeof useSaveSteps>; one: ReturnType<typeof useSaveStep> };
  function Probe() {
    const steps = useSaveSteps();
    const one = useSaveStep();
    return <button type="button" data-testid="probe" onClick={() => (saves = { steps, one })} />;
  }
  const edits = ["s1", "s2", "s3"].map((stepId) => ({ stepId, patch: { hours_per_run: 2 } }));

  beforeEach(async () => {
    await render(<Probe />);
    await click("probe");
  });

  it("sends the edits in turn and tells the page once, at the end", async () => {
    updateStep.mockImplementation(async (id: string) => {
      expect(stepsSaved).not.toHaveBeenCalled();
      return { id };
    });
    const result = await saves.steps(edits);

    expect(updateStep.mock.calls).toEqual(edits.map((e) => [e.stepId, e.patch]));
    expect(result).toEqual({ saved: [{ id: "s1" }, { id: "s2" }, { id: "s3" }], error: null });
    expect(stepsSaved).toHaveBeenCalledExactlyOnceWith(result.saved);
  });

  it("stops at the first failure: the saved ones reach the page, the error the caller, no toast", async () => {
    const refused = new Error("Not enough credits.");
    updateStep.mockResolvedValueOnce({ id: "s1" }).mockRejectedValueOnce(refused);
    const result = await saves.steps(edits);

    expect(updateStep).toHaveBeenCalledTimes(2);
    expect(result).toEqual({ saved: [{ id: "s1" }], error: refused });
    expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
    expect(toastError).not.toHaveBeenCalled();
  });

  it("sends a second change of a step after the first, and loses neither", async () => {
    const land: ((step: { id: string }) => void)[] = [];
    updateStep.mockImplementation(() => new Promise((resolve) => land.push(resolve)));
    const first = saves.one("s1", { code_name: "Python" });
    const second = saves.steps([edits[1], { stepId: "s1", patch: { subject_area: "legal" } }]);
    const other = saves.one("s3", { hours_per_run: 3 });
    await act(async () => {});
    // Another step waits for nobody.
    expect(updateStep.mock.calls.map(([id]) => id)).toEqual(["s1", "s3"]);

    await act(async () => land[0]({ id: "s1" }));
    await act(async () => land[2]({ id: "s2" }));
    await act(async () => land[3]({ id: "s1" }));
    await act(async () => land[1]({ id: "s3" }));
    expect(await first).toBe(true);
    expect((await second).error).toBeNull();
    expect(await other).toBe(true);
    expect(updateStep.mock.calls.slice(2)).toEqual([
      ["s2", { hours_per_run: 2 }],
      ["s1", { subject_area: "legal" }],
    ]);
  });

  it("sends the second change when the first one failed", async () => {
    updateStep.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "s1" });
    const [first, second] = await Promise.all([
      saves.one("s1", { code_name: "Python" }),
      saves.one("s1", { subject_area: "legal" }),
    ]);
    expect([first, second]).toEqual([false, true]);
    expect(updateStep).toHaveBeenCalledTimes(2);
  });

  it("has nothing to tell the page when nothing was saved or sent", async () => {
    updateStep.mockRejectedValue(new Error("offline"));
    expect((await saves.steps(edits)).saved).toEqual([]);
    expect(await saves.steps([])).toEqual({ saved: [], error: null });
    expect(stepsSaved).not.toHaveBeenCalled();
  });

  it("says why one step was not saved, in general words where the failure has none", async () => {
    updateStep.mockRejectedValueOnce(new Error("offline")).mockRejectedValueOnce("?");
    expect(await saves.one("s1", {})).toBe(false);
    expect(toastError).toHaveBeenLastCalledWith("offline");
    expect(await saves.one("s1", {})).toBe(false);
    expect(toastError).toHaveBeenLastCalledWith(enMessages.coverage.saveFailed);
    updateStep.mockResolvedValue({ id: "s1" });
    expect(await saves.one("s1", {})).toBe(true);
  });
});

// --- the panel ----------------------------------------------------------------

const DRAFTING = "p-drafting";
const BOTS: CoverageBot[] = [
  { agent_id: "a-claude", name: "Claude", pack_id: DRAFTING, pack_code: "drafting" },
  { agent_id: "a-deepseek", name: "DeepSeek", pack_id: DRAFTING, pack_code: "drafting" },
  { agent_id: "a-parser", name: "Parser", pack_id: "p-extraction", pack_code: "extraction" },
];
const PACKS = [
  { id: DRAFTING, code: "drafting", title_en: "Drafting", tenant_id: null },
  { id: "p-extraction", code: "extraction", title_en: "Extraction", tenant_id: null },
] as AgentPack[];
const ROLE = makeAgent({ pack_id: DRAFTING, pack_code: "drafting" });
const ANNA = makeHuman({ employee_id: "e-anna", name: "Anna Petrova" });

const review = (over: Partial<CoverageStep> = {}) =>
  makeStep({ title: "Draft the reply", codes: ["P1"], required_codes: ["P1"], agent: ROLE, review_human_share: 50 }, over);
const withBot = () => review({ agent: { ...ROLE, agent_id: "a-claude", agent_name: "Claude", agent_manual: true } });
const noBot = () => review({ open_items: ["bots"], fitting_bot_ids: ["a-claude", "a-deepseek"] });
const toCheck = () => review({ needs_accountable: true, open_items: ["checkers"], candidates: [ANNA], candidates_count: 1 });
const code = () =>
  review({
    agent: { ...ROLE, agent_id: "a-sync", agent_name: "sync.py", agent_manual: true, agent_category: "code" },
    code_does: true,
  });
const people = () =>
  makeStep({
    title: "Approve",
    mode: "blocked_judgment",
    lane: "people",
    hours_lane: "people",
    verdict: "human",
    ai_step: false,
    quality: null,
    agent: null,
    open_items: ["people"],
    candidates: [ANNA],
    candidates_count: 1,
  });

/** Every control that changes the step, by testid; which of them a step has
 * depends on the step. */
const CONTROLS = [
  "coverage-accountable-s1-confirm",
  "coverage-executor-s1-confirm",
  "coverage-step-subject-area-s1",
  "coverage-code-name-s1",
  "coverage-btn-not-code-s1",
  "coverage-btn-change-bot-s1",
  "coverage-btn-change-pack-s1",
  "coverage-btn-change-mode-s1",
  "coverage-btn-put-bot-s1-a-claude",
  "coverage-btn-put-bot-s1-a-deepseek",
];

/** `press` is what the editor presses, one after another; the last of them
 * sends the change. */
const CHANGES: [string, () => CoverageStep, string[], StepPatch][] = [
  ["Confirm of the checker", toCheck, ["coverage-accountable-s1-confirm"], { accountable_employee_id: "e-anna" }],
  ["Confirm of who does it", people, ["coverage-executor-s1-confirm"], { executor_employee_ids: ["e-anna"] }],
  ["the subject area", review, ["coverage-step-subject-area-s1"], { subject_area: "legal" }],
  [
    "Not done by code",
    code,
    ["coverage-btn-not-code-s1"],
    { by_code: false, code_name: null, manual_agent_id: null },
  ],
  [
    "the bot menu",
    withBot,
    ["coverage-btn-change-bot-s1", "coverage-btn-change-bot-s1-option-a-deepseek"],
    { manual_agent_id: "a-deepseek" },
  ],
  [
    "the role menu",
    noBot,
    ["coverage-btn-change-pack-s1", "coverage-btn-change-pack-s1-option-extraction"],
    { manual_pack_id: "p-extraction" },
  ],
  [
    "the role menu of a code step",
    code,
    ["coverage-btn-change-pack-s1", "coverage-btn-change-pack-s1-option-extraction"],
    { manual_pack_id: "p-extraction" },
  ],
  [
    "the split set by hand",
    review,
    ["coverage-btn-change-mode-s1", "coverage-btn-change-mode-s1-option-automatable"],
    { manual_mode: "automatable" },
  ],
  ["Put", noBot, ["coverage-btn-put-bot-s1-a-claude"], { manual_agent_id: "a-claude" }],
];

describe("one change of the step at a time in the panel", () => {
  const show = (row: CoverageStep) =>
    render(
      <StepPanel
        row={row}
        capabilityLabel={(c) => c}
        packs={PACKS}
        bots={BOTS}
        steps={[]}
        stored={[]}
        onLoadPacks={() => {}}
        onClose={() => {}}
        onSkill={() => {}}
        onHire={() => {}}
        onAssign={() => {}}
        onGrounds={() => {}}
        onEditHours={() => {}}
      />,
      row,
    );
  const present = () => CONTROLS.filter((id) => byId(id) !== null);
  const off = () => present().filter((id) => byId(id)!.hasAttribute("disabled"));

  it.each(CHANGES)("%s: a second press sends nothing until the step is read again", async (_name, rowOf, press, patch) => {
    let land!: (step: { id: string }) => void;
    updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
    const row = rowOf();
    await show(row);
    const all = present();
    expect(all).toContain(press[0]);
    expect(off()).toEqual([]);

    for (const id of press) await click(id);
    expect(updateStep).toHaveBeenCalledExactlyOnceWith("s1", patch);
    expect(off()).toEqual(all);
    await click(press[0]);
    expect(updateStep).toHaveBeenCalledTimes(1);

    // A poll of an instruction being written reads the coverage meanwhile.
    await show({ ...row });
    expect(off()).toEqual(all);
    // Saved: still the row from before it.
    await act(async () => land({ id: "s1" }));
    expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
    expect(off()).toEqual(all);
    await click(press[0]);
    expect(updateStep).toHaveBeenCalledTimes(1);

    await show({ ...row });
    expect(off()).toEqual([]);
  });

  it.each(CHANGES)("%s: free again at once when the save failed", async (_name, rowOf, press) => {
    updateStep.mockRejectedValue(new Error("offline"));
    await show(rowOf());
    for (const id of press) await click(id);

    expect(toastError).toHaveBeenCalledExactlyOnceWith("offline");
    expect(stepsSaved).not.toHaveBeenCalled();
    expect(off()).toEqual([]);
  });

  const NAME = "coverage-code-name-s1";
  const NOT_CODE = "coverage-btn-not-code-s1";
  const field = () => byId(NAME) as HTMLInputElement;
  const fill = (value: string) =>
    act(async () => {
      field().focus();
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(), value);
      field().dispatchEvent(new Event("input", { bubbles: true }));
    });
  async function typeName(value: string) {
    await fill(value);
    await act(async () => field().blur());
  }
  /** A press as the browser makes it: the mouse down takes the keyboard from
   * the field unless the control keeps it there, and only then comes the click. */
  async function press(id: string) {
    const el = byId(id)!;
    await act(async () => {
      if (el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true })))
        (document.activeElement as HTMLElement | null)?.blur();
    });
    await click(id);
  }

  it("the code's name: only its own field is off until the step is read again", async () => {
    let land!: (step: { id: string }) => void;
    updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
    const row = code();
    await show(row);
    await typeName("Python");
    expect(updateStep).toHaveBeenCalledExactlyOnceWith("s1", { code_name: "Python" });
    expect(off()).toEqual([NAME]);
    await act(async () => land({ id: "s1" }));
    expect(off()).toEqual([NAME]);

    await show({ ...row, code_name: "Python" });
    expect(off()).toEqual([]);
    expect(field().value).toBe("Python");
  });

  it("a name typed, then Not done by code: the first press counts, and one PATCH goes out", async () => {
    updateStep.mockResolvedValue({ id: "s1" });
    await show(code());
    await fill("Python");
    await press(NOT_CODE);

    expect(updateStep).toHaveBeenCalledExactlyOnceWith("s1", { by_code: false, code_name: null, manual_agent_id: null });
  });

  it("a name typed, then another control: its first press counts, sent after the name", async () => {
    const land: ((step: { id: string }) => void)[] = [];
    updateStep.mockImplementation(() => new Promise((resolve) => land.push(resolve)));
    await show({ ...code(), needs_accountable: true, open_items: ["checkers"], candidates: [ANNA], candidates_count: 1 });
    await fill("Python");
    await press("coverage-accountable-s1-confirm");
    expect(updateStep).toHaveBeenCalledExactlyOnceWith("s1", { code_name: "Python" });
    expect(off()).toEqual(present());

    await act(async () => land[0]({ id: "s1" }));
    expect(updateStep.mock.calls.slice(1)).toEqual([["s1", { accountable_employee_id: "e-anna" }]]);
  });

  it("a role picked in a menu opened while the name is saved goes after the name", async () => {
    const land: ((step: { id: string }) => void)[] = [];
    updateStep.mockImplementation(() => new Promise((resolve) => land.push(resolve)));
    await show(code());
    await typeName("Python");
    await click("coverage-btn-change-pack-s1");
    await click("coverage-btn-change-pack-s1-option-extraction");
    expect(updateStep).toHaveBeenCalledTimes(1);

    await act(async () => land[0]({ id: "s1" }));
    expect(updateStep.mock.calls[1]).toEqual(["s1", { manual_pack_id: "p-extraction" }]);
  });

  it("a name left because the step's own change turned the field off is not sent", async () => {
    let land!: (step: { id: string }) => void;
    updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
    await show(code());
    await fill("Python");
    await click(NOT_CODE);
    await act(async () => field().dispatchEvent(new FocusEvent("focusout", { bubbles: true })));
    // Not behind it in the queue either.
    await act(async () => land({ id: "s1" }));

    expect(updateStep).toHaveBeenCalledTimes(1);
  });

  describe("the keyboard", () => {
    /** jsdom leaves the keyboard on a control turned off; a browser drops it. */
    const dropped = () =>
      act(async () => {
        const el = document.activeElement as HTMLButtonElement | null;
        if (el?.disabled) {
          el.disabled = false;
          el.blur();
          el.disabled = true;
        }
      });
    async function change(id: string) {
      let land!: (step: { id: string }) => void;
      updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
      await act(async () => byId(id)!.focus());
      await click(id);
      await dropped();
      expect(document.activeElement).toBe(document.body);
      await act(async () => land({ id: "s1" }));
      // Not before the row is read: the control is still off.
      expect(document.activeElement).toBe(document.body);
    }

    it("goes back to the control that made the change once the step is read again", async () => {
      await show(review());
      await change("coverage-step-subject-area-s1");
      await show(review());
      expect(document.activeElement).toBe(byId("coverage-step-subject-area-s1"));
    });

    it("goes to the step's heading when the control is gone with the change", async () => {
      await show(toCheck());
      await change("coverage-accountable-s1-confirm");
      await show(review({ accountable: ANNA }));
      expect(byId("coverage-accountable-s1-confirm")).toBeNull();
      expect(document.activeElement!.textContent).toContain("Draft the reply");
    });

    it("stays where the editor has moved it meanwhile", async () => {
      await show(review());
      await change("coverage-step-subject-area-s1");
      const elsewhere = document.createElement("button");
      container.after(elsewhere);
      elsewhere.focus();
      await show(review());
      expect(document.activeElement).toBe(elsewhere);
      elsewhere.remove();
    });
  });

  it("the code's name: kept in the field when the save failed", async () => {
    updateStep.mockRejectedValue(new Error("offline"));
    await show(code());
    await typeName("Python");

    expect(off()).toEqual([]);
    expect((byId("coverage-code-name-s1") as HTMLInputElement).value).toBe("Python");
  });
});
