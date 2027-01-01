// @vitest-environment jsdom
//
// HRP-1291: a bot of the step's AI role put on one step. The panel names the
// step's bot and offers the role's other bots; the AI roles guide names a
// role's bots apart from the steps' own, as the bot kit's README does.
// HRP-1325: a bot stands on a step only once the company puts it there - the
// panel offers the ones that fit ("Fits: … · Put on this step") and takes a
// bot off; "I have a bot for this" puts the bot it names on the step.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeStep } from "./coverage-step-factory";
import type { CoverageBot, CoverageStep, RegisteredAgent, WorkStep } from "@/lib/api/work";

const listAgents = vi.fn();
const listPacks = vi.fn();
const listSteps = vi.fn();
const getCoverage = vi.fn();
const registerAgent = vi.fn();
const updateStep = vi.fn();
const toastSuccess = vi.fn();
const toastError = vi.fn();
// What one step edit costs; null where nothing is charged.
let stepEditCost: number | null = null;

// A cold run on a loaded machine takes longer than the 5 s default.
vi.setConfig({ testTimeout: 15_000 });
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { getCoverage, listAgents, listPacks, listSteps, registerAgent, updateStep },
}));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError } }));
vi.mock("next/navigation", () => ({ useParams: () => ({ id: "c-1" }) }));
// The edit's price, and twice as much for registering a bot (credits.yaml).
vi.mock("@/hooks/use-cost-confirmation", () => ({
  useCostConfirmation: (action: string) => ({
    cost: stepEditCost && (action === "ai_agent.create" ? stepEditCost * 2 : stepEditCost),
  }),
}));
let sections: Record<string, string> = {};
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: { roles: ["employee"], sections } }) }));
vi.mock("@/components/subject-area-select", () => ({ SubjectAreaSelect: () => null }));

const { RegisterAgentInline } = await import("@/components/coverage/register-agent-inline");
const { StepPanel } = await import("@/components/coverage/step-panel");
const { AgentGuide } = await import("@/components/coverage/agent-guide");
const { InProcess } = await import("./coverage-process-harness");

const DRAFTING = "p-drafting";
const EXTRACTION = enMessages.reference.agentPack.extraction.label;
const BOTS: CoverageBot[] = [
  { agent_id: "a-claude", name: "Claude", pack_id: DRAFTING, pack_code: "drafting" },
  { agent_id: "a-deepseek", name: "DeepSeek", pack_id: DRAFTING, pack_code: "drafting" },
  { agent_id: "a-parser", name: "Parser", pack_id: "p-extraction", pack_code: "extraction" },
];

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return makeStep({
    title: "Draft the reply",
    codes: ["P1", "P5"],
    required_codes: ["P1", "P5"],
    agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting", agent_id: "a-claude", agent_name: "Claude", agent_manual: true }),
    review_human_share: 50,
  }, over);
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  for (const fn of [getCoverage, listAgents, listPacks, listSteps, registerAgent, updateStep, toastSuccess, toastError])
    fn.mockReset();
  // The AI roles the company sees, active ones only (`GET /ai-workforce/packs`).
  listPacks.mockResolvedValue([{ id: DRAFTING }, { id: "p-extraction" }]);
  stepEditCost = null;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render(node: ReactNode) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        {node}
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

async function click(el: HTMLElement | null) {
  expect(el).toBeTruthy();
  await act(async () => {
    el!.click();
  });
}

