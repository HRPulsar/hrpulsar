// @vitest-environment jsdom
//
// HRP-1407: a bot named for one step is offered to the process's other steps
// of its role that have no bot - from "Put on this step", from a bot named
// before and from a new name in "I have a bot for this". The page here keeps
// a small process the way the API does: a PATCH changes the stored step, and
// the rows are read again once after a save. One test a row of the ticket's
// tables of states.

import { NextIntlClientProvider } from "next-intl";
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeStep, makeWorkStep } from "./coverage-step-factory";
import type { CoverageBot, CoverageStep, RegisteredAgent, StepPatch, WorkStep } from "@/lib/api/work";

const listAgents = vi.fn();
const listPacks = vi.fn();
const listSteps = vi.fn();
const getCoverage = vi.fn();
const registerAgent = vi.fn();
const updateStep = vi.fn();
const toastSuccess = vi.fn();
const toastError = vi.fn();
/** The price list; null - a build with no billing. */
let prices: Record<string, number> | null = null;

vi.setConfig({ testTimeout: 15_000 });
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { getCoverage, listAgents, listPacks, listSteps, registerAgent, updateStep },
}));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError } }));
vi.mock("@/hooks/use-cost-confirmation", () => ({
  useCostConfirmation: (action: string) => ({ cost: prices?.[action] ?? null }),
}));
vi.mock("@/components/subject-area-select", () => ({ SubjectAreaSelect: () => null }));

const { StepPanel } = await import("@/components/coverage/step-panel");
const { useSaveStep } = await import("@/components/coverage/process-context");
const { InProcess } = await import("./coverage-process-harness");

const DRAFTING = "p-drafting";
const EXTRACTION = "p-extraction";
const CODE: Record<string, string> = { [DRAFTING]: "drafting", [EXTRACTION]: "extraction" };
const DRAFTING_LABEL = enMessages.reference.agentPack.drafting.label;
const EXTRACTION_LABEL = enMessages.reference.agentPack.extraction.label;
const CLAUDE: CoverageBot = { agent_id: "a-claude", name: "Claude", pack_id: DRAFTING, pack_code: "drafting" };
const PARSER: CoverageBot = { agent_id: "a-parser", name: "Parser", pack_id: EXTRACTION, pack_code: "extraction" };

const role = (packId = DRAFTING, over = {}) => makeAgent({ pack_id: packId, pack_code: CODE[packId], ...over });
/** An AI step of the role with no bot on it. */
const free = (id: string, over: Partial<CoverageStep> = {}) =>
  makeStep({ step_id: id, title: id, agent: role(), open_items: ["bots"] }, over);
const current = (over: Partial<CoverageStep> = {}) => free("s1", { fitting_bot_ids: ["a-claude"], ...over });
const NO_ROLE = { verdict: "gap", ai_step: false, hours_lane: "people", agent: null } as const;

// --- the process, as the API keeps it -----------------------------------------------

let rows: CoverageStep[];
let stored: Map<string, string | null>;
let bots: CoverageBot[];
let reads: number;
/** The bots put here are code: a step with one is code's (HRP-1324). */
let codeBots = false;
/** The page's reading of the rows, on its way: null - it lands at once. */
let reading: (() => void)[] | null = null;

/** Another editor's hand on a step, the page none the wiser. */
function elsewhere(id: string, over: Partial<CoverageStep>, bot: string | null = null) {
  rows = rows.map((row) => (row.step_id === id ? { ...row, ...over } : row));
  stored.set(id, bot);
}

/** `before` - bots stored on steps that do not stand there. */
function processOf(steps: CoverageStep[], before: Record<string, string> = {}) {
  rows = steps;
  stored = new Map(steps.map((s) => [s.step_id, before[s.step_id] ?? s.agent?.agent_id ?? null]));
}

function save(id: string, patch: StepPatch): WorkStep {
  if (!stored.has(id)) throw new Error("Step not found.");
  if (patch.manual_agent_id !== undefined) stored.set(id, patch.manual_agent_id);
  rows = rows.map((row) => {
    if (row.step_id !== id) return row;
    const packId = patch.manual_pack_id ?? row.agent?.pack_id ?? DRAFTING;
    const bot = patch.manual_agent_id ?? null;
    const agent = role(packId, { agent_id: bot, agent_name: bot, agent_category: codeBots ? "code" : null });
    return { ...row, ai_step: true, agent, code_does: codeBots, fitting_bot_ids: [] };
  });
  return makeWorkStep({ id, manual_agent_id: stored.get(id) });
}
const storedSteps = () => [...stored].map(([id, manual_agent_id]) => makeWorkStep({ id, manual_agent_id }));

