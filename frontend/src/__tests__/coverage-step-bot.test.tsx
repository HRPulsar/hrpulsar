// @vitest-environment jsdom
//
// HRP-1291: a bot of the step's AI role put on one step. The panel names the
// step's bot and offers the role's other bots and the role's own back; "I
// have a bot for this" puts a bot of the same role on the step instead of
// teaching it the step's codes; the AI roles guide names a role's bots apart
// from the steps' own, as the bot kit's README does.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { CoverageBot, CoverageStep, RegisteredAgent } from "@/lib/api/work";

const listAgents = vi.fn();
const getAgent = vi.fn();
const setAgentPrimitives = vi.fn();
const registerAgent = vi.fn();
const updateStep = vi.fn();
const toastSuccess = vi.fn();
const toastError = vi.fn();

// A cold run on a loaded machine takes longer than the 5 s default.
vi.setConfig({ testTimeout: 15_000 });
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { listAgents, getAgent, setAgentPrimitives, registerAgent, updateStep },
}));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError } }));
vi.mock("@/components/subject-area-select", () => ({ SubjectAreaSelect: () => null }));

const { RegisterAgentInline } = await import("@/components/coverage/register-agent-inline");
const { StepPanel } = await import("@/components/coverage/step-panel");
const { AgentGuide, agentGroups } = await import("@/components/coverage/agent-guide");

const DRAFTING = "p-drafting";
const BOTS: CoverageBot[] = [
  { agent_id: "a-claude", name: "Claude", pack_id: DRAFTING },
  { agent_id: "a-deepseek", name: "DeepSeek", pack_id: DRAFTING },
  { agent_id: "a-parser", name: "Parser", pack_id: "p-extraction" },
];

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return {
    step_id: "s1",
    position: 1,
    title: "Draft the reply",
    state: "accepted",
    codes: ["P1", "P5"],
    required_codes: ["P1", "P5"],
    in_scope: true,
    mode: "draft_then_review",
    quality: "strong",
    verdict: "agent",
    agent: { pack_id: DRAFTING, pack_code: "drafting", agent_id: "a-claude", agent_name: "Claude", agent_manual: false },
    human: null,
    human_backup: false,
    executors: [],
    accountable: null,
    needs_accountable: false,
    gap_label: null,
    hours_per_year: null,
    hire_need: null,
    skill_status: "none",
    tentative: false,
    review_human_share: 50,
    todo: null,
    ...over,
  };
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  for (const fn of [listAgents, getAgent, setAgentPrimitives, registerAgent, updateStep, toastSuccess, toastError])
    fn.mockReset();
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
  const onOverride = vi.fn();
  beforeEach(() => onOverride.mockReset());

  const renderPanel = (
    row: CoverageStep,
    { canEdit = true, canRegisterAgent, bots = BOTS }: { canEdit?: boolean; canRegisterAgent?: boolean; bots?: CoverageBot[] } = {},
  ) =>
    render(
      <StepPanel
        row={row}
        ctx={{ candidates: new Set(), botsRequired: true }}
        canEdit={canEdit}
        canOpenHireNeed={false}
        canRegisterAgent={canRegisterAgent ?? canEdit}
        capabilityLabel={(code) => code}
        packs={null}
        bots={bots}
        onLoadPacks={() => {}}
        onClose={() => {}}
        onSkill={() => {}}
        onHire={() => {}}
        onAssign={() => {}}
        onGrounds={() => {}}
        onEditHours={() => {}}
        onOverride={onOverride}
        onSaved={() => {}}
        onChanged={() => {}}
      />,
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
    // The role's own bot is on the step: nothing to return to.
    expect(byId("coverage-btn-change-bot-s1-reset")).toBeNull();
    await click(byId("coverage-btn-change-bot-s1-option-a-deepseek"));
    expect(onOverride).toHaveBeenLastCalledWith({ manual_agent_id: "a-deepseek" });
  });

  it("returns a bot put on the step to the role's default", async () => {
    await renderPanel(
      step({ agent: { pack_id: DRAFTING, pack_code: "drafting", agent_id: "a-deepseek", agent_name: "DeepSeek", agent_manual: true } }),
    );

    expect(byId("coverage-step-bot-s1")!.textContent).toContain("Bot for this step: DeepSeek");
    await click(byId("coverage-btn-change-bot-s1"));
    const reset = byId("coverage-btn-change-bot-s1-reset")!;
    expect(reset.textContent).toBe(`Default for ${enMessages.reference.agentPack.drafting.label}`);
    await click(reset);
    expect(onOverride).toHaveBeenLastCalledWith({ manual_agent_id: null });
  });

  it("offers no way back where the bot put on the step is the role's only one", async () => {
    // The default would be the same bot: "Default for Drafting" changes nothing.
    await renderPanel(
      step({ agent: { pack_id: DRAFTING, pack_code: "drafting", agent_id: "a-claude", agent_name: "Claude", agent_manual: true } }),
      { bots: BOTS.filter((b) => b.agent_id !== "a-deepseek") },
    );
    await click(byId("coverage-btn-change-bot-s1"));
    expect(byId("coverage-btn-change-bot-s1-option-a-claude")).not.toBeNull();
    expect(byId("coverage-btn-change-bot-s1-reset")).toBeNull();
  });

  it("adds another bot of the step's role from the Change menu and puts it on the step", async () => {
    listAgents.mockResolvedValue({ items: [], total: 0 });
    registerAgent.mockResolvedValue({ id: "a-mistral" });
    updateStep.mockResolvedValue({ id: "s1" });
    await renderPanel(step());

    await click(byId("coverage-btn-change-bot-s1"));
    await click(byId("coverage-btn-change-bot-s1-option-add"));
    expect(onOverride).not.toHaveBeenCalled();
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
    // A bot of another role picked here would learn the step's codes and
    // could take the step's role with it (HRP-1199's path).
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
    await renderPanel(step({ agent: { pack_id: DRAFTING, pack_code: "drafting", agent_id: null, agent_name: null } }));

    expect(byId("coverage-btn-change-bot-s1")).toBeNull();
    await click(byId("coverage-btn-use-agent-s1"));
    await click(byId("coverage-btn-use-agent-s1-agent-a-deepseek"));
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-deepseek" });
    expect(setAgentPrimitives).not.toHaveBeenCalled();
  });
});