describe("the step's bot in the panel", () => {
  beforeEach(() => {
    updateStep.mockResolvedValue({ id: "s1" });
  });

  const renderPanel = (
    row: CoverageStep,
    { canEdit = true, canRegisterAgent, bots = BOTS }: { canEdit?: boolean; canRegisterAgent?: boolean; bots?: CoverageBot[] } = {},
  ) =>
    render(
      <InProcess
        canEdit={canEdit}
        canOpenHireNeed={false}
        canRegisterAgent={canRegisterAgent ?? canEdit}
        rows={row}
      >
        <StepPanel
          row={row}
          capabilityLabel={(code) => code}
          packs={null}
          bots={bots}
          steps={[row]}
          stored={[]}
          onLoadPacks={() => {}}
          onClose={() => {}}
          onSkill={() => {}}
          onHire={() => {}}
          onAssign={() => {}}
          onGrounds={() => {}}
          onEditHours={() => {}}
        />
      </InProcess>,
    );
  const options = () =>
    [...document.querySelectorAll<HTMLElement>('[data-testid^="coverage-btn-change-bot-s1-option-"]')].map((el) => [
      el.dataset.testid!.slice("coverage-btn-change-bot-s1-option-".length),
      el.textContent,
    ]);

  it("names the step's bot and offers the bots of its role to an editor", async () => {
    await renderPanel(step());

    expect(byId("coverage-step-bot-s1")!.textContent).toContain("Bot for this step: Claude");
    // "Change" alone says nothing to a screen reader out of its line.
    expect(byId("coverage-btn-change-bot-s1")!.getAttribute("aria-label")).toBe(enMessages.coverage.botChangeAria);
    await click(byId("coverage-btn-change-bot-s1"));
    expect(options()).toEqual([
      ["a-claude", "Claude"],
      ["a-deepseek", "DeepSeek"],
      ["add", enMessages.coverage.botAddAnother],
    ]);
    await click(byId("coverage-btn-change-bot-s1-option-a-deepseek"));
    expect(updateStep).toHaveBeenLastCalledWith("s1", { manual_agent_id: "a-deepseek" });
  });

  it("takes the bot off the step, the role's only one too", async () => {
    // HRP-1325: there is no default to fall back to - off means no bot.
    await renderPanel(step(), { bots: BOTS.filter((b) => b.agent_id !== "a-deepseek") });

    await click(byId("coverage-btn-change-bot-s1"));
    const reset = byId("coverage-btn-change-bot-s1-reset")!;
    expect(reset.textContent).toBe(enMessages.coverage.botTakeOff);
    await click(reset);
    expect(updateStep).toHaveBeenLastCalledWith("s1", { manual_agent_id: null });
  });

  const NO_BOT = makeAgent({ pack_id: DRAFTING, pack_code: "drafting" });
  // Ids of the process's bots, as the backend sends them.
  const FITTING = ["a-claude", "a-deepseek"];

  it("offers the bots of the step's role and puts the picked one on the step, with nothing to ask", async () => {
    const offered = step({ agent: NO_BOT, open_items: ["bots"], fitting_bot_ids: FITTING });
    await renderPanel(offered);

    expect(byId("coverage-step-bot-s1")).toBeNull();
    expect(
      [...byId("coverage-fitting-bots-s1")!.querySelectorAll("li")].map((li) => li.textContent),
    ).toEqual([`Fits: Claude${enMessages.coverage.botPut}`, `Fits: DeepSeek${enMessages.coverage.botPut}`]);
    await click(byId("coverage-btn-put-bot-s1-a-claude"));
    expect(updateStep).toHaveBeenLastCalledWith("s1", { manual_agent_id: "a-claude" });
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("sends one PATCH for two clicks on Put, until the step is read again", async () => {
    let land!: (step: { id: string }) => void;
    updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
    const offered = step({ agent: NO_BOT, open_items: ["bots"], fitting_bot_ids: FITTING });
    await renderPanel(offered);
    const put = () => byId("coverage-btn-put-bot-s1-a-claude") as HTMLButtonElement;

    await click(put());
    expect(put().disabled).toBe(true);
    await click(put());
    await click(byId("coverage-btn-put-bot-s1-a-deepseek"));
    expect(updateStep).toHaveBeenCalledTimes(1);
    // Saved, the coverage not read yet: the row still offers the bot.
    await act(async () => land({ id: "s1" }));
    expect(put().disabled).toBe(true);
    await click(put());
    expect(updateStep).toHaveBeenCalledTimes(1);
    // A new reading of the step opens it again.
    await renderPanel({ ...offered });
    expect(put().disabled).toBe(false);
  });

  it("keeps Put off while the PATCH is out, though the coverage is read again", async () => {
    let land!: (step: { id: string }) => void;
    updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
    const offered = step({ agent: NO_BOT, open_items: ["bots"], fitting_bot_ids: FITTING });
    await renderPanel(offered);
    const put = () => byId("coverage-btn-put-bot-s1-a-claude") as HTMLButtonElement;

    await click(put());
    // A poll of an instruction being written reads the coverage: a new row.
    await renderPanel({ ...offered });
    expect(put().disabled).toBe(true);
    await click(put());
    expect(updateStep).toHaveBeenCalledTimes(1);
    await act(async () => land({ id: "s1" }));
  });

  it("lets Put be pressed again when the PATCH fails", async () => {
    updateStep.mockRejectedValue(new Error("Payment required"));
    await renderPanel(step({ agent: NO_BOT, open_items: ["bots"], fitting_bot_ids: FITTING }));

    await click(byId("coverage-btn-put-bot-s1-a-claude"));
    expect(toastError).toHaveBeenCalledWith("Payment required");
    expect((byId("coverage-btn-put-bot-s1-a-claude") as HTMLButtonElement).disabled).toBe(false);
  });

  it("offers a fitting bot where no AI role takes the step yet", async () => {
    updateStep.mockResolvedValue({ id: "s1" });
    await renderPanel(step({ verdict: "gap", ai_step: false, hours_lane: "people", agent: null, fitting_bot_ids: ["a-parser"] }));

    expect(byId("coverage-fitting-bots-s1")!.textContent).toContain(`Fits: Parser · ${EXTRACTION}`);
    await click(byId("coverage-btn-put-bot-s1-a-parser"));
    expect(updateStep).toHaveBeenLastCalledWith("s1", { manual_agent_id: "a-parser", manual_pack_id: "p-extraction" });
  });

  it("puts a bot on a step marked as code's that no role took, as a model's (HRP-1324)", async () => {
    // The flag stays from before; the step reads as an AI step - the bot
    // put on it would be refused with the flag on.
    updateStep.mockResolvedValue({ id: "s1" });
    await renderPanel(
      step({ verdict: "gap", ai_step: false, hours_lane: "people", agent: null, by_code: true, code_name: "Python", fitting_bot_ids: ["a-parser"] }),
    );
    await click(byId("coverage-btn-put-bot-s1-a-parser"));
    expect(updateStep).toHaveBeenLastCalledWith("s1", {
      manual_agent_id: "a-parser",
      manual_pack_id: "p-extraction",
      by_code: false,
      code_name: null,
    });
  });

  it("keeps Put off after it landed until the step is read again, a poll in between too", async () => {
    let land: (step: { id: string }) => void = () => {};
    updateStep.mockImplementationOnce(() => new Promise((resolve) => (land = resolve)));
    const offered = step({ agent: NO_BOT, open_items: ["bots"], fitting_bot_ids: FITTING });
    await renderPanel(offered);
    const putBtn = () => byId("coverage-btn-put-bot-s1-a-claude") as HTMLButtonElement;
    await click(putBtn());
    // A poll brings the row from before the save while the PATCH is out.
    await renderPanel({ ...offered });
    expect(putBtn().disabled).toBe(true);
    await act(async () => land({ id: "s1" }));
    expect(putBtn().disabled).toBe(true);
    // The reload of the save.
    await renderPanel({ ...offered });
    expect(putBtn().disabled).toBe(false);
    expect(updateStep).toHaveBeenCalledTimes(1);
  });

  it("shows a reader the bots that fit without the action", async () => {
    await renderPanel(step({ agent: NO_BOT, open_items: ["bots"], fitting_bot_ids: FITTING }), { canEdit: false });

    expect(byId("coverage-fitting-bots-s1")!.textContent).toBe("Fits: ClaudeFits: DeepSeek");
    expect(byId("coverage-btn-put-bot-s1-a-claude")).toBeNull();
  });

  it("calls a step whose bot is code Code's, not AI's (HRP-1324)", async () => {
    const code = makeAgent({
      pack_id: DRAFTING,
      pack_code: "drafting",
      agent_id: "a-claude",
      agent_name: "parser.py",
      agent_manual: true,
      agent_category: "code" as const,
    });
    const labels = () => [byId("coverage-verdict-s1")!.textContent, byId("coverage-plain-s1")!.textContent];

    // The backend's word (`code_does`) - its code bot here.
    await renderPanel(step({ agent: code, code_does: true }));
    expect(labels()).toEqual([enMessages.coverage.laneReviewCode, enMessages.coverage.plainReviewCode]);
    await renderPanel(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, agent: code, code_does: true }));
    expect(labels()).toEqual([enMessages.coverage.laneAiCode, enMessages.coverage.plainAiCode]);
    // Nor in "Why this split", nor on the hand override's button.
    expect(byId("coverage-quality-s1")).toBeNull();
    expect(byId("coverage-btn-change-mode-s1")!.textContent).toBe(enMessages.coverage.laneAiCode);

    // A model's step, and a step with no bot, read as before - AI's light included.
    await renderPanel(
      step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, agent: { ...code, agent_category: "chat" } }),
    );
    expect(labels()).toEqual([enMessages.coverage.laneAi, enMessages.coverage.plainAi]);
    expect(byId("coverage-quality-s1")!.textContent).toBe(enMessages.coverage.qualityStrong);
    expect(byId("coverage-btn-change-mode-s1")!.textContent).toBe(enMessages.coverage.laneAi);
    await renderPanel(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, agent: NO_BOT, open_items: ["bots"] }));
    expect(labels()[0]).toBe(enMessages.coverage.laneAi);
  });

  describe("a step code does (HRP-1324, QA 21.12)", () => {
    const CODE_BOT = makeAgent({
      pack_id: DRAFTING,
      pack_code: "drafting",
      agent_id: "a-sync",
      agent_name: "sync.py",
      agent_manual: true,
      agent_category: "code" as const,
    });
    const codeStep = (over: Partial<CoverageStep> = {}) =>
      step({
        agent: CODE_BOT,
        code_does: true,
        // Fitting bots: what a code step does not offer; runs: its code
        // bot's, which it shows.
        fitting_bot_ids: ["a-claude"],
        runs: {
          count_30d: 3,
          plan_30d: null,
          by_status_30d: { done: 3, handed_over: 0, escalated: 0, failed: 0 },
          last_at: "2026-12-20T10:00:00Z",
          reported_by: [],
          silent: false,
        },
        ...over,
      });
    const field = () => byId("coverage-code-name-s1") as HTMLInputElement;
    async function type(value: string) {
      await act(async () => {
        field().focus();
        field().value = value;
        field().blur();
      });
    }

    const NO_CODE_BOT = { ...CODE_BOT, agent_id: null, agent_name: null, agent_category: null };

    it("shows the role and the code's name, its bot's run reports, and no bot pick or instruction", async () => {
      await renderPanel(codeStep());

      const panel = byId("coverage-step-panel")!.textContent;
      expect(panel).toContain(enMessages.coverage.aiRole);
      expect(panel).not.toContain("AI role");
      expect(byId("coverage-pack-chip-s1")).toBeTruthy();
      expect(byId("coverage-btn-change-pack-s1")!.textContent).toBe(enMessages.coverage.changeAiRole);
      // The step's code bot names the code until a name is typed - as the
      // field's hint; the field holds what is stored.
      expect([field().value, field().placeholder]).toEqual(["", "sync.py"]);
      for (const gone of ["coverage-step-bot-s1", "coverage-btn-change-bot-s1", "coverage-fitting-bots-s1", "coverage-skill-status-s1", "coverage-btn-get-skill-s1"])
        expect(byId(gone), gone).toBeNull();
      // The code bot sends its runs: the reports are here in full.
      expect(byId("coverage-runs-s1")).toBeTruthy();
      // "Code does this step on its own" stays.
      expect(byId("coverage-plain-s1")!.textContent).toBe(enMessages.coverage.plainReviewCode);
    });

    it("has no run reports where no bot stands to send them", async () => {
      // A step marked as code's: the backend sends it no runs either.
      await renderPanel(codeStep({ agent: NO_CODE_BOT, by_code: true, runs: null }));
      expect(byId("coverage-runs-s1")).toBeNull();
      expect([field().value, field().placeholder]).toEqual(["", enMessages.coverage.codeNamePlaceholder]);
    });

    it("makes it a clean AI step again on Not done by code - the name and the code bot off", async () => {
      await renderPanel(codeStep({ code_name: "Python" }));
      await click(byId("coverage-btn-not-code-s1"));
      expect(updateStep).toHaveBeenLastCalledWith("s1", { by_code: false, code_name: null, manual_agent_id: null });

      // No bot stands: one left on the step by an old role goes too.
      await renderPanel(codeStep({ agent: NO_CODE_BOT, by_code: true }));
      await click(byId("coverage-btn-not-code-s1"));
      expect(updateStep).toHaveBeenLastCalledWith("s1", { by_code: false, code_name: null, manual_agent_id: null });

      // An AI bot standing there (from before the rule) stays.
      await renderPanel(codeStep({ agent: { ...CODE_BOT, agent_name: "Claude", agent_category: "chat" }, by_code: true }));
      await click(byId("coverage-btn-not-code-s1"));
      expect(updateStep).toHaveBeenLastCalledWith("s1", { by_code: false, code_name: null });

      await renderPanel(codeStep(), { canEdit: false });
      expect(byId("coverage-btn-not-code-s1")).toBeNull();
    });

    it("sends one change at a time: Not done by code and the role menu stay off while it is out", async () => {
      let land: (saved: { id: string }) => void = () => {};
      updateStep.mockImplementationOnce(() => new Promise((resolve) => (land = resolve)));
      const row = codeStep();
      await renderPanel(row);
      const notCode = () => byId("coverage-btn-not-code-s1") as HTMLButtonElement;
      await click(notCode());
      await act(async () => notCode().click());
      expect(updateStep).toHaveBeenCalledTimes(1);
      expect(notCode().disabled).toBe(true);
      expect(byId("coverage-btn-change-pack-s1")!.hasAttribute("disabled") || byId("coverage-btn-change-pack-s1")!.getAttribute("aria-disabled") === "true").toBe(true);
      // A poll in between brings the row from before the save; landed, the
      // buttons stay off until the row of the save comes.
      await renderPanel({ ...row });
      await act(async () => land({ id: "s1" }));
      expect(notCode().disabled).toBe(true);
      await renderPanel({ ...row });
      expect(notCode().disabled).toBe(false);
    });

    it("lets Not done by code be pressed again when the change did not land", async () => {
      updateStep.mockRejectedValueOnce(new Error("offline"));
      await renderPanel(codeStep());
      const notCode = () => byId("coverage-btn-not-code-s1") as HTMLButtonElement;
      await click(notCode());
      expect(toastError).toHaveBeenCalledExactlyOnceWith("offline");
      expect(notCode().disabled).toBe(false);
      await click(notCode());
      expect(updateStep).toHaveBeenCalledTimes(2);
    });

    it("saves the name typed, a cleared one as none, and nothing unchanged", async () => {
      updateStep.mockResolvedValue({ id: "s1" });
      await renderPanel(codeStep());
      // Left empty on a step its code bot names: nothing to save.
      await type("");
      await type("   ");
      expect(updateStep).not.toHaveBeenCalled();
      await type("  Python ");
      expect(updateStep).toHaveBeenLastCalledWith("s1", { code_name: "Python" });

      await renderPanel(codeStep({ agent: NO_CODE_BOT, by_code: true, code_name: "Python" }));
      expect(field().value).toBe("Python");
      await type("");
      expect(updateStep).toHaveBeenLastCalledWith("s1", { code_name: null });
    });

    it("saves on Enter", async () => {
      updateStep.mockResolvedValue({ id: "s1" });
      await renderPanel(codeStep({ code_name: "Python" }));
      // Cleared, the name falls back to the code bot's - the hint says so.
      expect([field().value, field().placeholder]).toEqual(["Python", "sync.py"]);
      await act(async () => {
        field().focus();
        field().value = "Go";
        field().form!.requestSubmit();
      });
      expect(updateStep).toHaveBeenCalledTimes(1);
      expect(updateStep).toHaveBeenLastCalledWith("s1", { code_name: "Go" });
      expect(document.activeElement).not.toBe(field());
    });

    it("hints the example where no code bot names the code", async () => {
      await renderPanel(codeStep({ agent: NO_CODE_BOT, by_code: true, code_name: "Python" }));
      expect(field().placeholder).toBe(enMessages.coverage.codeNamePlaceholder);
    });

    it("shows a reader the name, not the field", async () => {
      await renderPanel(codeStep({ code_name: "Python" }), { canEdit: false });
      expect(byId("coverage-code-name-s1")!.tagName).toBe("P");
      expect(byId("coverage-code-name-s1")!.textContent).toContain("Python");
      expect(byId("coverage-btn-change-pack-s1")).toBeNull();
    });

    it("keeps the model's step as it was, under the one Role label", async () => {
      await renderPanel(step());
      expect(byId("coverage-step-panel")!.textContent).toContain(enMessages.coverage.aiRole);
      expect(byId("coverage-step-bot-s1")).toBeTruthy();
      expect(byId("coverage-code-name-s1")).toBeNull();
    });
  });

  it("does not ask for the instruction of a step whose bot reports its runs", async () => {
    // HRP-1323: the backend's word (`needs_instruction`); the file can still be made.
    await renderPanel(step({ needs_instruction: false }));
    expect(byId("coverage-skill-status-s1")!.textContent).toBe(enMessages.coverage.botInstructionOptional);
    expect((byId("coverage-btn-get-skill-s1") as HTMLButtonElement).disabled).toBe(false);

    await renderPanel(step({ needs_instruction: true, open_items: ["instructions"] }));
    expect(byId("coverage-skill-status-s1")!.textContent).toBe(enMessages.coverage.botInstructionHint);
    // No bot on the step: nothing reports, the usual hint.
    await renderPanel(step({ agent: NO_BOT, needs_instruction: true, open_items: ["bots", "instructions"] }));
    expect(byId("coverage-skill-status-s1")!.textContent).toBe(enMessages.coverage.botInstructionHint);
  });

  describe("the instruction's skill in the library (HRP-1363)", () => {
    const LINK = "coverage-link-bot-skill-s1";
    beforeEach(() => {
      sections = { "bot-skills": "view" };
    });

    it.each(["ready", "generating", "failed", "none"] as const)("is linked while the instruction is %s", async (status) => {
      await renderPanel(step({ skill_status: status, bot_skill_id: "sk-1" }));
      expect(byId(LINK)!.getAttribute("href")).toBe("/bot-skills/sk-1");
      expect(byId(LINK)!.textContent).toBe(enMessages.coverage.openInBotSkills);
    });

    it("has no link where the step has none or the reader may not open it", async () => {
      await renderPanel(step({ skill_status: "ready", bot_skill_id: null }));
      expect(byId("coverage-btn-get-skill-s1")!.textContent).toBe(enMessages.coverage.openInstruction);
      expect(byId(LINK)).toBeNull();
    });

    it("has no link while Bot skills is closed to the reader: it would end on the dashboard", async () => {
      sections = { coverage: "view" };
      await renderPanel(step({ skill_status: "ready", bot_skill_id: "sk-1" }));
      expect(byId("coverage-btn-get-skill-s1")).not.toBeNull();
      expect(byId(LINK)).toBeNull();
    });
  });

  it("offers nothing where no bot fits", async () => {
    await renderPanel(step({ agent: NO_BOT, open_items: ["bots"] }));
    expect(byId("coverage-fitting-bots-s1")).toBeNull();
  });

  it("adds another bot of the step's role from the Change menu and puts it on the step", async () => {
    listAgents.mockResolvedValue({ items: [], total: 0 });
    registerAgent.mockResolvedValue({ id: "a-mistral" });
    updateStep.mockResolvedValue({ id: "s1" });
    await renderPanel(step());

    await click(byId("coverage-btn-change-bot-s1"));
    await click(byId("coverage-btn-change-bot-s1-option-add"));
    expect(updateStep).not.toHaveBeenCalled();
    const input = byId("coverage-btn-add-bot-s1-input") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "Mistral");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click(byId("coverage-btn-add-bot-s1-save"));

    expect(registerAgent).toHaveBeenCalledWith({ name: "Mistral", pack_id: DRAFTING });
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-mistral" });
    expect(byId("coverage-btn-add-bot-s1-dialog")).toBeNull();
  });

  it("offers in the add window only the bots of the step's role", async () => {
    // A bot of another role picked here would bring its role to the step.
    listAgents.mockResolvedValue({
      items: [agent("a-deepseek", "DeepSeek", DRAFTING), agent("a-parser", "Parser", "p-extraction")],
      total: 2,
    });
    await renderPanel(step());
    await click(byId("coverage-btn-change-bot-s1"));
    await click(byId("coverage-btn-change-bot-s1-option-add"));

    expect(byId("coverage-btn-add-bot-s1-agent-a-deepseek")).not.toBeNull();
    expect(byId("coverage-btn-add-bot-s1-agent-a-parser")).toBeNull();
  });

  it("keeps adding a bot to who may register bots", async () => {
    // Registering a bot is the section managers' (the registry's own right).
    await renderPanel(step(), { canEdit: true, canRegisterAgent: false });
    await click(byId("coverage-btn-change-bot-s1"));
    expect(byId("coverage-btn-change-bot-s1-option-a-deepseek")).not.toBeNull();
    expect(byId("coverage-btn-change-bot-s1-option-add")).toBeNull();
  });

  it("shows a reader only the name", async () => {
    await renderPanel(step(), { canEdit: false });

    expect(byId("coverage-step-bot-s1")!.textContent).toBe("Bot for this step: Claude");
    expect(byId("coverage-btn-change-bot-s1")).toBeNull();
  });

  it("puts a bot of the step's role on the step from \"I have a bot for this\"", async () => {
    listAgents.mockResolvedValue({ items: [agent("a-deepseek", "DeepSeek", DRAFTING)], total: 1 });
    updateStep.mockResolvedValue({ id: "s1" });
    await renderPanel(
      step({ agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting" }), open_items: ["bots"] }),
    );

    expect(byId("coverage-btn-change-bot-s1")).toBeNull();
    await click(byId("coverage-btn-use-agent-s1"));
    await click(byId("coverage-btn-use-agent-s1-agent-a-deepseek"));
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-deepseek" });
  });
});