/** Another view of the page: it changes the role of s3. */
function OtherView() {
  const saveStep = useSaveStep();
  return <button data-testid="other-view" onClick={() => void saveStep("s3", { manual_pack_id: EXTRACTION })} />;
}

function Page({ canEdit = true, canRegisterAgent = canEdit }: { canEdit?: boolean; canRegisterAgent?: boolean }) {
  const [steps, setSteps] = useState(rows);
  const [copy, setCopy] = useState(storedSteps);
  const saved = (steps: WorkStep[]) => {
    setCopy((prev) => prev.map((s) => steps.find((x) => x.id === s.id) ?? s));
    reload();
  };
  const reload = () => {
    reads += 1;
    if (reading) reading.push(() => setSteps(rows));
    else setSteps(rows);
  };
  return (
    <InProcess
      canEdit={canEdit}
      canRegisterAgent={canRegisterAgent}
      reload={reload}
      rows={steps}
      stepsSaved={saved}
    >
      <OtherView />
      <StepPanel
        row={steps[0]}
        capabilityLabel={(code) => code}
        packs={null}
        bots={bots}
        steps={steps}
        stored={copy}
        onLoadPacks={() => {}}
        onClose={() => {}}
        onSkill={() => {}}
        onHire={() => {}}
        onAssign={() => {}}
        onGrounds={() => {}}
        onEditHours={() => {}}
      />
    </InProcess>
  );
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  for (const fn of [getCoverage, listAgents, listPacks, listSteps, registerAgent, updateStep, toastSuccess, toastError])
    fn.mockReset();
  prices = null;
  codeBots = false;
  reading = null;
  bots = [CLAUDE, PARSER];
  reads = 0;
  const registered = (bot: CoverageBot): RegisteredAgent => ({
    id: bot.agent_id,
    name: bot.name,
    pack_id: bot.pack_id,
    pack_code: bot.pack_code,
    primitive_overrides: [],
    effective_primitive_codes: [],
  });
  // Parser first: the step's role puts Claude before it all the same.
  listAgents.mockImplementation(async () => ({ items: [registered(PARSER), registered(CLAUDE)], total: 2 }));
  listPacks.mockResolvedValue([{ id: DRAFTING }, { id: EXTRACTION }]);
  listSteps.mockImplementation(async () => storedSteps());
  getCoverage.mockImplementation(async () => ({ steps: rows }));
  registerAgent.mockResolvedValue({ id: "a-new" });
  updateStep.mockImplementation(async (id: string, patch: StepPatch) => save(id, patch));
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
async function click(id: string) {
  const el = byId(id);
  expect(el, id).toBeTruthy();
  await act(async () => el!.click());
}
async function show(props: { canEdit?: boolean; canRegisterAgent?: boolean } = {}) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <Page {...props} />
      </NextIntlClientProvider>,
    );
  });
}
const USE = "coverage-btn-use-agent-s1";
const PUT = "coverage-btn-put-bot-s1-a-claude";
const ASK = "coverage-bot-series-ask";
const ALL = "coverage-bot-series-all";
const ONE = "coverage-bot-series-one";
const nameField = () => byId(`${USE}-input`) as HTMLInputElement;
async function typeName(value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(nameField(), value);
    nameField().dispatchEvent(new Event("input", { bubbles: true }));
  });
  await click(`${USE}-save`);
}
const patches = () => updateStep.mock.calls;

/** The three ways a bot is named for the panel's step: how, the bot's id, and
 * what is said when it is put on that step alone. */
const CASES: [string, () => Promise<void>, string, string | null][] = [
  [
    "a bot named before",
    async () => {
      await click(USE);
      await click(`${USE}-agent-a-claude`);
    },
    "a-claude",
    enMessages.coverage.botLinked,
  ],
  [
    "a new name",
    async () => {
      await click(USE);
      await typeName("Mistral");
    },
    "a-new",
    enMessages.coverage.botRegistered,
  ],
  ["Put on this step", () => click(PUT), "a-claude", null],
];