function agent(id: string, name: string, packId: string, codes = ["P1", "P5"]): RegisteredAgent {
  return { id, name, pack_id: packId, primitive_overrides: [], effective_primitive_codes: codes };
}

describe("\"I have a bot for this\" on a step", () => {
  const onRegistered = vi.fn();
  // DeepSeek lost P5 by hand: it does not cover the step, yet it is the role's.
  const DEEPSEEK = { ...agent("a-deepseek", "DeepSeek", DRAFTING, ["P1"]), primitive_overrides: [{ code: "P5", mode: "remove" as const }] };
  const PARSER = agent("a-parser", "Parser", "p-extraction", ["P1", "P3"]);

  beforeEach(() => {
    onRegistered.mockReset();
    listAgents.mockResolvedValue({ items: [DEEPSEEK, PARSER], total: 2 });
    getAgent.mockImplementation(async (id: string) => (id === PARSER.id ? PARSER : DEEPSEEK));
    setAgentPrimitives.mockResolvedValue(PARSER);
    registerAgent.mockResolvedValue({ id: "a-new" });
    updateStep.mockResolvedValue({ id: "s1" });
  });

  async function open(stepId?: string) {
    await render(
      <RegisterAgentInline
        packId={DRAFTING}
        codes={["P1", "P5"]}
        stepId={stepId}
        testId="use"
        onRegistered={onRegistered}
      />,
    );
    await click(byId("use"));
  }

  async function type(value: string) {
    const input = byId("use-input") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await click(byId("use-save"));
  }

  it("puts a bot of the same role on the step and leaves its capabilities alone", async () => {
    await open("s1");
    await click(byId("use-agent-a-deepseek"));

    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-deepseek" });
    expect(getAgent).not.toHaveBeenCalled();
    expect(setAgentPrimitives).not.toHaveBeenCalled();
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.botLinked);
    expect(onRegistered).toHaveBeenCalled();
  });

  it("does the same for the role's bot typed by name", async () => {
    await open("s1");
    await type(" deepseek");

    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-deepseek" });
    expect(setAgentPrimitives).not.toHaveBeenCalled();
    expect(registerAgent).not.toHaveBeenCalled();
  });

  it("teaches a bot of another role the step's codes, as before", async () => {
    await open("s1");
    await click(byId("use-agent-a-parser"));

    expect(setAgentPrimitives).toHaveBeenCalledWith("a-parser", [{ code: "P5", mode: "add" }]);
    expect(updateStep).not.toHaveBeenCalled();
  });

  it("registers a new bot and puts it on the step", async () => {
    await open("s1");
    await type("Mistral");

    expect(registerAgent).toHaveBeenCalledWith({ name: "Mistral", pack_id: DRAFTING });
    expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-new" });
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.botRegistered);
  });

  it("puts the bot just registered on the step when a retry follows a failed save", async () => {
    updateStep.mockRejectedValueOnce(new Error("Network error")).mockResolvedValueOnce({ id: "s1" });
    await open("s1");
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
  });

  it("without a step (the AI roles guide) binds by codes as before", async () => {
    await open();
    await click(byId("use-agent-a-deepseek"));
    await open();
    await type("Mistral");

    expect(setAgentPrimitives).toHaveBeenCalledWith("a-deepseek", [{ code: "P5", mode: "add" }]);
    expect(updateStep).not.toHaveBeenCalled();
  });
});