function agent(id: string, name: string, packId: string, codes = ["P1", "P5"]): RegisteredAgent {
  return { id, name, pack_id: packId, primitive_overrides: [], effective_primitive_codes: codes, pack_code: null };
}

describe("\"I have a bot for this\" on a step", () => {
  const onRegistered = vi.fn();
  const stepsSaved = vi.fn();
  // DeepSeek lost P5 by hand: it does not cover the step, yet it is the role's.
  const DEEPSEEK = { ...agent("a-deepseek", "DeepSeek", DRAFTING, ["P1"]), primitive_overrides: [{ code: "P5", mode: "remove" as const }] };
  const PARSER = { ...agent("a-parser", "Parser", "p-extraction", ["P1", "P3"]), pack_code: "extraction" };

  beforeEach(() => {
    onRegistered.mockReset();
    stepsSaved.mockReset();
    listAgents.mockResolvedValue({ items: [DEEPSEEK, PARSER], total: 2 });
    registerAgent.mockResolvedValue({ id: "a-new" });
    updateStep.mockResolvedValue({ id: "s1" });
  });

  async function open(
    stepIds: string[],
    { rereads = true, ...extra }: { readyStepIds?: string[]; containerId?: string; packManual?: boolean; rereads?: boolean } = {},
  ) {
    // The page: what was saved has its rows read again.
    function Host() {
      const [rows, setRows] = useState<unknown>();
      const saved = (steps: WorkStep[]) => {
        stepsSaved(steps);
        if (!rereads) return;
        setRows(steps);
      };
      return (
        <InProcess canEdit canRegisterAgent stepsSaved={saved} rows={rows}>
          <RegisterAgentInline packId={DRAFTING} stepIds={stepIds} testId="use" onRegistered={onRegistered} {...extra} />
        </InProcess>
      );
    }
    await render(<Host />);
    await click(byId("use"));
  }
  /** The steps as `listSteps` answers: the id and the bot on it. */
  const stored = (bots: Record<string, string | null>) =>
    Object.entries(bots).map(([id, manual_agent_id]) => ({ id, manual_agent_id }));

  async function type(value: string) {
    const input = byId("use-input") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click(byId("use-save"));
  }

  it("puts a bot of the same role on the step and leaves its capabilities alone", async () => {
    await open(["s1"]);
    await click(byId("use-agent-a-deepseek"));

    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-deepseek" });
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.botLinked);
    expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
    expect(onRegistered).not.toHaveBeenCalled();
  });

  it("does the same for the role's bot typed by name", async () => {
    await open(["s1"]);
    await type(" deepseek");

    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-deepseek" });
    expect(registerAgent).not.toHaveBeenCalled();
  });

  it("names the role of a bot of another role, asks, and puts it on the step with that role", async () => {
    await open(["s1"]);
    expect(byId("use-agent-a-deepseek")!.textContent).toBe("DeepSeek");
    expect(byId("use-agent-a-parser")!.textContent).toBe(`Parser · ${EXTRACTION}`);
    await click(byId("use-agent-a-parser"));

    // HRP-1331: no ready instruction on the step, still a role change - asked
    // first, with no word about instructions.
    expect(updateStep).not.toHaveBeenCalled();
    expect(byId("use-dialog")!.textContent).toContain(`Change the AI role to ${EXTRACTION}?`);
    expect(byId("use-role-change")!.textContent).toContain(
      `Parser is a bot of the ${EXTRACTION} role. The AI role changes to ${EXTRACTION} on this step.`,
    );
    expect(byId("use-role-change")!.textContent).not.toContain("Ready instructions");
    await click(byId("use-role-change-confirm"));
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-parser", manual_pack_id: "p-extraction" });
  });

  it("asks before a bot of another role changes the role of a step with a ready instruction", async () => {
    await open(["s1"], { readyStepIds: ["s1"] });
    // The step's own role: nothing to ask.
    await click(byId("use-agent-a-deepseek"));
    expect(updateStep).toHaveBeenCalledTimes(1);

    await open(["s1"], { readyStepIds: ["s1"] });
    await click(byId("use-agent-a-parser"));
    expect(updateStep).toHaveBeenCalledTimes(1);
    const ask = byId("use-role-change")!;
    expect(byId("use-dialog")!.textContent).toContain(`Change the AI role to ${EXTRACTION}?`);
    expect(ask.textContent).toContain(`Parser is a bot of the ${EXTRACTION} role.`);
    expect(ask.textContent).toContain("Ready instructions (1) were written for another role");
    // Cancel goes back to the list; yes puts the bot with its role.
    await click([...ask.querySelectorAll("button")].find((b) => b.textContent === enMessages.coverage.cancel)!);
    expect(byId("use-role-change")).toBeNull();
    expect(updateStep).toHaveBeenCalledTimes(1);
    await type(" parser ");
    await click(byId("use-role-change-confirm"));
    expect(updateStep).toHaveBeenLastCalledWith("s1", { manual_agent_id: "a-parser", manual_pack_id: "p-extraction" });
    expect(byId("use-dialog")).toBeNull();
  });

  it("offers no bot without an AI role: it cannot stand on a step", async () => {
    listAgents.mockResolvedValue({ items: [DEEPSEEK, { ...PARSER, pack_id: null }], total: 2 });
    await open(["s1"]);

    expect(byId("use-agent-a-deepseek")).not.toBeNull();
    expect(byId("use-agent-a-parser")).toBeNull();
  });

  it("offers no bot of a role switched off: the step's PATCH would refuse it", async () => {
    listPacks.mockResolvedValue([{ id: DRAFTING }]);
    await open(["s1"]);

    expect(byId("use-agent-a-deepseek")).not.toBeNull();
    expect(byId("use-agent-a-parser")).toBeNull();
  });

  it("still offers the bots when the AI roles cannot be read", async () => {
    listPacks.mockRejectedValue(new Error("Network error"));
    await open(["s1"]);

    expect(byId("use-agent-a-deepseek")).not.toBeNull();
    expect(byId("use-agent-a-parser")).not.toBeNull();
  });

  it("keeps a role the company named: the name of another role's bot goes to the registry", async () => {
    registerAgent.mockRejectedValue(new Error("A bot with this name already exists."));
    await open(["s1"], { packManual: true });
    await type("Parser");

    expect(updateStep).not.toHaveBeenCalled();
    expect(registerAgent).toHaveBeenCalledWith({ name: "Parser", pack_id: DRAFTING });
    expect(toastError).toHaveBeenCalledWith("A bot with this name already exists.");
  });

  it("sends no bot without an AI role to the step, and asks no role change for it", async () => {
    listAgents.mockResolvedValue({ items: [DEEPSEEK, { ...PARSER, pack_id: null }], total: 2 });
    registerAgent.mockRejectedValue(new Error("A bot with this name already exists."));
    await open(["s1"], { readyStepIds: ["s1"] });
    await type("Parser");

    expect(byId("use-role-change")).toBeNull();
    expect(updateStep).not.toHaveBeenCalled();
    expect(registerAgent).toHaveBeenCalledWith({ name: "Parser", pack_id: DRAFTING });
  });

  it("treats a list of bots of another shape as no list", async () => {
    listAgents.mockResolvedValue({});
    await open(["s1"]);

    expect(byId("use-agent-a-deepseek")).toBeNull();
    await type("Mistral");
    expect(registerAgent).toHaveBeenCalledWith({ name: "Mistral", pack_id: DRAFTING });
  });

  it("sends the name of a bot of a role switched off to the step, not to the registry", async () => {
    listPacks.mockResolvedValue([{ id: DRAFTING }]);
    updateStep.mockRejectedValue(new Error("This AI role is not available."));
    await open(["s1"]);
    await type("Parser");
    // HRP-1331: a bot of another role - the role change is asked first.
    await click(byId("use-role-change-confirm"));

    // The registry would refuse the name (409); the step says why not.
    expect(registerAgent).not.toHaveBeenCalled();
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-parser", manual_pack_id: "p-extraction" });
    expect(toastError).toHaveBeenCalledWith("This AI role is not available.");
  });

  it("registers a new bot and puts it on the step", async () => {
    await open(["s1"]);
    await type("Mistral");

    expect(registerAgent).toHaveBeenCalledWith({ name: "Mistral", pack_id: DRAFTING });
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-new" });
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.botRegistered);
  });

  it("puts the bot just registered on the step when a retry follows a failed save", async () => {
    updateStep.mockRejectedValueOnce(new Error("Network error")).mockResolvedValueOnce({ id: "s1" });
    await open(["s1"]);
    await type("Mistral");

    // Registered, not on the step: said, the page reloads (the menu gets
    // the bot), the window stays with the bot among the known ones.
    expect(toastError).toHaveBeenCalledWith("Network error");
    expect(onRegistered).toHaveBeenCalledTimes(1);
    expect(byId("use-dialog")).not.toBeNull();
    expect(byId("use-agent-a-new")!.textContent).toBe("Mistral");

    // The same name again: no second registration (409), the save again.
    await click(byId("use-save"));
    expect(registerAgent).toHaveBeenCalledTimes(1);
    expect(updateStep).toHaveBeenCalledTimes(2);
    expect(updateStep).toHaveBeenLastCalledWith("s1", { manual_agent_id: "a-new" });
    expect(byId("use-dialog")).toBeNull();
    // The step saved this time: the page hears of it once, from the save.
    expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
    expect(onRegistered).toHaveBeenCalledTimes(1);
  });

  describe("for several steps (the AI roles guide)", () => {
    const THREE = ["s1", "s2", "s3"];
    /** The page's rows read at the press: the role's steps, no bot but these. */
    const standing = (bots: Record<string, string> = {}) =>
      getCoverage.mockResolvedValue({
        steps: THREE.map((id) =>
          step({ step_id: id, agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting", agent_id: bots[id] ?? null }) }),
        ),
      });
    beforeEach(() => {
      standing();
    });

    it("says how many steps get the bot before it starts, and the price where steps are billed", async () => {
      await open(THREE, { containerId: "c-1" });
      expect(byId("use-series")!.textContent).toBe(
        "The bot goes on 3 steps of this role that have no bot yet, one step edit each.",
      );

      stepEditCost = 0.5;
      await open(THREE, { containerId: "c-1" });
      expect(byId("use-series")!.textContent).toContain("It costs 1.5 credits. Connecting a new bot costs 1 credit more.");
      // One step is the panel's own edit: nothing to announce.
      await open(["s1"]);
      expect(byId("use-series")).toBeNull();
    });

    it("puts the bot on every step, read again at the press", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      await open(THREE, { containerId: "c-1" });
      await click(byId("use-agent-a-deepseek"));

      expect(listSteps).toHaveBeenCalledWith("c-1");
      expect(updateStep.mock.calls).toEqual(THREE.map((id) => [id, { manual_agent_id: "a-deepseek" }]));
      expect(toastSuccess).toHaveBeenCalledWith("Bot put on 3 steps.");
    });

    it("leaves alone a step another editor gave a bot in the meantime", async () => {
      // Read when the window opens, and again at the press.
      listSteps
        .mockResolvedValueOnce(stored({ s1: null, s2: null, s3: null }))
        .mockResolvedValue(stored({ s1: null, s2: "a-someone-elses", s3: null }));
      await open(THREE, { containerId: "c-1" });
      await type("Mistral");

      expect(registerAgent).toHaveBeenCalledTimes(1);
      expect(updateStep.mock.calls.map(([id]) => id)).toEqual(["s1", "s3"]);
      expect(toastSuccess).toHaveBeenCalledWith(
        "Bot put on 2 steps. Left alone: 1 step that got a bot in the meantime.",
      );
    });

    it("leaves alone a working bot of the role, though it was there when the window opened", async () => {
      // The guide drew s2 with no bot; another editor put DeepSeek there
      // before the window opened.
      listSteps.mockResolvedValue(stored({ s1: null, s2: "a-deepseek", s3: null }));
      standing({ s2: "a-deepseek" });
      await open(THREE, { containerId: "c-1" });
      await type("Mistral");

      expect(updateStep.mock.calls.map(([id]) => id)).toEqual(["s1", "s3"]);
      expect(toastSuccess).toHaveBeenCalledWith(
        "Bot put on 2 steps. Left alone: 1 step that got a bot in the meantime.",
      );
    });

    it("leaves alone any bot when the steps could not be read at the open", async () => {
      listSteps
        .mockRejectedValueOnce(new Error("Network error"))
        .mockResolvedValue(stored({ s1: null, s2: "a-switched-off", s3: null }));
      await open(THREE, { containerId: "c-1" });
      await click(byId("use-agent-a-deepseek"));

      expect(updateStep.mock.calls.map(([id]) => id)).toEqual(["s1", "s3"]);
      expect(toastSuccess).toHaveBeenCalledWith(
        "Bot put on 2 steps. Left alone: 1 step that got a bot in the meantime.",
      );
    });

    it("counts a step this window filled as the editor's own when another bot is picked", async () => {
      listSteps
        .mockResolvedValueOnce(stored({ s1: null, s2: null, s3: null }))
        .mockResolvedValueOnce(stored({ s1: null, s2: null, s3: null }))
        .mockResolvedValue(stored({ s1: "a-new", s2: null, s3: null }));
      updateStep.mockResolvedValueOnce({ id: "s1" }).mockRejectedValueOnce(new Error("Not enough credits."));
      await open(THREE, { containerId: "c-1" });
      await type("Mistral");
      expect(updateStep).toHaveBeenCalledTimes(2);

      standing({ s1: "a-new" });
      // Another bot after the stop: it goes on every step, the one this
      // window gave Mistral too - nothing another editor did.
      updateStep.mockResolvedValue({ id: "s" });
      await click(byId("use-agent-a-deepseek"));
      expect(updateStep.mock.calls.slice(2)).toEqual(THREE.map((id) => [id, { manual_agent_id: "a-deepseek" }]));
      expect(toastSuccess).toHaveBeenCalledWith("Bot put on 3 steps.");
    });

    it("leaves the steps that a person or code took, or that changed their role, since the guide was drawn", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      const free = (id: string, over: Partial<CoverageStep>) =>
        step({ step_id: id, agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting" }), ...over });
      getCoverage.mockResolvedValue({
        steps: [free("s1", { code_does: true, by_code: true }), free("s2", {}), free("s3", { verdict: "human", ai_step: false })],
      });
      await open(THREE, { containerId: "c-1" });
      await click(byId("use-agent-a-deepseek"));

      expect(updateStep.mock.calls.map(([id]) => id)).toEqual(["s2"]);
      expect(toastSuccess).toHaveBeenCalledWith(
        "Bot put on 1 step. Skipped: 2 steps that a person or code does now, or that changed their AI role.",
      );
    });

    it("takes no bot while the steps of a series that stopped are not read again", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      updateStep.mockResolvedValueOnce({ id: "s1" }).mockRejectedValueOnce(new Error("Not enough credits."));
      await open(THREE, { containerId: "c-1", rereads: false });
      await click(byId("use-agent-a-deepseek"));
      expect(byId("use-dialog")).not.toBeNull();
      expect((byId("use-agent-a-deepseek") as HTMLButtonElement).disabled).toBe(true);
    });

    it("registers nothing when the steps could not be read again", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      getCoverage.mockRejectedValueOnce(new Error("Network error"));
      await open(THREE, { containerId: "c-1" });
      await type("Mistral");
      expect(registerAgent).not.toHaveBeenCalled();
      expect(updateStep).not.toHaveBeenCalled();
      expect(toastError).toHaveBeenCalledExactlyOnceWith("Network error");
      expect((byId("use-input") as HTMLInputElement).value).toBe("Mistral");
    });

    it("counts the steps a code bot has taken, pressed again after a stop", async () => {
      listSteps.mockResolvedValue(stored({ s1: "a-deepseek", s2: null, s3: null }));
      const free = (id: string, over: Partial<CoverageStep> = {}) =>
        step({ step_id: id, agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting" }), ...over });
      const taken = makeAgent({ pack_id: DRAFTING, pack_code: "drafting", agent_id: "a-deepseek", agent_category: "code" });
      getCoverage.mockResolvedValue({ steps: [free("s1", { agent: taken, code_does: true }), free("s2"), free("s3")] });
      await open(THREE, { containerId: "c-1" });
      await click(byId("use-agent-a-deepseek"));

      expect(updateStep.mock.calls.map(([id]) => id)).toEqual(["s2", "s3"]);
      expect(toastSuccess).toHaveBeenCalledWith("Bot put on 3 steps.");
    });

    it("replaces a bot that was on a step before the window opened and does not stand there", async () => {
      // s2 keeps a switched-off bot, s3 one of another role: the guide lists
      // both as steps with no bot, and nobody touched them since.
      listSteps.mockResolvedValue(stored({ s1: null, s2: "a-switched-off", s3: "a-other-role" }));
      await open(THREE, { containerId: "c-1" });
      await click(byId("use-agent-a-deepseek"));

      expect(updateStep.mock.calls.map(([id]) => id)).toEqual(THREE);
      expect(toastSuccess).toHaveBeenCalledWith("Bot put on 3 steps.");
    });

    it("says how far it got when a step refuses, and goes on from there when pressed again", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      updateStep
        .mockResolvedValueOnce({ id: "s1" })
        .mockRejectedValueOnce(new Error("Not enough credits."))
        .mockResolvedValue({ id: "s" });
      await open(THREE, { containerId: "c-1" });
      await type("Mistral");

      // Registered, on one step of three - said, with the step's own reason.
      expect(updateStep).toHaveBeenCalledTimes(2);
      expect(toastError).toHaveBeenCalledWith(
        "The bot is on 1 of 3 steps; the rest are unchanged. Put it on again to finish them. Reason: Not enough credits.",
      );
      expect(toastSuccess).not.toHaveBeenCalled();
      // The page takes the step that was saved, in one go with the bot.
      expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
      expect(onRegistered).not.toHaveBeenCalled();
      expect(byId("use-dialog")).not.toBeNull();
      expect(byId("use-agent-a-new")!.textContent).toBe("Mistral");

      // Pressed again: the steps are read again, the one it is on is skipped.
      listSteps.mockResolvedValue(stored({ s1: "a-new", s2: null, s3: null }));
      standing({ s1: "a-new" });
      await click(byId("use-agent-a-new"));
      expect(registerAgent).toHaveBeenCalledTimes(1);
      expect(updateStep.mock.calls.slice(2).map(([id]) => id)).toEqual(["s2", "s3"]);
      expect(toastSuccess).toHaveBeenCalledWith("Bot put on 3 steps.");
      expect(stepsSaved).toHaveBeenCalledTimes(2);
      expect(onRegistered).not.toHaveBeenCalled();
      expect(byId("use-dialog")).toBeNull();
    });

    it("asks before a bot of another role takes the role's steps with no ready instruction, and says nothing of instructions (HRP-1331)", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      // A ready instruction of a step outside the series does not count.
      await open(THREE, { containerId: "c-1", readyStepIds: ["s9"] });
      await click(byId("use-agent-a-parser"));

      expect(updateStep).not.toHaveBeenCalled();
      expect(byId("use-dialog")!.textContent).toContain(`Change the AI role to ${EXTRACTION}?`);
      expect(byId("use-role-change")!.textContent).toContain(
        `Parser is a bot of the ${EXTRACTION} role. The AI role changes to ${EXTRACTION} on 3 steps.`,
      );
      expect(byId("use-role-change")!.textContent).not.toContain("Ready instructions");
      await click(byId("use-role-change-confirm"));
      expect(updateStep.mock.calls).toEqual(
        THREE.map((id) => [id, { manual_agent_id: "a-parser", manual_pack_id: "p-extraction" }]),
      );
    });

    it("counts the ready instructions of the role's steps before a bot of another role takes them", async () => {
      listSteps.mockResolvedValue(stored({ s1: null, s2: null, s3: null }));
      await open(THREE, { containerId: "c-1", readyStepIds: ["s1", "s3", "s9"] });
      await click(byId("use-agent-a-parser"));

      expect(updateStep).not.toHaveBeenCalled();
      expect(byId("use-role-change")!.textContent).toContain(
        `The AI role changes to ${EXTRACTION} on 3 steps. Ready instructions (2) were written for another role`,
      );
      await click(byId("use-role-change-confirm"));
      expect(updateStep.mock.calls).toEqual(
        THREE.map((id) => [id, { manual_agent_id: "a-parser", manual_pack_id: "p-extraction" }]),
      );
    });
  });
});