describe("which steps the question is about", () => {
  const COUNTED: [string, CoverageStep][] = [
    ["of the role by its codes, no bot", free("s2")],
    ["of the role by hand, no bot", free("s2", { agent: role(DRAFTING, { pack_manual: true }) })],
  ];
  // Neither stands on the step, whoever names the bot and with whatever right:
  // one switched off, and one of a role the step is no longer of.
  it.each(CASES.flatMap(([how, name, bot]) => ["a-switched-off", "a-parser"].map((left) => [how, left, name, bot] as const)))(
    "%s: a step that stores %s, which does not stand there, gets the bot",
    async (how, left, name, bot) => {
      processOf([current(), free("s2")], { s2: left });
      await show({ canRegisterAgent: how !== "Put on this step" });
      await name();
      expect(byId(ASK)!.textContent).toContain("has 1 more step without a bot in this process.");
      await click(ALL);
      expect(patches()).toEqual(["s1", "s2"].map((id) => [id, { manual_agent_id: bot }]));
      expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 2 steps.");
    },
  );

  it.each(COUNTED)("a step %s is one of them, and gets the bot", async (_, other) => {
    processOf([current(), other]);
    await show();
    await click(PUT);

    expect(byId(ASK)!.textContent).toContain("has 1 more step without a bot in this process.");
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1", "s2"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 2 steps.");
  });

  const LEFT_OUT: [string, CoverageStep][] = [
    ["with a bot of its own", free("s2", { agent: role(DRAFTING, { agent_id: "a-deepseek" }) })],
    ["a person is named to do", free("s2", { verdict: "human", ai_step: false })],
    ["code does", free("s2", { code_does: true, by_code: true })],
    ["with no AI role", free("s2", NO_ROLE)],
    ["of another role", free("s2", { agent: role(EXTRACTION) })],
    [
      "kept with people",
      free("s2", { mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false }),
    ],
    [
      "out of scope",
      free("s2", { in_scope: false, verdict: "out_of_scope", mode: null, lane: "people", hours_lane: "people", ai_step: false, agent: null }),
    ],
    [
      "nobody classified",
      free("s2", { in_scope: false, verdict: "unclassified", mode: null, lane: null, hours_lane: null, ai_step: false, agent: null }),
    ],
  ];
  it.each(LEFT_OUT)("a step %s is not: nothing is asked", async (_, other) => {
    processOf([current(), other]);
    await show();
    await click(PUT);

    expect(byId(ASK)).toBeNull();
    expect(patches()).toEqual([["s1", { manual_agent_id: "a-claude" }]]);
    expect(listSteps).not.toHaveBeenCalled();
  });

  it.each(CASES)("%s: alone in its role, the step gets the bot as before", async (_, name, bot, said) => {
    processOf([current()]);
    await show();
    await name();

    expect(byId(ASK)).toBeNull();
    expect(patches()).toEqual([["s1", { manual_agent_id: bot }]]);
    expect(toastSuccess.mock.calls).toEqual(said ? [[said]] : []);
    expect(reads).toBe(1);
  });
});