describe("the AI roles guide", () => {
  const own = (id: string, position: number, name: string) =>
    step({
      step_id: id,
      position,
      agent: { pack_id: DRAFTING, pack_code: "drafting", agent_id: `a-${name}`, agent_name: name, agent_manual: true },
    });
  const roleBot = (id: string, position: number) => step({ step_id: id, position });
  const noBot = (id: string, position: number) =>
    step({ step_id: id, position, agent: { pack_id: DRAFTING, pack_code: "drafting", agent_id: null, agent_name: null } });

  const renderGuide = (steps: CoverageStep[]) =>
    render(
      <AgentGuide
        steps={steps}
        canEdit
        canRegisterAgent
        packLabel={(code) => `pack:${code}`}
        onSkill={() => {}}
        onChanged={() => {}}
      />,
    );

  it("names the role's bots, not the ones put on a step", () => {
    const [group] = agentGroups([roleBot("s1", 1), own("s2", 2, "DeepSeek")]);
    expect(group.agentNames).toEqual(["Claude"]);
  });

  it("names a step's own bot under the step, unless the role's line has it", async () => {
    await renderGuide([roleBot("s1", 1), own("s2", 2, "DeepSeek"), own("s3", 3, "Claude")]);

    expect(byId("coverage-guide-group-drafting-agent")!.textContent).toBe("Your bot: Claude");
    expect(byId("coverage-guide-step-bot-s2")!.textContent).toBe("Bot for this step: DeepSeek");
    expect(byId("coverage-guide-step-bot-s3")).toBeNull();
    expect(byId("coverage-guide-step-bot-s1")).toBeNull();
  });

  it("says the role's bot is not named only while a step of it has no bot at all", async () => {
    await renderGuide([own("s1", 1, "DeepSeek"), noBot("s2", 2)]);
    expect(byId("coverage-guide-group-drafting-agent")!.textContent).toBe(enMessages.coverage.rolesGuideNoBot);
    expect(byId("coverage-guide-group-drafting-use-agent")).not.toBeNull();

    await renderGuide([own("s1", 1, "DeepSeek"), own("s2", 2, "Mistral")]);
    expect(byId("coverage-guide-group-drafting-agent")).toBeNull();
    expect(byId("coverage-guide-group-drafting-use-agent")).toBeNull();
    expect(byId("coverage-guide-step-bot-s2")!.textContent).toBe("Bot for this step: Mistral");
  });
});