describe("the AI roles guide", () => {
  const own = (id: string, position: number, name: string) =>
    step({
      step_id: id,
      position,
      agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting", agent_id: `a-${name}`, agent_name: name, agent_manual: true }),
    });
  const noBot = (id: string, position: number) =>
    step({ step_id: id, position, agent: makeAgent({ pack_id: DRAFTING, pack_code: "drafting" }) });

  const renderGuide = (steps: CoverageStep[]) =>
    render(
      <InProcess canEdit canRegisterAgent>
        <AgentGuide steps={steps} packLabel={(code) => `pack:${code}`} onSkill={() => {}} />
      </InProcess>,
    );

  it("leaves out a step code does - from the roles, their count and the instructions (HRP-1324)", async () => {
    const coded = { ...own("s2", 2, "sync.py"), code_does: true };
    await renderGuide([own("s1", 1, "Claude"), coded, { ...own("s3", 3, "x"), agent: makeAgent({ pack_id: "p-coord", pack_code: "coordinator" }), code_name: "Python", code_does: true }]);

    expect(byId("coverage-guide-title")!.textContent).toBe("AI roles in this process (1)");
    expect(byId("coverage-guide-group-drafting-skills")!.textContent).toBe("Instructions: 0 of 1");
    expect(byId("coverage-guide-step-bot-s2")).toBeNull();
    expect(byId("coverage-guide-group-coordinator")).toBeNull();
    // Only code steps: no block at all.
    await renderGuide([coded]);
    expect(byId("coverage-guide")).toBeNull();
  });

  it("names each step's bot under the step, one bot on two steps too", async () => {
    await renderGuide([own("s1", 1, "Claude"), own("s2", 2, "DeepSeek"), own("s3", 3, "Claude")]);

    expect(byId("coverage-guide-group-drafting-agent")).toBeNull();
    expect(byId("coverage-guide-step-bot-s1")!.textContent).toBe("Bot for this step: Claude");
    expect(byId("coverage-guide-step-bot-s2")!.textContent).toBe("Bot for this step: DeepSeek");
    expect(byId("coverage-guide-step-bot-s3")!.textContent).toBe("Bot for this step: Claude");
  });

  it("says the role's bot is not named only while a step of it has no bot at all", async () => {
    listAgents.mockResolvedValue({ items: [agent("a-deepseek", "DeepSeek", DRAFTING)], total: 1 });
    listSteps.mockResolvedValue([
      { id: "s1", manual_agent_id: "a-DeepSeek" },
      { id: "s2", manual_agent_id: null },
      { id: "s3", manual_agent_id: null },
    ]);
    getCoverage.mockResolvedValue({ steps: [own("s1", 1, "DeepSeek"), noBot("s2", 2), noBot("s3", 3)] });
    updateStep.mockResolvedValue({ id: "s2" });
    await renderGuide([own("s1", 1, "DeepSeek"), noBot("s2", 2), noBot("s3", 3)]);
    expect(byId("coverage-guide-group-drafting-agent")!.textContent).toBe(enMessages.coverage.rolesGuideNoBot);
    // HRP-1325: named here, the bot goes on the role's steps that have none -
    // read again from the page's process at the press.
    await click(byId("coverage-guide-group-drafting-use-agent"));
    expect(byId("coverage-guide-group-drafting-use-agent-series")!.textContent).toContain("The bot goes on 2 steps");
    await click(byId("coverage-guide-group-drafting-use-agent-agent-a-deepseek"));
    expect(listSteps).toHaveBeenCalledWith("c-1");
    expect(updateStep.mock.calls).toEqual([
      ["s2", { manual_agent_id: "a-deepseek" }],
      ["s3", { manual_agent_id: "a-deepseek" }],
    ]);

    await renderGuide([own("s1", 1, "DeepSeek"), own("s2", 2, "Mistral")]);
    expect(byId("coverage-guide-group-drafting-agent")).toBeNull();
    expect(byId("coverage-guide-group-drafting-use-agent")).toBeNull();
    expect(byId("coverage-guide-step-bot-s2")!.textContent).toBe("Bot for this step: Mistral");
  });
});