describe.each(CASES)("the question, for %s", (_, name, bot, said) => {
  beforeEach(async () => {
    processOf([current(), free("s2"), free("s3"), free("s4")]);
    prices = { "work_step.update": 0.5, "ai_agent.create": 1 };
    await show();
    await name();
  });

  it("names the role and how many steps, and no price, before anything is done", async () => {
    const text = byId(ASK)!.textContent!;
    expect(text).toContain("Put this bot on the other steps of this role too?");
    expect(text).toContain(`The AI role “${DRAFTING_LABEL}” has 3 more steps without a bot in this process.`);
    expect(text).not.toContain("credit");
    expect(registerAgent).not.toHaveBeenCalled();
    expect(updateStep).not.toHaveBeenCalled();
  });

  it("takes no answer while another of its steps is being changed, and asks again by what came of it", async () => {
    let land = () => {};
    updateStep.mockImplementationOnce(
      (id: string, patch: StepPatch) => new Promise((resolve) => (land = () => resolve(save(id, patch)))),
    );
    reading = [];
    const off = () => [ALL, ONE].map((id) => (byId(id) as HTMLButtonElement).disabled);
    await click("other-view");
    expect(off()).toEqual([true, true]);
    // Saved, and the rows are from before it.
    await act(async () => land());
    expect(off()).toEqual([true, true]);
    await act(async () => reading!.splice(0).forEach((read) => read()));
    expect(off()).toEqual([false, false]);
    expect(byId(ASK)!.textContent).toContain("has 2 more steps without a bot in this process.");
    reading = null;
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s3", "s1", "s2", "s4"]);
  });

  it("is not pressed again after a stop before the rows are read again", async () => {
    updateStep.mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch)).mockRejectedValueOnce(new Error("Not enough credits."));
    reading = [];
    await click(ALL);
    // "Put" keeps the question, the window gives the bots back: neither is on.
    const again = byId(said ? `${USE}-agent-${bot}` : ALL) as HTMLButtonElement;
    expect(again.disabled).toBe(true);
    await act(async () => reading!.splice(0).forEach((read) => read()));
    expect(again.disabled).toBe(false);
    if (said) await act(async () => again.click());
    expect(byId(ASK)!.textContent).toContain("has 3 more steps without a bot in this process.");
  });

  it("Only this step: one PATCH, said as before", async () => {
    await click(ONE);
    expect(patches()).toEqual([["s1", { manual_agent_id: bot }]]);
    expect(toastSuccess.mock.calls).toEqual(said ? [[said]] : []);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("Put on all: this step first, the rest in turn, the page read once", async () => {
    await click(ALL);
    expect(patches()).toEqual(["s1", "s2", "s3", "s4"].map((id) => [id, { manual_agent_id: bot }]));
    expect(listSteps).toHaveBeenCalledExactlyOnceWith("c-1");
    expect(getCoverage).toHaveBeenCalledExactlyOnceWith("c-1");
    expect(reads).toBe(1);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 4 steps.");
    expect(registerAgent).toHaveBeenCalledTimes(bot === "a-new" ? 1 : 0);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("takes the keyboard to its title, and again after an answer that failed", async () => {
    const title = () => byId(ASK)!.querySelector("h2");
    // A window opening takes the keyboard on the next frame.
    await vi.waitFor(() => expect(document.activeElement).toBe(title()));
    updateStep.mockRejectedValueOnce(new Error("Not enough credits."));
    byId(ALL)!.focus();
    await click(ALL);
    // The window gives its form back, "Put" keeps the question.
    expect(document.activeElement).toBe(said ? nameField() : title());
  });

  const CLOSED: [string, () => void][] = [
    ["Esc", () => document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))],
    ["the cross", () => document.querySelector<HTMLElement>('[data-slot="dialog-close"]')!.click()],
  ];
  it.each(CLOSED)("%s: nothing is done, and the window gives its form back", async (_how, close) => {
    await act(async () => close());

    expect(byId(ASK)).toBeNull();
    for (const call of [updateStep, registerAgent, listSteps, getCoverage, toastSuccess, toastError]) expect(call).not.toHaveBeenCalled();
    if (said) {
      expect(byId(`${USE}-dialog`)).not.toBeNull();
      expect(nameField().value).toBe(bot === "a-new" ? "Mistral" : "");
    } else expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("takes one answer: both buttons are off and the window stays until the series ends", async () => {
    const land: (() => void)[] = [];
    updateStep.mockImplementation((id: string, patch: StepPatch) => new Promise((resolve) => land.push(() => resolve(save(id, patch)))));
    await click(ALL);
    expect([ALL, ONE].map((id) => (byId(id) as HTMLButtonElement).disabled)).toEqual([true, true]);
    await click(ALL);
    await act(async () => document.querySelector<HTMLElement>('[data-slot="dialog-close"]')!.click());
    expect(byId(ASK)).not.toBeNull();
    expect(updateStep).toHaveBeenCalledTimes(1);
    for (let n = 0; n < 4; n += 1) await act(async () => land[n]());
    expect(patches().map(([id]) => id)).toEqual(["s1", "s2", "s3", "s4"]);
    expect(byId(ASK)).toBeNull();
  });

  it("leaves another editor's bot on a step, put there while the question was open", async () => {
    // One nobody here has heard of: registered since the page was read.
    stored.set("s3", "a-someone-elses");
    await click(ALL);

    expect(patches().map(([id]) => id)).toEqual(["s1", "s2", "s4"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(
      "Bot put on 3 steps. Left alone: 1 step that got a bot in the meantime.",
    );
  });

  it("puts the bot on this step though another editor gave it one", async () => {
    stored.set("s1", "a-someone-elses");
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1", "s2", "s3", "s4"]);
  });

  // The question was open; the page shows them as they were.
  const GONE: [string, Partial<CoverageStep>][] = [
    ["a person was named to do", { verdict: "human", ai_step: false, hours_lane: "people" }],
    ["is code's now", { code_does: true, by_code: true }],
    ["changed its AI role", { agent: role(EXTRACTION) }],
    ["changed its AI role and got that role's bot", { agent: role(EXTRACTION, { agent_id: "a-parser" }) }],
    ["is kept with people now", { mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false }],
    ["went out of scope", { in_scope: false, verdict: "out_of_scope", mode: null, ai_step: false, agent: null }],
  ];
  it.each(GONE)("leaves a step that %s, charges nothing for it, says so, and goes on", async (_, over) => {
    elsewhere("s3", over, over.agent?.agent_id ?? null);
    await click(ALL);

    expect(patches().map(([id]) => id)).toEqual(["s1", "s2", "s4"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(
      "Bot put on 3 steps. Skipped: 1 step that a person or code does now, or that changed its AI role.",
    );
    expect(toastError).not.toHaveBeenCalled();
  });

  it("names both kinds it left, and puts the bot on this step though no other is left", async () => {
    elsewhere("s2", { agent: role(DRAFTING, { agent_id: "a-someone-elses" }) }, "a-someone-elses");
    elsewhere("s3", { code_does: true, by_code: true });
    elsewhere("s4", { verdict: "human", ai_step: false });
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(
      "Bot put on 1 step. Left alone: 1 step that got a bot in the meantime. " +
        "Skipped: 2 steps that a person or code does now, or that changed their AI role.",
    );
  });

  it("names the steps it left also when it stops, and once more when the rest is done", async () => {
    elsewhere("s2", { agent: role(DRAFTING, { agent_id: "a-someone-elses" }) }, "a-someone-elses");
    elsewhere("s3", { verdict: "human", ai_step: false });
    updateStep.mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch)).mockRejectedValueOnce(new Error("Not enough credits"));
    await click(ALL);
    const LEFT =
      "Left alone: 1 step that got a bot in the meantime. " +
      "Skipped: 1 step that a person or code does now, or that changed its AI role.";
    expect(toastError).toHaveBeenCalledExactlyOnceWith(
      `${LEFT} The bot is on 1 of 2 steps; the rest are unchanged. Put it on again to finish them. Reason: Not enough credits`,
    );

    // The page read again: neither is among the steps asked about any more.
    if (said) await click(`${USE}-agent-${bot}`);
    expect(byId(ASK)!.textContent).toContain("has 1 more step without a bot in this process.");
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1", "s4", "s4"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(`Bot put on 2 steps. ${LEFT}`);
  });

  it.each([["the steps", listSteps], ["the coverage", getCoverage]])("puts nothing when %s could not be read again", async (_, read) => {
    read.mockRejectedValueOnce(new Error("Network error"));
    await click(ALL);
    expect(updateStep).not.toHaveBeenCalled();
    // Nor is a new name registered, and paid for, for nothing.
    expect(registerAgent).not.toHaveBeenCalled();
    expect(toastError).toHaveBeenCalledExactlyOnceWith("Network error");
    expect(byId(said ? `${USE}-dialog` : ASK)).not.toBeNull();
  });

  it("skips a step deleted in the meantime", async () => {
    stored.delete("s2");
    rows = rows.filter((row) => row.step_id !== "s2");
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1", "s3", "s4"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 3 steps.");
  });

  it("touches no other step when this one is refused - a bot switched off, a role changed", async () => {
    updateStep.mockRejectedValue(new Error("This bot cannot stand on the step."));
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1"]);
    expect(toastError).toHaveBeenCalledExactlyOnceWith(expect.stringContaining("is on 0 of 4 steps; the rest are unchanged. Put it on again to finish them. Reason: This bot"));

    // The step alone: its own reason, no count.
    toastError.mockReset();
    if (said) await click(`${USE}-agent-${bot}`);
    await click(ONE);
    expect(toastError).toHaveBeenCalledExactlyOnceWith("This bot cannot stand on the step.");
  });

  it("keeps what was saved when it stops part-way, and goes on from there when pressed again", async () => {
    updateStep
      .mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch))
      .mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch))
      .mockRejectedValueOnce(new Error("Not enough credits."));
    await click(ALL);
    expect(toastError).toHaveBeenCalledExactlyOnceWith(
      "The bot is on 2 of 4 steps; the rest are unchanged. Put it on again to finish them. Reason: Not enough credits.",
    );
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(reads).toBe(1);

    // The window is still there, though this step has its bot now: the bot
    // is picked again from it, "Put" keeps the question itself.
    if (said) await click(`${USE}-agent-${bot}`);
    // Two steps left.
    expect(byId(ASK)!.textContent).toContain("has 2 more steps without a bot in this process.");
    await click(ALL);
    expect(patches().slice(3).map(([id]) => id)).toEqual(["s3", "s4"]);
    // The two it was on already count: four of four, not "two".
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 4 steps.");
    expect([...stored.values()]).toEqual([bot, bot, bot, bot]);
    expect(registerAgent).toHaveBeenCalledTimes(bot === "a-new" ? 1 : 0);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });
});

describe("a code bot, its series stopped part-way", () => {
  it.each(CASES)("%s: the window stays though the step is code's now, and finishes the rest", async (_, name, bot, said) => {
    codeBots = true;
    processOf([current(), free("s2"), free("s3")]);
    await show();
    await name();
    updateStep
      .mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch))
      .mockRejectedValueOnce(new Error("Not enough credits."));
    await click(ALL);
    expect(byId("coverage-btn-not-code-s1")).not.toBeNull();

    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
    if (said) await click(`${USE}-agent-${bot}`);
    expect(byId(ASK)!.textContent).toContain("has 2 more steps without a bot in this process.");
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1", "s2", "s2", "s3"]);
    expect(registerAgent).toHaveBeenCalledTimes(bot === "a-new" ? 1 : 0);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 3 steps.");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });
});

describe("the keyboard, once a window is closed with nothing saved", () => {
  const MENU = "coverage-btn-change-bot-s1";
  const esc = () => act(async () => {
    document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  });
  const press = async (id: string) => {
    byId(id)!.focus();
    await click(id);
  };
  beforeEach(() => processOf([current(), free("s2")]));

  it.each<[string, () => Promise<void>]>([
    ["Esc", esc],
    ["the cross", () => act(async () => document.querySelector<HTMLElement>('[data-slot="dialog-close"]')!.click())],
    ["Cancel", () => act(async () => [...document.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!.click())],
  ])("goes back to \"I have a bot for this\" on %s", async (_, close) => {
    await show();
    await press(USE);
    await vi.waitFor(() => expect(document.activeElement).toBe(nameField()));
    await close();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(byId(USE));
  });

  it("is in the name again when a question gives the form back, and on the link after that", async () => {
    await show();
    await press(USE);
    await typeName("Mistral");
    expect(document.activeElement?.textContent).toBe("Put this bot on the other steps of this role too?");
    await esc();
    expect(document.activeElement).toBe(nameField());
    await esc();
    expect(document.activeElement).toBe(byId(USE));
  });

  it("goes back to \"Put on this step\" from its question", async () => {
    await show();
    await press(PUT);
    await vi.waitFor(() => expect(document.activeElement?.textContent).toBe("Put this bot on the other steps of this role too?"));
    await esc();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(byId(PUT));
  });

  // HRP-1407: the series put the bot on this step and stopped at the next one.
  it.each([
    ["Put on this step", PUT, async () => {}],
    ["I have a bot for this", USE, () => click(`${USE}-agent-a-claude`)],
  ])("goes to the step's heading where \"%s\" is gone with the bot it put", async (_, control, name) => {
    await show();
    await press(control);
    await name();
    updateStep
      .mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch))
      .mockRejectedValueOnce(new Error("Not enough credits."));
    await click(ALL);
    expect(byId(control)).toBeNull();
    while (document.querySelector('[role="dialog"]')) await esc();
    expect(document.activeElement).toBe(byId("coverage-step-panel")!.querySelector("h3"));
  });

  it("goes back to the Change menu from Add another bot", async () => {
    processOf([free("s1", { agent: role(DRAFTING, { agent_id: "a-claude", agent_name: "Claude" }) })]);
    await show();
    await press(MENU);
    await click(`${MENU}-option-add`);
    await vi.waitFor(() => expect(document.activeElement).toBe(byId("coverage-btn-add-bot-s1-input")));
    await esc();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(byId(MENU));
  });
});

describe("a step that got this very bot from another editor while the question was open", () => {
  const there = () => elsewhere("s1", { agent: role(DRAFTING, { agent_id: "a-claude", agent_name: "Claude" }) }, "a-claude");
  beforeEach(async () => {
    processOf([current(), free("s2"), free("s3")]);
    await show();
    await click(PUT);
    there();
  });
  // Another view's save: the page reads the rows again under the question.
  const reread = async () => {
    await click("other-view");
    updateStep.mockClear();
    expect(byId(ASK)!.textContent).toContain("has 1 more step without a bot in this process.");
  };

  it("the second press of a double click is not an answer", async () => {
    await act(async () => {
      for (const id of [ONE, ALL]) byId(id)!.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 2 }));
    });
    expect(updateStep).not.toHaveBeenCalled();
    expect(byId(ASK)).not.toBeNull();
  });

  it("Only this step: nothing is left to save", async () => {
    await reread();
    await click(ONE);
    expect(updateStep).not.toHaveBeenCalled();
    expect(byId(ASK)).toBeNull();
  });

  it("Put on all: the others alone are saved", async () => {
    await reread();
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s2"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("Bot put on 2 steps.");
  });

  it("Put on all with the page none the wiser: seen at the press", async () => {
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s2", "s3"]);
  });
});

describe("a series that stops twice", () => {
  it.each(CASES)("%s: the second stop counts the steps of the first", async (_, name, bot, said) => {
    processOf([current(), free("s2"), free("s3"), free("s4")]);
    await show();
    await name();
    const refuse = (n: number) => {
      for (let i = 0; i < n; i += 1) updateStep.mockImplementationOnce(async (id: string, patch: StepPatch) => save(id, patch));
      updateStep.mockRejectedValueOnce(new Error("Not enough credits."));
    };
    refuse(2);
    await click(ALL);
    expect(toastError).toHaveBeenLastCalledWith(expect.stringContaining("is on 2 of 4 steps"));
    if (said) await click(`${USE}-agent-${bot}`);
    refuse(1);
    await click(ALL);
    expect(toastError).toHaveBeenLastCalledWith(expect.stringContaining("is on 3 of 4 steps"));
  });
});

describe("the bot and the step it is named for", () => {
  it("says why a name is taken, touches no step and keeps the name to change", async () => {
    registerAgent.mockRejectedValue(new Error("A bot with this name already exists."));
    processOf([current(), free("s2")]);
    await show();
    await click(USE);
    await typeName("Hidden twin");
    await click(ALL);

    expect(toastError).toHaveBeenCalledExactlyOnceWith("A bot with this name already exists.");
    expect(updateStep).not.toHaveBeenCalled();
    expect(byId(ASK)).toBeNull();
    expect(nameField().value).toBe("Hidden twin");
  });

  it.each<[string, () => Promise<void>]>([
    ["picked", () => click(`${USE}-agent-a-parser`)],
    ["typed by name", () => typeName("parser")],
  ])("a bot of another role, %s: the role change first, then the other steps of the bot's role", async (_, name) => {
    // s2 is of the step's old role: not the bot's to take.
    processOf([current(), free("s2"), free("s3", { agent: role(EXTRACTION) })]);
    await show();
    await click(USE);
    await name();

    expect(byId(ASK)).toBeNull();
    expect(byId(`${USE}-dialog`)!.textContent).toContain(`Change the AI role to ${EXTRACTION_LABEL}?`);
    expect(document.activeElement?.textContent).toBe(`Change the AI role to ${EXTRACTION_LABEL}?`);
    await click(`${USE}-role-change-confirm`);
    expect(updateStep).not.toHaveBeenCalled();
    expect(byId(ASK)!.textContent).toContain(`The AI role “${EXTRACTION_LABEL}” has 1 more step`);
    await click(ALL);
    expect(patches()).toEqual([
      ["s1", { manual_agent_id: "a-parser", manual_pack_id: EXTRACTION }],
      ["s3", { manual_agent_id: "a-parser" }],
    ]);
  });

  it("a step with no role takes the bot's, and the question is about that role's steps", async () => {
    processOf([current({ ...NO_ROLE, by_code: true, fitting_bot_ids: ["a-parser"] }), free("s2"), free("s3", { agent: role(EXTRACTION) })]);
    await show();
    expect(byId("coverage-fitting-bots-s1")!.textContent).toContain(`Fits: Parser · ${EXTRACTION_LABEL}`);
    await click("coverage-btn-put-bot-s1-a-parser");
    expect(byId(ASK)!.textContent).toContain(`The AI role “${EXTRACTION_LABEL}” has 1 more step`);
    await click(ALL);
    // The code flag and the code's name go off this step alone (HRP-1324).
    expect(patches()).toEqual([
      ["s1", { manual_agent_id: "a-parser", manual_pack_id: EXTRACTION, by_code: false, code_name: null }],
      ["s3", { manual_agent_id: "a-parser" }],
    ]);
  });

  it("an editor with no right to the registry puts a bot on all the steps, by the process's own bots", async () => {
    const deepseek = { ...CLAUDE, agent_id: "a-deepseek", name: "DeepSeek" };
    bots = [CLAUDE, deepseek, PARSER];
    processOf([current(), free("s2"), free("s3")]);
    await show({ canRegisterAgent: false });
    // DeepSeek was put on s2 since this page was read.
    elsewhere("s2", { agent: role(DRAFTING, { agent_id: "a-deepseek" }) }, "a-deepseek");
    expect(byId(USE)).toBeNull();
    await click(PUT);
    await click(ALL);

    expect(listAgents).not.toHaveBeenCalled();
    expect(patches().map(([id]) => id)).toEqual(["s1", "s3"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(expect.stringContaining("Left alone: 1 step"));
  });

  it("leaves a bot this page has not heard of, put on a step before the question opened", async () => {
    processOf([current(), free("s2"), free("s3")]);
    await show();
    // Registered and put there after the page was read.
    stored.set("s2", "a-newcomer");
    await click(PUT);
    await click(ALL);
    expect(patches().map(([id]) => id)).toEqual(["s1", "s3"]);
  });

  it("a reader, or anyone on an archived process, has nothing to press", async () => {
    processOf([current(), free("s2")]);
    await show({ canEdit: false });
    expect(byId("coverage-fitting-bots-s1")).not.toBeNull();
    expect(byId(PUT)).toBeNull();
    expect(byId(USE)).toBeNull();
  });

  it("lists the bots of the step's role first", async () => {
    processOf([current()]);
    await show();
    await click(USE);
    expect([...byId(`${USE}-known`)!.querySelectorAll("button")].map((b) => b.textContent)).toEqual([
      "Claude",
      `Parser · ${EXTRACTION_LABEL}`,
    ]);
  });
});

describe("a step that has its bot already", () => {
  const MENU = "coverage-btn-change-bot-s1";
  beforeEach(async () => {
    bots = [CLAUDE, { ...CLAUDE, agent_id: "a-deepseek", name: "DeepSeek" }];
    processOf([free("s1", { agent: role(DRAFTING, { agent_id: "a-claude", agent_name: "Claude" }) }), free("s2")]);
    await show();
    await click(MENU);
  });

  it("offers no bot of its own to name: the menu does", () => {
    expect(byId(USE)).toBeNull();
    expect(byId("coverage-fitting-bots-s1")).toBeNull();
  });

  it("the Change menu asks nothing", async () => {
    await click(`${MENU}-option-a-deepseek`);
    expect(byId(ASK)).toBeNull();
    expect(patches()).toEqual([["s1", { manual_agent_id: "a-deepseek" }]]);
  });

  it("nor does Add another bot", async () => {
    await click(`${MENU}-option-add`);
    await click("coverage-btn-add-bot-s1-agent-a-claude");
    expect(byId(ASK)).toBeNull();
    expect(patches()).toEqual([["s1", { manual_agent_id: "a-claude" }]]);
  });
});
