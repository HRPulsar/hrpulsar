// @vitest-environment jsdom
//
// HRP-1280: the process screen - people's time before and after AI, To
// finish, the Map and the Table, and the one step panel they open. The rules
// behind them are `process-lanes.ts` (coverage-process-lanes.test.ts); this
// is what the reader sees and what a click sends.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeHuman, makeStep, makeWorkStep, realStep } from "./coverage-step-factory";
import { ApiError } from "@/lib/api";
import { formatDate } from "@/lib/date-format";
import type {
  AgentPack,
  Coverage,
  CoverageHuman,
  CoverageStep,
  TodoKey,
  WorkContainer,
  WorkStep,
} from "@/lib/api/work";

const updateStep = vi.fn();
const downloadAgentBundle = vi.fn();
const generateSkill = vi.fn();
const getContainer = vi.fn();
const listSteps = vi.fn();
const listPrimitives = vi.fn();
const latestDecomposition = vi.fn();
const getCoverage = vi.fn();
const applyDecomposition = vi.fn();
const updateContainer = vi.fn();
const routerReplace = vi.fn();
let search = "";
// The unit price of one bot instruction; null where nothing is charged.
let instructionCost: number | null = null;

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-1" }),
  usePathname: () => "/coverage/c-1",
  useSearchParams: () => new URLSearchParams(search),
  useRouter: () => ({ push: vi.fn(), replace: routerReplace }),
}));
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: {
    updateStep,
    downloadAgentBundle,
    generateSkill,
    getContainer,
    listSteps,
    listPrimitives,
    latestDecomposition,
    getCoverage,
    applyDecomposition,
    updateContainer,
    registerAgent: vi.fn(),
  },
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({
    canAdminister: true,
    canViewSection: () => true,
    canManageSection: () => true,
  }),
}));
vi.mock("@/hooks/use-cost-confirmation", () => ({
  useCostConfirmation: () => ({ cost: instructionCost }),
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// HRP-1281: a native select stands in for the base-ui picker - the panel's
// wiring is under test, not the popup.
vi.mock("@/components/subject-area-select", () => ({
  SubjectAreaSelect: ({
    value,
    onChange,
    testId,
  }: {
    value: string | null;
    onChange: (value: string | null) => void;
    testId: string;
  }) => (
    <select
      data-testid={testId}
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value || null)}
    >
      <option value="">-</option>
      <option value="sales">sales</option>
      <option value="legal">legal</option>
    </select>
  ),
}));

const { ProcessHours } = await import("@/components/coverage/process-hours");
const { ToFinish, BUNDLE_FILE_NAME } = await import("@/components/coverage/to-finish");
const { ProcessMap } = await import("@/components/coverage/process-map");
const { ProcessTable } = await import("@/components/coverage/process-table");
const { StepPanel } = await import("@/components/coverage/step-panel");
const { ProcessView } = await import("@/components/coverage/coverage-tab");
const { toFinish } = await import("@/components/coverage/process-lanes");
const { InProcess } = await import("./coverage-process-harness");
const { default: ContainerPage } = await import("@/app/(dashboard)/coverage/[id]/page");

// --- a demo-like process: 12 steps in three phases, every lane and gap ----

const person = (id: string, name: string, extra: Partial<CoverageHuman> = {}): CoverageHuman =>
  makeHuman({ employee_id: id, name, ...extra });
const ANNA = person("e-anna", "Anna Petrova", { position: "Controller", score: 87.4 });
const IVAN = person("e-ivan", "Ivan Roe", { score: 72 });
const PETR = person("e-petr", "Petr Sokol", { score: 91 });
const OLGA = { employee_id: "e-olga", name: "Olga Berg", position: null, status: "active" };

const BOT = (pack: string) => makeAgent({ pack_id: `p-${pack}`, pack_code: pack, agent_id: "a-1", agent_name: "Helpdesk bot" });
const ROLE = (pack: string) => makeAgent({ pack_id: `p-${pack}`, pack_code: pack });

function row(id: string, position: number, over: Partial<CoverageStep>): CoverageStep {
  return makeStep({
    step_id: id,
    position,
    title: `Step ${position}`,
    mode: "automatable",
    lane: "ai",
    hours_lane: "ai",
    ai_step: true,
    agent: null,
  }, over);
}

const STEPS: CoverageStep[] = [
  // Intake: AI does two, drafts the third for a checker nobody named yet.
  row("s1", 1, { phase: "Intake", agent: BOT("triage"), skill_status: "ready", hours_per_year: 300 }),
  // HRP-1323: `needs_instruction` is the backend's word - an AI step with
  // no ready instruction whose bot has reported no run.
  row("s2", 2, {
    phase: "Intake",
    agent: BOT("triage"),
    needs_instruction: true,
    open_items: ["instructions"],
    hours_per_year: 240,
  }),
  row("s3", 3, {
    phase: "Intake",
    title: "Check the documents",
    mode: "draft_then_review",
    lane: "review",
    hours_lane: "review",
    ai_step: true,
    agent: ROLE("extraction"),
    needs_accountable: true,
    needs_instruction: true,
    open_items: ["checkers", "bots", "instructions"],
    candidates: [ANNA, IVAN],
    candidates_count: 2,
    hours_per_year: 400,
    review_human_share: 50,
  }),
  // Review: a drafted reply with its checker, a bot step without a bot, a
  // person on a judgment step, and a step nobody on the team can do.
  row("s4", 4, {
    phase: "Review",
    mode: "review_required",
    lane: "review",
    hours_lane: "review",
    ai_step: true,
    agent: ROLE("drafting"),
    accountable: OLGA,
    needs_instruction: true,
    open_items: ["bots", "instructions"],
    hours_per_year: 488,
    review_human_share: 50,
  }),
  row("s5", 5, {
    phase: "Review",
    agent: ROLE("extraction"),
    skill_status: "ready",
    open_items: ["bots"],
    hours_per_year: 368,
  }),
  row("s6", 6, {
    mode: "blocked_judgment",
    lane: "people",
    hours_lane: "people",
    verdict: "human",
    ai_step: false,
    quality: "draft",
    executors: [person("e-ivan", "Ivan Roe", { label: "assigned" })],
    hours_per_year: 80,
  }),
  row("s7", 7, {
    phase: "Review",
    title: "Approve the payment",
    mode: "blocked_judgment",
    lane: "people",
    hours_lane: "people",
    verdict: "gap",
    ai_step: false,
    quality: "no",
    todo: "no_owner",
    open_items: ["people"],
    hours_per_year: 40,
  }),
  // Close: on site, a matched person to confirm, two bot steps (one talks
  // to the customer and needs an owner), and a step not split yet.
  row("s8", 8, {
    phase: "Close",
    title: "Visit the site",
    in_scope: false,
    mode: "blocked_physical",
    lane: "people",
    hours_lane: "people",
    verdict: "out_of_scope",
    ai_step: false,
    quality: null,
    todo: "unassigned",
    open_items: ["people"],
    hours_per_year: 20,
  }),
  row("s9", 9, {
    phase: "Close",
    title: "Sign the contract",
    mode: "blocked_judgment",
    lane: "people",
    hours_lane: "people",
    verdict: "human",
    ai_step: false,
    quality: "draft",
    human: PETR,
    candidates: [PETR],
    candidates_count: 1,
    todo: "unassigned",
    open_items: ["people"],
    hours_per_year: 40,
  }),
  row("s10", 10, { phase: "Close", agent: BOT("triage"), skill_status: "ready", hours_per_year: 200 }),
  row("s11", 11, {
    phase: "Close",
    agent: BOT("triage"),
    skill_status: "ready",
    needs_accountable: true,
    open_items: ["checkers"],
    hours_per_year: 200,
  }),
  // Nobody classified it: in no lane's figures (`lane` null), drawn with people.
  row("s12", 12, {
    phase: null,
    in_scope: false,
    mode: null,
    lane: null,
    hours_lane: null,
    verdict: "unclassified",
    ai_step: false,
    quality: null,
  }),
];

const COVERAGE: Coverage = {
  container_id: "c-1",
  status: "active",
  mapping_pending: false,
  candidate_step_ids: ["s1", "s2", "s3", "s4", "s5", "s10", "s11"],
  shares: { moves: 55, to_review: 37.4, stays: 7.6 },
  hours: {
    total: 2376,
    moves: 1308,
    to_review: 888,
    stays: 180,
    unestimated: 0,
    to_review_after: 444,
    freed: 1752,
    automated: 940,
    fact_30d: null,
  },
  quality: { no: 1, draft: 2, strong: 7, better_than_human: 0 },
  hourly_rate: null,
  hourly_rate_currency: null,
  money: null,
  review_human_share_default: 50,
  bots: [],
  steps: STEPS,
};

const CTX = { botsRequired: true };
const DEMO = { ...CTX, botsRequired: false };
// The same steps as a demo's coverage answers them: none waits for a bot.
const DEMO_OPEN: Record<string, TodoKey[]> = { s3: ["checkers", "instructions"], s4: ["instructions"], s5: [] };
const DEMO_STEPS = STEPS.map((s) => (s.step_id in DEMO_OPEN ? { ...s, open_items: DEMO_OPEN[s.step_id] } : s));
const stepOf = (id: string) => STEPS.find((s) => s.step_id === id)!;

// Steps the review asked about, kept out of STEPS so its counts stay put.
// Put in the AI lane by hand, with no AI role named yet (HRP-863).
const AWAITING = row("s13", 13, {
  title: "Route the ticket",
  mode_manual: true,
  awaits_role: true,
  verdict: "gap",
  ai_step: false,
  // HRP-1416: people's until a role takes the step.
  hours_lane: "people",
  todo: "no_owner",
  open_items: ["bots"],
  hours_per_year: 50,
});
// Kept with people by hand although an AI role, with a bot, matches it.
const KEPT = row("s14", 14, {
  title: "Calm the customer",
  mode: "blocked_judgment",
  lane: "people",
  hours_lane: "people",
  ai_step: false,
  mode_manual: true,
  awaits_role: false,
  quality: "draft",
  agent: makeAgent({ pack_id: "p-dialogue", pack_code: "scripted_dialogue", agent_id: "a-9", agent_name: "Chat bot" }),
  candidates: [PETR],
  candidates_count: 1,
  todo: "unassigned",
  open_items: ["people"],
  hours_per_year: 60,
});
// Two people on it, each without an assessment for part of it.
const PAIR = row("s15", 15, {
  codes: ["P1", "P2", "P3"],
  mode: "blocked_judgment",
  lane: "people",
  hours_lane: "people",
  verdict: "human",
  ai_step: false,
  executors: [
    person("e-ivan", "Ivan Roe", { label: "assigned", missing_codes: ["P1", "P2"] }),
    person("e-olga", "Olga Berg", { label: "assigned", missing_codes: ["P2", "P3"] }),
  ],
});
// Handed to hiring: the vacancy is drafted.
const HANDED = row("s16", 16, {
  title: "Audit the books",
  mode: "blocked_judgment",
  lane: "people",
  hours_lane: "people",
  verdict: "gap",
  ai_step: false,
  quality: "no",
  todo: "no_owner",
  open_items: ["people"],
  hire_need: { id: "h-1", vacancy_id: "v-1", label: "hire", talent_card_id: null },
});
const withSteps = (...extra: CoverageStep[]): Coverage => ({ ...COVERAGE, steps: [...STEPS, ...extra] });

// --- rendering --------------------------------------------------------------

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  search = "";
  instructionCost = null;
  for (const fn of [updateStep, downloadAgentBundle, generateSkill, routerReplace]) fn.mockReset();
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
const text = (id: string) => byId(id)?.textContent ?? null;

async function click(el: HTMLElement | null) {
  expect(el).toBeTruthy();
  await act(async () => {
    el!.click();
  });
}

// --- the hours card ------------------------------------------------------------

describe("ProcessHours", () => {
  it("says people's time before and after AI, and the share AI frees", async () => {
    await render(<ProcessHours coverage={COVERAGE} onEditHours={() => {}} />);

    expect(text("coverage-hours-headline")).toBe("2,376 h → 624 h a year");
    expect(text("coverage-hours-freed")).toBe("−74% with AI");
    expect(text("coverage-hours-checking")).toContain("444");
    // HRP-1416: not "only people do" - a step of an AI lane may wait for its role there.
    expect(text("coverage-hours-people")).toBe("180 h on steps people do");
  });

  it("says there are no hours yet, with no percent, on a process without estimates", async () => {
    // Review Focus 1: no NaN, no −Infinity, the editor still a click away.
    const zero = { total: 0, moves: 0, to_review: 0, stays: 0, unestimated: 3, to_review_after: 0, freed: 0, automated: 0, fact_30d: null };
    await render(<ProcessHours coverage={{ ...COVERAGE, hours: zero }} onEditHours={() => {}} />);

    expect(byId("coverage-hours")!.textContent).toContain(enMessages.coverage.hoursNone);
    expect(byId("coverage-hours-freed")).toBeNull();
    expect(byId("coverage-hours")!.textContent).not.toMatch(/NaN|Infinity|%/);
    expect(byId("coverage-btn-weights")).not.toBeNull();
  });

  it("offers no hours editor to a reader", async () => {
    await render(<ProcessHours coverage={COVERAGE} />);
    expect(byId("coverage-btn-weights")).toBeNull();
  });

  it("names the bots of the steps AI does, not one on a step kept with people", async () => {
    await render(<ProcessHours coverage={withSteps(KEPT)} />);

    expect(text("coverage-hours-automated")).toContain("Helpdesk bot");
    expect(text("coverage-hours-automated")).not.toContain("Chat bot");
  });

  it("says code's hours are automated with no empty list where no name is given (HRP-1324)", async () => {
    // A step marked as code's, no bot and no name: its hours are automated.
    const nameless = row("c1", 1, {
      mode: "automatable",
      lane: "ai",
      hours_lane: "ai",
      ai_step: true,
      agent: makeAgent({ pack_id: "p-x", pack_code: "extraction" }),
      by_code: true,
      code_does: true,
      hours_per_year: 100,
    });
    const coverage = { ...COVERAGE, hours: { ...COVERAGE.hours, automated: 100 }, steps: [nameless] };
    await render(<ProcessHours coverage={coverage} />);
    expect(text("coverage-hours-automated")).toBe("Steps worth 100 h are already automated.");

    await render(
      <InProcess>
        <ProcessTable coverage={coverage} focus={null} selected={null} openItems={0} onSelect={() => {}} />
      </InProcess>,
    );
    const tile = text("coverage-tile-automated")!;
    expect(tile).toContain("4%");
    expect(tile).not.toContain(enMessages.coverage.tileAutomatedNone);
  });
});

// --- To finish -----------------------------------------------------------------

describe("ToFinish", () => {
  const onFocus = vi.fn();
  beforeEach(() => onFocus.mockReset());

  const renderToFinish = (ctx = CTX, focus: TodoKey | null = null, steps = STEPS, ready = 0) =>
    render(
      <InProcess containerId="c-1">
        <ToFinish items={toFinish(steps, ctx)} focus={focus} onFocus={onFocus} readyInstructions={ready} />
      </InProcess>,
    );

  it("lists the four items with what is open on each", async () => {
    await renderToFinish();

    const count = (key: TodoKey) => byId(`coverage-to-finish-${key}`)!.dataset.count;
    expect([count("people"), count("checkers"), count("bots"), count("instructions")]).toEqual(["3", "2", "3", "3"]);
    expect(text("coverage-to-finish-people")).toContain(enMessages.coverage.todoPeople);
    expect(text("coverage-to-finish-people")).toContain("3 steps");
    // Bots go by AI role: three steps, two roles to connect a bot for.
    expect(text("coverage-to-finish-bots")).toContain("2 AI roles");
    expect(byId("coverage-to-finish-done")).toBeNull();
  });

  it("lights an item's steps on a click and turns it off on the second", async () => {
    await renderToFinish();
    await click(byId("coverage-to-finish-people"));
    expect(onFocus).toHaveBeenLastCalledWith("people");

    await renderToFinish(CTX, "people");
    expect(byId("coverage-to-finish-people")!.getAttribute("aria-pressed")).toBe("true");
    await click(byId("coverage-to-finish-people"));
    expect(onFocus).toHaveBeenLastCalledWith(null);
  });

  it("does not ask a demo visitor for bots", async () => {
    // Review Focus 3 (HRP-1201): the sandbox has no bot to connect.
    await renderToFinish(DEMO, null, DEMO_STEPS);

    const keys = [...document.querySelectorAll<HTMLElement>('[data-testid^="coverage-to-finish-"][data-count]')].map(
      (el) => el.dataset.testid,
    );
    expect(keys).toEqual(["coverage-to-finish-checkers", "coverage-to-finish-people", "coverage-to-finish-instructions"]);
  });

  it("keeps a closed item in the list, struck through and not clickable", async () => {
    const noChecks = STEPS.filter((s) => !s.needs_accountable);
    await renderToFinish(CTX, null, noChecks);

    const checkers = byId("coverage-to-finish-checkers") as HTMLButtonElement;
    expect(checkers.dataset.count).toBe("0");
    expect(checkers.disabled).toBe(true);
    await click(checkers);
    expect(onFocus).not.toHaveBeenCalled();
  });

  it("says everything is set up once every item is closed", async () => {
    // A demo process can get there: no bot to connect stands in the way.
    const done = STEPS.filter((s) => ["s1", "s4", "s6", "s10"].includes(s.step_id)).map((s) =>
      s.step_id === "s4" ? { ...s, skill_status: "ready" as const, needs_instruction: false, open_items: [] } : s,
    );
    await renderToFinish(DEMO, null, done);

    expect(text("coverage-to-finish-done")).toBe(enMessages.coverage.toFinishAllDone);
    for (const key of ["people", "checkers", "instructions"])
      expect((byId(`coverage-to-finish-${key}`) as HTMLButtonElement).disabled).toBe(true);
  });

  it("keeps the bot kit download off, and says why, until an instruction is ready", async () => {
    await renderToFinish();
    const button = byId("coverage-guide-download") as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.textContent).toBe(enMessages.coverage.botKitAfterFirst);
  });

  it("downloads the bot kit under its file name", async () => {
    downloadAgentBundle.mockResolvedValue(new Blob(["zip"]));
    Object.assign(URL, { createObjectURL: vi.fn(() => "blob:bundle"), revokeObjectURL: vi.fn() });
    const saved: string[] = [];
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        saved.push(this.download);
      });
    await renderToFinish(CTX, null, STEPS, 4);

    const button = byId("coverage-guide-download") as HTMLButtonElement;
    expect(button.textContent).toBe(enMessages.coverage.botKitDownload);
    await click(button);

    expect(downloadAgentBundle).toHaveBeenCalledWith("c-1");
    expect(saved).toEqual([BUNDLE_FILE_NAME]);
    anchorClick.mockRestore();
  });

  it("reads as what is not done on an archived process, and as what to do next otherwise", async () => {
    // HRP-1286: the archive asks for nothing.
    const title = () => byId("coverage-to-finish")!.querySelector("h2")!.textContent;
    await renderToFinish();
    expect(title()).toBe(enMessages.coverage.toFinishTitle);

    await render(
      <InProcess containerId="c-1" archived>
        <ToFinish items={toFinish(STEPS, CTX)} focus={null} onFocus={onFocus} readyInstructions={0} />
      </InProcess>,
    );
    expect(title()).toBe(enMessages.coverage.toFinishTitleArchived);
  });

  it("counts a step waiting for its AI role under the bots, not the people", async () => {
    const items = toFinish([AWAITING], CTX);
    expect(items.map((i) => [i.key, i.stepIds])).toEqual([
      ["checkers", []],
      ["people", []],
      ["bots", ["s13"]],
      ["instructions", []],
    ]);
  });

  describe("Create all instructions", () => {
    const onQueued = vi.fn();
    beforeEach(() => onQueued.mockReset());
    const PENDING = ["s2", "s3", "s4"];
    const renderCreateAll = (pending: string[] = PENDING) =>
      render(
        <InProcess containerId="c-1" reload={onQueued}>
          <ToFinish
            items={toFinish(STEPS, CTX)}
            focus={null}
            onFocus={onFocus}
            readyInstructions={0}
            pendingInstructions={pending}
          />
        </InProcess>,
      );

    it("is offered only while an instruction can be started", async () => {
      await renderCreateAll([]);
      expect(byId("coverage-to-finish-create-all")).toBeNull();

      await renderCreateAll();
      expect(text("coverage-to-finish-create-all")).toBe("Create all 3 instructions");
    });

    it("names the total price before it starts one instruction per step", async () => {
      instructionCost = 30;
      generateSkill.mockResolvedValue({});
      await renderCreateAll();

      await click(byId("coverage-to-finish-create-all"));
      expect(generateSkill).not.toHaveBeenCalled();
      expect(text("confirm-dialog")).toContain("It costs 90 credits.");
      await click(byId("coverage-to-finish-create-all-confirm"));

      expect(generateSkill.mock.calls).toEqual([["s2"], ["s3"], ["s4"]]);
      expect(onQueued).toHaveBeenCalledTimes(1);
    });

    it("stops at the credit limit: every request after it is a sure refusal", async () => {
      generateSkill.mockRejectedValue(new ApiError(402, "Out of credits"));
      await renderCreateAll();

      await click(byId("coverage-to-finish-create-all"));
      await click(byId("coverage-to-finish-create-all-confirm"));

      expect(generateSkill).toHaveBeenCalledTimes(1);
      expect(onQueued).toHaveBeenCalledTimes(1);
    });

    it("goes on past a step the server refuses for another reason", async () => {
      generateSkill.mockRejectedValueOnce(new ApiError(409, "Already being written")).mockResolvedValue({});
      await renderCreateAll();

      await click(byId("coverage-to-finish-create-all"));
      await click(byId("coverage-to-finish-create-all-confirm"));

      expect(generateSkill).toHaveBeenCalledTimes(3);
    });
  });
});

// --- the map ---------------------------------------------------------------------

describe("ProcessMap", () => {
  const onSelect = vi.fn();
  beforeEach(() => onSelect.mockReset());

  const renderMap = (coverage = COVERAGE, focus: TodoKey | null = null) =>
    render(
      <InProcess>
        <ProcessMap coverage={coverage} focus={focus} selected={null} onSelect={onSelect} />
      </InProcess>,
    );
  const card = (id: string) => byId(`coverage-match-row-${id}`)!;

  it("groups the steps under their phases, a step without one under the phase before", async () => {
    await renderMap();

    const groups = [...document.querySelectorAll<HTMLElement>('[data-testid="coverage-map-phase"]')];
    expect(groups.map((g) => g.dataset.phase)).toEqual(["Intake", "Review", "Close"]);
    expect(groups.map((g) => g.querySelector("p")!.textContent)).toEqual([
      "Intake · steps 1–3",
      "Review · steps 4–7",
      "Close · steps 8–12",
    ]);
    expect(groups[1].contains(card("s6"))).toBe(true);
  });

  it("draws a breakdown made before phases without a header", async () => {
    await renderMap({ ...COVERAGE, steps: STEPS.map((s) => ({ ...s, phase: null })) });

    const groups = [...document.querySelectorAll<HTMLElement>('[data-testid="coverage-map-phase"]')];
    expect(groups).toHaveLength(1);
    expect(groups[0].dataset.phase).toBe("");
    expect(groups[0].querySelector(":scope > p")).toBeNull();
    expect(groups[0].querySelectorAll('[data-testid^="coverage-match-row-"]')).toHaveLength(12);
  });

  it("puts each step in its lane and says who is on it", async () => {
    await renderMap();

    expect(["s1", "s3", "s6", "s8", "s12"].map((id) => card(id).dataset.lane)).toEqual([
      "ai",
      "review",
      "people",
      "people",
      "people",
    ]);
    // Nobody on the team can do it, and nobody on site: a dashed card.
    for (const id of ["s7", "s8"]) {
      expect(card(id).textContent).toContain(enMessages.coverage.nobodyYet);
      expect(card(id).className).toContain("border-dashed");
    }
    expect(card("s9").textContent).toContain("Suggested: Petr Sokol");
    expect(card("s1").textContent).toContain("300 h");
  });

  it("fades the steps an item is not open on", async () => {
    await renderMap(COVERAGE, "people");

    const lit = STEPS.filter((s) => !card(s.step_id).className.includes("opacity-30")).map((s) => s.step_id);
    expect(lit).toEqual(["s7", "s8", "s9"]);
  });

  it("opens a step on a click", async () => {
    await renderMap();
    await click(card("s3"));
    expect(onSelect).toHaveBeenCalledWith("s3");
  });

  it("counts a step not split yet in no lane head", async () => {
    await renderMap();

    const heads = ["ai", "review", "people"].map((lane) => byId(`coverage-lane-${lane}`)!.dataset.steps);
    // s12 is drawn with people, who do it today, but is in no figure.
    expect(heads).toEqual(["5", "2", "4"]);
    expect(text("coverage-lane-people")).toContain("4 steps · 180 h");
  });

  it("asks for the AI role, keeps a hand-kept step with its person, and marks a hand-over", async () => {
    await renderMap(withSteps(AWAITING, KEPT, HANDED));

    expect(card("s13").dataset.lane).toBe("ai");
    expect(card("s13").textContent).toContain(enMessages.coverage.metaChooseRole);
    expect(card("s13").textContent).not.toContain(enMessages.coverage.nobodyYet);
    // The AI role that matches is not the one doing it.
    expect(card("s14").dataset.lane).toBe("people");
    expect(card("s14").textContent).toContain("Suggested: Petr Sokol");
    expect(card("s14").textContent).not.toMatch(/Chat bot|Scripted dialogue/);
    expect(card("s16").hasAttribute("data-hire-need")).toBe(true);
    expect(card("s7").hasAttribute("data-hire-need")).toBe(false);
  });
});

// --- the table -------------------------------------------------------------------

describe("ProcessTable", () => {
  const onSelect = vi.fn();
  beforeEach(() => onSelect.mockReset());

  const renderTable = () =>
    render(
      <InProcess>
        <ProcessTable coverage={COVERAGE} focus={null} selected={null} openItems={11} onSelect={onSelect} />
      </InProcess>,
    );
  const rows = () =>
    [...document.querySelectorAll<HTMLElement>('tr[data-testid^="coverage-match-row-"]')].map((r) =>
      r.dataset.testid!.replace("coverage-match-row-", ""),
    );

  it("counts the steps behind every filter", async () => {
    await renderTable();

    const count = (key: string) => byId(`coverage-filter-${key}`)!.dataset.count;
    expect(["all", "ai", "review", "people", "needs_person"].map(count)).toEqual(["12", "5", "2", "5", "5"]);
    expect(rows()).toHaveLength(12);
  });

  it("shows only the people's steps under People do it", async () => {
    await renderTable();
    await click(byId("coverage-filter-people"));

    expect(byId("coverage-filter-people")!.getAttribute("aria-pressed")).toBe("true");
    expect(rows()).toEqual(["s6", "s7", "s8", "s9", "s12"]);
  });

  it("offers each step its next action, and none on a step that is set", async () => {
    await renderTable();

    const next = (id: string) => byId(`coverage-btn-next-${id}`)?.textContent ?? null;
    expect(next("s3")).toBe("Name checker");
    expect(next("s7")).toBe("Assign or hire");
    expect(next("s8")).toBe("Assign");
    expect(next("s4")).toBe("Connect bot");
    expect(next("s2")).toBe("Create instruction");
    expect(next("s11")).toBe("Name who answers");
    expect(next("s1")).toBeNull();
    expect(next("s12")).toBeNull();

    // "Who does it" says who; a missing checker is the next column's.
    const cells = (id: string) => [...byId(`coverage-match-row-${id}`)!.querySelectorAll("td")].map((td) => td.textContent);
    expect(cells("s3").slice(2, 4)).toEqual(["Extraction · no bot yet", enMessages.coverage.notSet]);
    expect(cells("s11").slice(2, 4)).toEqual(["Your bot: Helpdesk bot", enMessages.coverage.notSet]);
    expect(cells("s7")[2]).toBe(enMessages.coverage.nobodyYet);
    expect(cells("s9")[2]).toBe("Suggested: Petr Sokol");

    // The button opens the panel once, not once more through its row.
    await click(byId("coverage-btn-next-s7"));
    expect(onSelect.mock.calls).toEqual([["s7"]]);
  });

  it("turns the next actions off on an archived process, says why, and still opens the step", async () => {
    // HRP-1286: the row opens the panel; its button offers nothing.
    await render(
      <InProcess archived>
        <ProcessTable coverage={COVERAGE} focus={null} selected={null} openItems={11} onSelect={onSelect} />
      </InProcess>,
    );

    const buttons = [...document.querySelectorAll<HTMLButtonElement>('[data-testid^="coverage-btn-next-"]')];
    expect(buttons.length).toBeGreaterThan(0);
    for (const button of buttons) {
      expect(button.disabled, button.dataset.testid).toBe(true);
      // The reason on the button, for a screen reader, and on the cell, for
      // the mouse a disabled button does not take.
      expect(button.title, button.dataset.testid).toBe(enMessages.coverage.archivedReadOnly);
      expect(button.closest("td")!.title, button.dataset.testid).toBe(enMessages.coverage.archivedReadOnly);
    }
    // Nothing here asks the reader for a person: the tile keeps its count
    // and drops "N need a person from you", the filter says what is missing.
    expect(text("coverage-tile-open")).toBe(`${enMessages.coverage.tileOpen}11 items`);
    expect(text("coverage-filter-needs_person")).toBe(`${enMessages.coverage.filterNoPerson}5`);
    // A step with nothing open has no button and so no reason to give.
    expect(byId("coverage-match-row-s1")!.querySelector("td:last-child")!.getAttribute("title")).toBeNull();
    await click(byId("coverage-match-row-s7"));
    expect(onSelect.mock.calls).toEqual([["s7"]]);

    // Not archived: the buttons work and carry no reason.
    await renderTable();
    const live = byId("coverage-btn-next-s7") as HTMLButtonElement;
    expect(live.disabled).toBe(false);
    expect(live.getAttribute("title")).toBeNull();
    expect(live.closest("td")!.getAttribute("title")).toBeNull();
    expect(text("coverage-tile-open")).toBe(`${enMessages.coverage.tileOpen}11 items5 need a person from you`);
    expect(text("coverage-filter-needs_person")).toBe(`${enMessages.coverage.filterNeedsPerson}5`);
  });

  it("asks for the AI role first on a step put in an AI lane by hand", async () => {
    await render(
      <InProcess>
        <ProcessTable
          coverage={withSteps(AWAITING, KEPT)}
          focus={null}
          selected={null}
          openItems={13}
          onSelect={onSelect}
        />
      </InProcess>,
    );

    expect(text("coverage-btn-next-s13")).toBe(enMessages.coverage.nextChooseRole);
    expect(byId("coverage-match-row-s13")!.dataset.todo).toBe("bots");
    expect(text("coverage-btn-next-s14")).toBe(enMessages.coverage.nextAssign);
  });
});

// --- the step panel --------------------------------------------------------------

describe("StepPanel", () => {
  const onSaved = vi.fn();
  const onHire = vi.fn();
  const onSkill = vi.fn();
  const onLoadPacks = vi.fn();
  const onGrounds = vi.fn();
  beforeEach(() => {
    for (const fn of [onSaved, onHire, onSkill, onLoadPacks, onGrounds]) fn.mockReset();
    updateStep.mockImplementation(async (id: string, patch: Partial<WorkStep>) => ({ id, ...patch }));
  });

  const renderPanel = (
    step: string | CoverageStep,
    {
      canEdit = true,
      canOpenHireNeed = true,
      packs = null as AgentPack[] | null,
      capabilityLabel = (code: string) => code,
      archived = false,
    } = {},
  ) =>
    render(
      <InProcess
        canEdit={canEdit}
        archived={archived}
        canOpenHireNeed={canOpenHireNeed}
        canRegisterAgent={canEdit}
        stepsSaved={(steps) => steps.forEach((step) => onSaved(step))}
        // Drawn again - the coverage read again.
        rows={{}}
      >
        <StepPanel
          row={typeof step === "string" ? stepOf(step) : step}
          capabilityLabel={capabilityLabel}
          packs={packs}
          bots={[]}
          steps={[]}
          stored={[]}
          onLoadPacks={onLoadPacks}
          onClose={() => {}}
          onSkill={onSkill}
          onHire={onHire}
          onAssign={() => {}}
          onGrounds={onGrounds}
          onEditHours={() => {}}
        />
      </InProcess>,
    );
  const panel = () => byId("coverage-step-panel")!;

  it("suggests the best match as the checker, and Confirm names them", async () => {
    await renderPanel("s3");

    const suggested = byId("coverage-accountable-s3-suggested")!;
    expect(suggested.dataset.employee).toBe("e-anna");
    expect(suggested.textContent).toContain("Anna Petrova");
    expect(suggested.textContent).toContain("Suggested · Controller · skills match 87%");
    await click(byId("coverage-accountable-s3-confirm"));

    expect(updateStep).toHaveBeenCalledWith("s3", { accountable_employee_id: "e-anna" });
    expect(onSaved).toHaveBeenCalledWith({ id: "s3", accountable_employee_id: "e-anna" });
  });

  it("confirms a matched person on a people step as the one who does it", async () => {
    await renderPanel("s9");
    await click(byId("coverage-executor-s9-confirm"));
    expect(updateStep).toHaveBeenCalledWith("s9", { executor_employee_ids: ["e-petr"] });
  });

  it("shows a reader the suggestion and the bot, with nothing to press", async () => {
    // Review Focus 2: `my_access = read`.
    for (const id of ["s3", "s9", "s6", "s7", "s2"]) {
      await renderPanel(id, { canEdit: false, canOpenHireNeed: false });
      // What a reader can press only closes the panel or explains: what an
      // AI role does, who else matched and why.
      const explains = /^coverage-(step-panel-close|pack-chip-|btn-grounds-|executor-more-)/;
      const buttons = [...panel().querySelectorAll<HTMLButtonElement>("button")]
        .filter((b) => !b.disabled)
        .map((b) => b.dataset.testid ?? b.textContent ?? "");
      expect(buttons.filter((b) => !explains.test(b)), id).toEqual([]);
    }
    await renderPanel("s3", { canEdit: false });
    expect(byId("coverage-accountable-s3-suggested")!.textContent).toContain("Anna Petrova");
    expect(byId("coverage-accountable-s3-confirm")).toBeNull();
    expect(byId("coverage-btn-assign-accountable-s3")).toBeNull();
    expect(byId("coverage-btn-change-pack-s3")).toBeNull();
    expect(byId("coverage-btn-use-agent-s3")).toBeNull();
    // The instruction is not started from here by a reader; the hint says who can.
    const instruction = byId("coverage-btn-get-skill-s3") as HTMLButtonElement;
    expect(instruction.disabled).toBe(true);
    expect(instruction.title).toBe(enMessages.coverage.instructionReadOnlyHint);
    // On an archived process nobody may start it: the reason is the archive, not the role.
    await renderPanel("s3", { canEdit: false, archived: true });
    expect((byId("coverage-btn-get-skill-s3") as HTMLButtonElement).title).toBe(enMessages.coverage.archivedReadOnly);

    await renderPanel("s9", { canEdit: false });
    expect(byId("coverage-executor-s9-suggested")!.textContent).toContain("Petr Sokol");
    expect(byId("coverage-executor-s9-confirm")).toBeNull();
    expect(byId("coverage-btn-assign-executor-s9")).toBeNull();
    expect(byId("coverage-btn-change-mode-s9")).toBeNull();
    expect(byId("coverage-btn-step-hours-s9")).toBeNull();
  });

  it("says nobody is on a step nobody can do, and offers to hire for it", async () => {
    await renderPanel("s7");

    expect(panel().textContent).toContain("Who does it · nobody yet");
    expect(text("coverage-nobody-s7")).toBe(enMessages.coverage.nobodyWhyGap);
    expect(text("coverage-btn-hire-s7")).toBe(enMessages.coverage.openHireNeedOne);
    await click(byId("coverage-btn-hire-s7"));
    expect(onHire).toHaveBeenCalledTimes(1);

    // Without the hiring right, no hire button.
    await renderPanel("s7", { canOpenHireNeed: false });
    expect(byId("coverage-btn-hire-s7")).toBeNull();
    expect(byId("coverage-btn-assign-executor-s7")).not.toBeNull();
    // HRP-1281: nobody of the step's area to develop, no line.
    expect(byId("coverage-developable-s7")).toBeNull();
  });

  it("names who could be developed on an open step and opens their grounds", async () => {
    // HRP-1281: of the step's area, assessed below the bar - the step stays open.
    const grow = (id: string, name: string, score: number) => makeHuman({
      employee_id: id,
      name,
      position: null,
      label: "developable" as const,
      missing_codes: ["P6"],
      grounds: [],
      score,
    });
    const developable = [
      grow("e-1", "Ann Lee", 60),
      grow("e-2", "Bo Chan", 55),
      grow("e-3", "Cy Diaz", 50),
      grow("e-4", "Di Eng", 40),
    ];
    // The row carries the first few and how many there are.
    await renderPanel({ ...stepOf("s7"), developable, developable_count: 12 });

    expect(text("coverage-developable-s7")).toBe(
      "Could be developed: Ann Lee, 60% · Bo Chan, 55% · Cy Diaz, 50%",
    );
    expect(byId("coverage-btn-hire-s7")).not.toBeNull();
    await click(byId("coverage-developable-s7"));
    expect(onGrounds).toHaveBeenCalledWith(developable, 12);
  });

  it("treats an on-site step nobody is on as nobody yet, with no hire", async () => {
    // Review Focus 5: out of scope, nobody assigned - a people step to fill.
    await renderPanel("s8");

    expect(panel().dataset.lane).toBe("people");
    expect(panel().textContent).toContain("Who does it · nobody yet");
    expect(byId("coverage-btn-hire-s8")).toBeNull();
    expect(byId("coverage-btn-assign-executor-s8")).not.toBeNull();
  });

  it("offers to create the bot instruction, with no price beside it", async () => {
    await renderPanel("s3");

    const instruction = byId("coverage-btn-get-skill-s3") as HTMLButtonElement;
    expect(instruction.textContent).toBe("Create instruction");
    expect(instruction.disabled).toBe(false);
    // The price is said in the confirmation window only.
    expect(panel().textContent).not.toMatch(/credit/i);
    await click(instruction);
    expect(onSkill).toHaveBeenCalledTimes(1);
  });

  it("takes the keyboard to the step's title on open", async () => {
    await renderPanel("s3");
    expect(document.activeElement).toBe(panel().querySelector("h3"));
    expect(document.activeElement!.textContent).toBe("Check the documents");
  });

  describe("by hand", () => {
    const PACKS: AgentPack[] = [
      { id: "pk-extraction", code: "extraction", title_en: "Extraction", tenant_id: null },
      { id: "pk-drafting", code: "drafting", title_en: "Drafting", tenant_id: null },
      { id: "pk-own", code: "drafting", title_en: "Our drafting", tenant_id: "t-1" },
    ];
    const options = (testId: string) =>
      [...document.querySelectorAll<HTMLElement>(`[data-testid^="${testId}-option-"]`)].map((el) => [
        el.dataset.testid!.slice(`${testId}-option-`.length),
        el.textContent,
      ]);

    async function openSplitMenu(id: string) {
      const details = byId(`coverage-btn-change-mode-${id}`)!.closest("details")!;
      await click(details.querySelector("summary"));
      expect(details.open).toBe(true);
      await click(byId(`coverage-btn-change-mode-${id}`));
    }

    it("puts the step in any lane, and returns a hand-set one to the computed split", async () => {
      await renderPanel("s3");
      await openSplitMenu("s3");

      expect(options("coverage-btn-change-mode-s3")).toEqual([
        ["automatable", enMessages.coverage.laneAi],
        ["draft_then_review", enMessages.coverage.laneReview],
        ["blocked_judgment", enMessages.coverage.lanePeople],
      ]);
      // Nothing set by hand: nothing to return.
      expect(byId("coverage-btn-change-mode-s3-reset")).toBeNull();

      for (const mode of ["automatable", "draft_then_review", "blocked_judgment"]) {
        // A new row, as the reading after the save before brings.
        await renderPanel({ ...stepOf("s3") });
        if (!byId(`coverage-btn-change-mode-s3-option-${mode}`)) await click(byId("coverage-btn-change-mode-s3"));
        await click(byId(`coverage-btn-change-mode-s3-option-${mode}`));
        expect(updateStep).toHaveBeenLastCalledWith("s3", { manual_mode: mode });
      }

      await renderPanel({ ...stepOf("s3"), mode_manual: true, awaits_role: true });
      if (!byId("coverage-btn-change-mode-s3-reset")) await click(byId("coverage-btn-change-mode-s3"));
      expect(text("coverage-btn-change-mode-s3-reset")).toBe(enMessages.coverage.manualReset);
      await click(byId("coverage-btn-change-mode-s3-reset"));
      expect(updateStep).toHaveBeenLastCalledWith("s3", { manual_mode: null });
    }, 15_000);

    it("picks the AI role from the packs, the company's own named as its own", async () => {
      await renderPanel("s3", { packs: PACKS });
      await click(byId("coverage-btn-change-pack-s3"));

      expect(onLoadPacks).toHaveBeenCalled();
      expect(options("coverage-btn-change-pack-s3")).toEqual([
        ["extraction", "Extraction"],
        ["drafting", "Drafting"],
        ["own-drafting", "Our drafting (your own)"],
      ]);
      expect(byId("coverage-btn-change-pack-s3-reset")).toBeNull();
      await click(byId("coverage-btn-change-pack-s3-option-own-drafting"));
      expect(updateStep).toHaveBeenLastCalledWith("s3", { manual_pack_id: "pk-own" });

      await renderPanel(
        { ...stepOf("s3"), agent: { ...ROLE("extraction"), pack_manual: true } },
        { packs: PACKS },
      );
      if (!byId("coverage-btn-change-pack-s3-reset")) await click(byId("coverage-btn-change-pack-s3"));
      await click(byId("coverage-btn-change-pack-s3-reset"));
      expect(updateStep).toHaveBeenLastCalledWith("s3", { manual_pack_id: null });
    });

    it("asks for the AI role of a step put in an AI lane, and claims nothing for it", async () => {
      await renderPanel(AWAITING);

      expect(panel().dataset.lane).toBe("ai");
      expect(panel().textContent).toContain(enMessages.coverage.aiRoleChoose);
      // No AI quality on an AI nobody picked, and no "nobody yet" for people.
      expect(text("coverage-plain-s13")).toBe(enMessages.coverage.plainNoRole);
      expect(byId("coverage-quality-s13")).toBeNull();
      // An instruction is written for a role: none until one is chosen.
      expect(byId("coverage-btn-get-skill-s13")).toBeNull();
      // ...and the role is chosen right here.
      expect(byId("coverage-btn-change-pack-s13")).not.toBeNull();
      expect(byId("coverage-nobody-s13")).toBeNull();
      expect(panel().textContent).not.toMatch(/nobody yet/i);
    });

    it("says AI does it where a role matches the step put in an AI lane, with no word on how well", async () => {
      // HRP-1416: the role the codes found takes the step; nobody named it.
      await renderPanel({ ...stepOf("s5"), mode_manual: true, awaits_role: true });

      expect(text("coverage-plain-s5")).toBe(enMessages.coverage.plainAi);
      expect(text("coverage-step-hours-s5")).toBe("368 h → 0 h a year");
      expect(byId("coverage-quality-s5")).toBeNull();
      // Its role is there, so an instruction can be written for it.
      expect(byId("coverage-btn-get-skill-s5")).not.toBeNull();

      // HRP-1417: the row's word is read, not worked out again.
      await renderPanel({ ...stepOf("s5"), mode_manual: true, awaits_role: false });
      expect(byId("coverage-quality-s5")).not.toBeNull();
    });

    // HRP-1416: rows the backend computed - whoever is on the step.
    it.each([
      ["ai/no-role/no-bot/no-code/free", "ai"],
      ["ai/no-role/no-bot/no-code/matched", "ai"],
      ["ai/no-role/no-bot/no-code/assigned", "ai"],
      ["ai/no-role/no-bot/code/free", "ai"],
      ["ai-by-hand/no-role/no-bot/no-code/free", "ai"],
      ["review/no-role/no-bot/no-code/free", "review"],
      ["review-required/no-role/no-bot/no-code/free", "review"],
      ["review-by-hand/no-role/no-bot/no-code/free", "review"],
    ])("keeps the hours of a step no AI role takes with people: %s", async (name, lane) => {
      for (const tenant of ["company", "demo"] as const) {
        const row = realStep(name, tenant);
        await renderPanel(row);
        expect(panel().dataset.lane).toBe(lane);
        expect(text(`coverage-plain-${row.step_id}`)).toBe(enMessages.coverage.plainNoRole);
        expect(text(`coverage-step-hours-${row.step_id}`)).toBe("100 h a year");
        expect(panel().textContent).toContain(enMessages.coverage.timePeople);

        // The table's line reads the same, in the lane of the step.
        await render(
          <InProcess>
            <ProcessTable
              coverage={{ ...COVERAGE, steps: [row] }}
              focus={null}
              selected={null}
              openItems={0}
              onSelect={() => {}}
            />
          </InProcess>,
        );
        expect(byId(`coverage-match-row-${row.step_id}`)!.dataset.lane).toBe(lane);
        expect(text(`coverage-match-row-${row.step_id}`)).toContain("100 h");
        expect(text(`coverage-match-row-${row.step_id}`)).not.toContain("→");
      }
    });

    it("keeps the time of a step nobody classified as it was: one number, in no lane", async () => {
      const row = realStep("unclassified/no-role/no-bot/no-code/free");
      await renderPanel(row);

      expect(text(`coverage-step-hours-${row.step_id}`)).toBe("100 h a year");
      expect(panel().textContent).toContain(enMessages.coverage.timeUnclassified);
    });

    it("shows a step kept with people as theirs: the person, not the AI role", async () => {
      await renderPanel(KEPT);

      expect(panel().dataset.lane).toBe("people");
      expect(byId("coverage-executor-s14-suggested")!.textContent).toContain("Petr Sokol");
      expect(byId("coverage-agent-s14")).toBeNull();
    });

    it("does not say who steps in when the bot is down on a step no bot does", async () => {
      // Suspected bug: BackupSection shows for any verdict-agent row with
      // candidates, also one kept with people by hand.
      await renderPanel(KEPT);
      expect(byId("coverage-human-s14")).toBeNull();
    });
  });

  it("tells an editor how to split a step not split yet, and a reader only that it is not", async () => {
    const unsplit = { ...stepOf("s12"), hours_per_year: 30 };
    await renderPanel(unsplit);
    expect(text("coverage-plain-s12")).toBe(enMessages.coverage.plainUnclassified);
    expect(panel().textContent).toContain(enMessages.coverage.timeUnclassified);

    await renderPanel(unsplit, { canEdit: false });
    expect(text("coverage-plain-s12")).toBe(enMessages.coverage.plainUnclassifiedReadOnly);
    expect(panel().textContent).toContain(enMessages.coverage.timeUnclassified);
  });

  describe("what the split means and what it rests on, each said once (HRP-1378)", () => {
    const say = enMessages.coverage;
    const named = (name: string, over: Partial<CoverageStep> = {}): CoverageStep => ({
      ...realStep(name),
      tentative: false,
      ...over,
    });
    const needs = (row: CoverageStep) => say.whyNeeds.replace("{capabilities}", row.codes.join(", "));
    /** The grey block's lines, and those of "Why this split" (null - no section). */
    const said = (row: CoverageStep) => {
      const grey = byId(`coverage-plain-${row.step_id}`)!.closest("section")!;
      const why = byId(`coverage-why-${row.step_id}`);
      return {
        grey: [...grey.children].map((el) => el.textContent),
        why: why && [...why.querySelectorAll("p")].map((el) => el.textContent),
      };
    };

    const AI = named("ai/role/bot/no-code/free");
    const NO_ROLE = named("ai/no-role/no-bot/no-code/free");
    const NO_ROLE_REVIEW = named("review/no-role/no-bot/no-code/free");
    const WAITS = named("ai-by-hand/no-role/no-bot/no-code/free");
    const WAITS_REVIEW = named("review-by-hand/no-role/no-bot/no-code/free");
    const FOUND = { ...AI, mode_manual: true, awaits_role: true };
    const CODE = named("ai/role/bot/code/free");
    const CODE_REVIEW = named("review/role/bot/code/free");
    const REVIEW = named("review/role/bot/no-code/free");
    const PEOPLE = named("people/no-role/no-bot/no-code/free");
    const ON_SITE = named("physical/no-role/no-bot/no-code/free");
    const BY_HAND = named("people/role/bot/no-code/free");
    const OUT = named("out-of-scope/no-role/no-bot/no-code/free");
    const NO_CODES = named("no-capability/no-role/no-bot/no-code/free");

    it.each<[string, CoverageStep, string[], string[]]>([
      ["AI, quality known", AI, [say.laneAi, say.plainAi], [needs(AI), say.qualityStrong]],
      ["AI, no role", NO_ROLE, [say.laneAi, say.plainNoRole], [needs(NO_ROLE), say.qualityStrong]],
      ["a check, no role", NO_ROLE_REVIEW, [say.laneReview, say.plainNoRole], [needs(NO_ROLE_REVIEW)]],
      ["waits for its role", WAITS, [say.laneAi, say.plainNoRole], [needs(WAITS), say.whyManual]],
      ["a check that waits for its role", WAITS_REVIEW, [say.laneReview, say.plainNoRole], [needs(WAITS_REVIEW), say.whyManual]],
      ["waits, a role found by the codes", FOUND, [say.laneAi, say.plainAi], [needs(FOUND), say.whyManual]],
      ["code does it", CODE, [say.laneAiCode, say.plainAiCode], [needs(CODE)]],
      ["code drafts it", CODE_REVIEW, [say.laneReviewCode, say.plainReviewCode], [needs(CODE_REVIEW)]],
      ["a check", REVIEW, [say.laneReview, say.plainReview], [needs(REVIEW)]],
      ["people", PEOPLE, [say.lanePeople, say.plainJudgment], [needs(PEOPLE), say.qualityNo]],
      ["people on the spot", ON_SITE, [say.lanePeople, say.plainOnSite], [needs(ON_SITE), say.qualityStrong]],
      ["set by hand", BY_HAND, [say.lanePeople, say.plainJudgment], [needs(BY_HAND), say.qualityStrong, say.whyManual]],
      ["out of the match", OUT, [say.lanePeople, say.plainOnSite], [needs(OUT)]],
      ["no capability at all", NO_CODES, [say.lanePeople, say.plainAccountability], [say.whyNoCapabilities]],
    ])("%s", async (_name, row, grey, why) => {
      await renderPanel(row);
      expect(said(row)).toEqual({ grey, why });

      // Preliminary: said once, in the grey block.
      await renderPanel({ ...row, tentative: true });
      expect(said(row)).toEqual({ grey: [...grey, say.panelTentative], why });
    });

    // "AI gives a draft a person finishes" is what the lane of a check says.
    it.each([
      ["AI", AI, [true, true, true, true]],
      ["a check", REVIEW, [true, false, true, true]],
      ["people", PEOPLE, [true, true, true, true]],
    ] as const)("how well AI does it is left out only where the lane says it: %s", async (_name, row, shown) => {
      const words = { no: say.qualityNo, draft: say.qualityDraft, strong: say.qualityStrong, better_than_human: say.qualityBetter };
      const got = [];
      for (const [quality, word] of Object.entries(words)) {
        await renderPanel({ ...row, quality: quality as keyof typeof words });
        got.push(said(row).why!.includes(word));
      }
      expect(got).toEqual(shown);
    });

    it.each([
      ["an editor", {}, say.plainUnclassified],
      ["a reader", { canEdit: false }, say.plainUnclassifiedReadOnly],
      ["an archived process", { canEdit: false, archived: true }, say.plainUnclassifiedReadOnly],
    ])("a step not split yet has no reasons: %s", async (_name, props, plain) => {
      const row = named("unclassified/no-role/no-bot/no-code/free");
      await renderPanel(row, props);
      expect(said(row)).toEqual({ grey: [say.lanePeople, plain], why: null });
    });

    it("the chip is in the grey block; without a description and an area the head is the title alone", async () => {
      await renderPanel({ ...AI, description: null, subject_area: null }, { canEdit: false });
      const chip = byId(`coverage-verdict-${AI.step_id}`)!;
      expect(chip.dataset.verdict).toBe("agent");
      expect(chip.nextElementSibling).toBe(byId(`coverage-plain-${AI.step_id}`));
      const heading = panel().querySelector("h3")!;
      expect(heading.nextElementSibling).toBeNull();
    });
  });

  it("lists only the capabilities none of the assigned people has confirmed", async () => {
    await renderPanel(PAIR, { capabilityLabel: (code) => `cap:${code}` });

    expect(byId("coverage-executor-s15")!.textContent).toContain("Ivan Roe");
    expect(text("coverage-executor-unmatched-s15")).toBe("Not confirmed by an assessment: cap:P2");
  });

  it("links a step handed to hiring to its vacancy, with no second hire need", async () => {
    await renderPanel(HANDED);

    const link = byId("coverage-link-vacancy-s16")!;
    expect(link.getAttribute("href")).toBe("/recruitment/requisitions/v-1");
    expect(link.textContent).toBe(enMessages.coverage.goToVacancy);
    expect(byId("coverage-btn-hire-s16")).toBeNull();
  });

  it("lets an editor pick the step's subject area", async () => {
    // HRP-1281: the area decides whose people the step is offered.
    await renderPanel({ ...stepOf("s3"), subject_area: "sales" });
    const picker = byId("coverage-step-subject-area-s3") as HTMLSelectElement;
    expect(picker.value).toBe("sales");
    await act(async () => {
      picker.value = "legal";
      picker.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(updateStep).toHaveBeenCalledWith("s3", { subject_area: "legal" });
    expect(onSaved).toHaveBeenCalledWith({ id: "s3", subject_area: "legal" });
  });

  it("shows a reader the step's subject area as text", async () => {
    await renderPanel({ ...stepOf("s3"), subject_area: "sales" }, { canEdit: false });
    const shown = byId("coverage-step-subject-area-s3")!;
    expect(shown.tagName).not.toBe("SELECT");
    expect(shown.textContent).toBe("Subject area: Sales");
  });

  it("says nothing about the area to a reader of a step without one", async () => {
    await renderPanel({ ...stepOf("s3"), subject_area: null }, { canEdit: false });
    expect(byId("coverage-step-subject-area-s3")).toBeNull();
  });
});

// --- the process view ------------------------------------------------------------

function workStep(id: string, position: number): WorkStep {
  return makeWorkStep({
    id,
    position,
    title: `Step ${position}`,
    hours_per_run: 1,
    runs_per_year: 10,
    state: "accepted",
  });
}
const WORK_STEPS = STEPS.map((s) => workStep(s.step_id, s.position));

describe("ProcessView", () => {
  it("edits the hours of every step that counts, on-site ones included", async () => {
    // An out-of-scope step is people's hours now; one not split yet is not.
    await render(
      <InProcess containerId="c-1" canEdit canOpenHireNeed={false} canRegisterAgent={false}>
        <ProcessView
          view="map"
          coverage={COVERAGE}
          steps={WORK_STEPS}
          primitives={[]}
          focus={null}
          openItems={11}
          selected={null}
          onSelect={() => {}}
          hoursOpen
          onHoursOpen={() => {}}
        />
      </InProcess>,
    );

    expect(byId("coverage-weights-step-s8")).not.toBeNull();
    expect(byId("coverage-weights-step-s12")).toBeNull();
    expect(document.querySelectorAll('li[data-testid^="coverage-weights-step-"]')).toHaveLength(11);
  }, 15_000);

  it("shows the step's note in its panel as the company wrote it, and nothing without one (HRP-1326)", async () => {
    // A reader's view: the note is read, not edited, here.
    const view = (notes: string | null) =>
      render(
        <InProcess containerId="c-1" canEdit={false} canOpenHireNeed={false} canRegisterAgent={false}>
          <ProcessView
            view="map"
            coverage={COVERAGE}
            steps={WORK_STEPS.map((s) => (s.id === "s5" ? { ...s, notes } : s))}
            primitives={[]}
            focus={null}
            openItems={11}
            selected="s5"
            onSelect={() => {}}
            hoursOpen={false}
            onHoursOpen={() => {}}
          />
        </InProcess>,
      );

    const written = "Today <b>Anna</b> does it by hand.\nA script takes it over next quarter.";
    await view(`  ${written}\n`);
    const block = byId("coverage-step-notes-s5")!;
    expect(block.textContent).toBe(`${enMessages.coverage.panelNote}${written}`);
    // Text, not markup; the line break is kept, a long word wraps.
    expect(block.querySelector("b")).toBeNull();
    expect(block.lastElementChild!.className).toContain("whitespace-pre-wrap");
    expect(block.lastElementChild!.className).toContain("[overflow-wrap:anywhere]");
    // A long one scrolls in a box of its own height (review, HRP-1326).
    expect(block.lastElementChild!.className).toContain("max-h-40 overflow-y-auto");
    // The keyboard reaches the box and scrolls it; it is named by its heading.
    const box = block.lastElementChild as HTMLElement;
    expect([box.getAttribute("role"), box.tabIndex]).toEqual(["region", 0]);
    expect(document.getElementById(box.getAttribute("aria-labelledby")!)!.textContent).toBe(
      enMessages.coverage.panelNote,
    );
    // Another step's panel shows its own note, none here.
    expect(byId("coverage-step-notes-s4")).toBeNull();

    for (const empty of [null, "", "  \n "]) {
      await view(empty);
      expect(byId("coverage-step-panel")).not.toBeNull();
      expect(byId("coverage-step-notes-s5")).toBeNull();
    }
  });

  it("gives the keyboard to the opened step, and back to its card on close", async () => {
    // The page's side: the selection the view reports.
    function Page() {
      const [selected, setSelected] = useState<string | null>(null);
      return (
        <InProcess containerId="c-1" canEdit canOpenHireNeed={false} canRegisterAgent={false}>
          <ProcessView
            view="map"
            coverage={COVERAGE}
            steps={WORK_STEPS}
            primitives={[]}
            focus={null}
            openItems={11}
            selected={selected}
            onSelect={setSelected}
            hoursOpen={false}
            onHoursOpen={() => {}}
          />
        </InProcess>
      );
    }
    const frame = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      cb(0);
      return 0;
    });
    await render(<Page />);

    await click(byId("coverage-match-row-s5"));
    expect(document.activeElement!.tagName).toBe("H3");
    expect(document.activeElement!.textContent).toBe("Step 5");

    await click(byId("coverage-step-panel-close"));
    expect(byId("coverage-step-panel")).toBeNull();
    expect(document.activeElement).toBe(byId("coverage-match-row-s5"));
    frame.mockRestore();
  });
});

// --- the page ----------------------------------------------------------------------

const CONTAINER: WorkContainer = {
  id: "c-1",
  tenant_id: "t-1",
  type: "process",
  title: "Customer onboarding",
  description: "From the first request to the signed contract.",
  goal: null,
  status: "active",
  visibility: "restricted",
  owner_id: null,
  created_by_id: null,
  source: "ai",
  catalog_version: "v1.1",
  gap_default_label: "hire",
  my_access: "manage",
  coverage_summary: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  owner: null,
  preset_breakdown: null,
};

describe("the process page", () => {
  it("opens the map on an old To do link, with Map, Table and Steps tabs", async () => {
    search = "tab=gaps";
    getContainer.mockResolvedValue(CONTAINER);
    listSteps.mockResolvedValue(WORK_STEPS);
    listPrimitives.mockResolvedValue([]);
    latestDecomposition.mockResolvedValue(null);
    getCoverage.mockResolvedValue(COVERAGE);

    await render(<ContainerPage />);

    const tabs = [...document.querySelectorAll<HTMLElement>('[data-testid^="coverage-tab-"]')];
    expect(tabs.map((tab) => tab.dataset.testid)).toEqual(["coverage-tab-map", "coverage-tab-table", "coverage-tab-steps"]);
    expect(byId("coverage-tab-map")!.getAttribute("aria-selected")).toBe("true");
    expect(byId("coverage-map")).not.toBeNull();
    expect(routerReplace).toHaveBeenCalledWith("/coverage/c-1?tab=map", { scroll: false });
    // The answer above the tabs.
    expect(text("coverage-hours-headline")).toBe("2,376 h → 624 h a year");
    expect(byId("coverage-to-finish")!.dataset.open).toBe("4");
  });

  // The download is `bundle.build`, which packs the ready instructions of
  // the steps an AI role takes. One of a step given to a person, or left
  // with no AI role, is not in it: with nothing else ready the download
  // answered 404 behind an active button.
  it.each<[string, Partial<CoverageStep>, boolean]>([
    ["of a step AI takes", {}, true],
    [
      "of a step given to a person",
      { verdict: "human", ai_step: false, executors: [person("e-ivan", "Ivan Roe", { label: "assigned" })] },
      false,
    ],
    ["of a step no AI role takes any more", { verdict: "gap", ai_step: false, hours_lane: "people", agent: null }, false],
  ])("lights the bot kit by what the kit holds: the only ready instruction is %s", async (_case, over, lit) => {
    getContainer.mockResolvedValue(CONTAINER);
    listSteps.mockResolvedValue(WORK_STEPS);
    listPrimitives.mockResolvedValue([]);
    latestDecomposition.mockResolvedValue(null);
    getCoverage.mockResolvedValue({
      ...COVERAGE,
      steps: STEPS.map((s) =>
        s.step_id === "s2" ? { ...s, skill_status: "ready" as const, ...over } : { ...s, skill_status: "none" as const },
      ),
    });
    await render(<ContainerPage />);

    const button = byId("coverage-guide-download") as HTMLButtonElement;
    expect(button.disabled).toBe(!lit);
    expect(button.textContent).toBe(lit ? enMessages.coverage.botKitDownload : enMessages.coverage.botKitAfterFirst);
  });

  it("says what a new breakdown would replace: the work, the steps with run reports, or both", async () => {
    // HRP-1295: the 409 carries `work` (a ready SKILL.md or an edited step)
    // and `run_steps` (steps with reports in 30 days - their bots need new
    // instructions); an older backend sends neither.
    getContainer.mockResolvedValue(CONTAINER);
    listSteps.mockResolvedValue(WORK_STEPS);
    listPrimitives.mockResolvedValue([]);
    latestDecomposition.mockResolvedValue({
      id: "sess-1",
      container_id: "c-1",
      status: "ready",
      phase: null,
      error_code: null,
      error_message: null,
      payload: { steps: [] },
      created_at: "2026-01-01T00:00:00Z",
      finished_at: null,
    });
    getCoverage.mockResolvedValue(COVERAGE);
    const message = "Applying this draft would discard generated skills or edited steps; confirm to replace them";
    const conflict = (detail: unknown) => new ApiError(409, message, detail, "work_apply_would_discard");
    const extra = (work: boolean, runSteps: number) => ({
      code: "work_apply_would_discard",
      message,
      run_steps: runSteps,
      work,
    });
    applyDecomposition.mockReset();
    applyDecomposition
      .mockRejectedValueOnce(conflict(extra(true, 3)))
      .mockRejectedValueOnce(conflict(extra(false, 3)))
      .mockRejectedValueOnce(conflict(message));
    const runs = "3 steps have run reports. Their bots will need the new instructions: the step ids change.";
    const dialog = () => byId("confirm-dialog")!.textContent;
    const apply = async () => {
      if (byId("confirm-dialog")) await click(byId("coverage-apply-force-cancel"));
      await click(byId("coverage-btn-apply-generation"));
    };

    await render(<ContainerPage />);
    // Both: the work and the reports.
    await apply();
    expect(dialog()).toContain(enMessages.coverage.applyForceInstructions);
    expect(dialog()).toContain(runs);

    // Only reports: nothing with an instruction or an edit would go.
    await apply();
    expect(dialog()).not.toContain(enMessages.coverage.applyForceInstructions);
    expect(dialog()).toContain(runs);

    // An older backend's plain detail: as before.
    await apply();
    expect(dialog()).toContain(enMessages.coverage.applyForceInstructions);
    expect(dialog()).not.toContain("run reports");
  }, 30_000);

  describe("the heading (HRP-1255)", () => {
    const LONG =
      "Meetings are held and the CRM is filled in. Commercial offers, rollout plans and maps of the buying committee are prepared, and the risks assessed.";
    const openPage = async (over: Partial<WorkContainer>) => {
      getContainer.mockResolvedValue({ ...CONTAINER, ...over });
      listSteps.mockResolvedValue(WORK_STEPS);
      listPrimitives.mockResolvedValue([]);
      latestDecomposition.mockResolvedValue(null);
      getCoverage.mockResolvedValue(COVERAGE);
      await render(<ContainerPage />);
    };

    it("puts the type and the status after the title, then steps, owner and date", async () => {
      await openPage({
        owner: { user_id: "u-1", name: "Alice Adams", position_title: null, status: "active", active: true, employee_id: null },
      });

      const line = byId("coverage-detail-title")!.parentElement!;
      expect(line.textContent).toBe(
        `Customer onboarding${enMessages.coverage.type_process}${enMessages.coverage.status_active}`,
      );
      expect(line.contains(byId("coverage-detail-status"))).toBe(true);
      expect(text("coverage-detail-meta")).toBe(
        `12 steps · Owner: Alice Adams · Created ${formatDate(CONTAINER.created_at)}`,
      );
      // An accepted process has nothing to accept.
      expect(byId("coverage-detail-accept-hint")).toBeNull();
    }, 15_000);

    it("tells an editor of a draft, right by its status, where the steps are accepted", async () => {
      await openPage({ status: "draft" });

      const hint = byId("coverage-detail-accept-hint")!;
      expect(hint.textContent).toBe(enMessages.coverage.acceptStepsHint);
      expect(hint.parentElement).toBe(byId("coverage-detail-status")!.parentElement);
      await click(hint);
      expect(new URLSearchParams(window.location.search).get("tab")).toBe("steps");
      window.history.replaceState(null, "", window.location.pathname);
    }, 15_000);

    it("shows a short description whole, with no ellipsis and no link", async () => {
      await openPage({});

      expect(text("coverage-detail-goal")).toBe(CONTAINER.description);
      expect(byId("coverage-detail-description-toggle")).toBeNull();
    }, 15_000);

    it("cuts a long goal at about a hundred characters and opens the rest", async () => {
      await openPage({ goal: LONG });

      const shown = text("coverage-detail-goal")!;
      expect(shown.endsWith(`… ${enMessages.coverage.readMore}`)).toBe(true);
      const cut = shown.slice(0, shown.indexOf("…"));
      expect(LONG.startsWith(cut)).toBe(true);
      expect(cut.length).toBeGreaterThan(80);
      expect(cut.length).toBeLessThanOrEqual(100);
      // Whole words only.
      expect(LONG[cut.length]).toBe(" ");

      await click(byId("coverage-detail-description-toggle"));
      expect(text("coverage-detail-about-goal")).toContain(LONG);
    }, 15_000);

    it("leaves no comma hanging before the ellipsis", async () => {
      await openPage({
        goal: "Deliveries arrive at the dock: the paperwork is checked, the pallets are counted against the order, damage is recorded with photos.",
      });

      expect(text("coverage-detail-goal")).toBe(
        `Deliveries arrive at the dock: the paperwork is checked, the pallets are counted against the order… ${enMessages.coverage.readMore}`,
      );
    }, 15_000);

    it("leaves no full stop hanging before the ellipsis", async () => {
      // The limit falls right after a sentence: "done.…" would read as a typo.
      const first = `${"word ".repeat(19)}done.`;
      expect(first).toHaveLength(100);
      await openPage({ goal: `${first} Then something else happens later.` });

      expect(text("coverage-detail-goal")).toBe(
        `${"word ".repeat(19)}done… ${enMessages.coverage.readMore}`,
      );
    }, 15_000);

    it.each([
      ["one long word", "a".repeat(150), "a".repeat(100)],
      ["a link after a short word", `See ${"x".repeat(150)}`, `See ${"x".repeat(96)}`],
      ["nothing but dashes", "-".repeat(150), "-".repeat(100)],
    ])("cuts a text with no break near the limit by characters: %s", async (_name, goal, kept) => {
      await openPage({ goal });

      expect(text("coverage-detail-goal")).toBe(`${kept}… ${enMessages.coverage.readMore}`);
    }, 15_000);

    it.each([
      ["a flag", "🇩🇪"],
      ["an emoji with a skin tone", "👍🏽"],
      ["a letter with a combining accent", "e\u0301"],
    ])("keeps %s at the limit whole", async (_name, sign) => {
      // Counted by what a reader sees, not by code points: the sign is the
      // hundredth character, and takes two of them.
      await openPage({ goal: `${"a".repeat(99)}${sign} and then some more words follow` });

      expect(text("coverage-detail-goal")).toBe(
        `${"a".repeat(99)}${sign}… ${enMessages.coverage.readMore}`,
      );
    }, 15_000);

    it("ends a word at a punctuation mark as at a space", async () => {
      // A hundred characters ending in a whole word, then a full stop: the
      // word stays, it is not dropped for the six characters before it.
      const first = `${"word ".repeat(19)}doing`;
      expect(first).toHaveLength(100);
      await openPage({ goal: `${first}. Then something else happens later.` });

      expect(text("coverage-detail-goal")).toBe(`${first}… ${enMessages.coverage.readMore}`);
    }, 15_000);

    it.each([
      ["a decimal", `${"word ".repeat(19)}ab 12`, ".5 percent of the yearly hours", `${"word ".repeat(19)}ab`],
      ["a domain", `${"word ".repeat(18)}at example`, ".com every working day", `${"word ".repeat(18)}at`],
      ["a time", `${"word ".repeat(19)}at 10`, ":30 in the morning", `${"word ".repeat(19)}at`],
      ["an apostrophe", `${"word ".repeat(19)}a don`, "'t do that again", `${"word ".repeat(19)}a`],
    ])("does not end a word at a mark inside it: %s", async (_name, first, rest, kept) => {
      // "12.5" cut at the dot would read "12…": the mark closes a word only
      // with a space or the end of the text after it.
      expect(first).toHaveLength(100);
      await openPage({ goal: `${first}${rest}` });

      expect(text("coverage-detail-goal")).toBe(`${kept}… ${enMessages.coverage.readMore}`);
    }, 15_000);

    it("reads only the start of a very long goal", async () => {
      // Called on every render: twenty thousand characters are not
      // segmented to show a hundred of them. Each call to the segmenter is
      // counted by what was taken from it.
      const original = Intl.Segmenter.prototype.segment;
      const taken: number[] = [];
      const segment = vi
        .spyOn(Intl.Segmenter.prototype, "segment")
        .mockImplementation(function (this: Intl.Segmenter, input: string) {
          const segments = original.call(this, input);
          const call = taken.push(0) - 1;
          return {
            *[Symbol.iterator]() {
              for (const part of segments) {
                taken[call] += 1;
                yield part;
              }
            },
          } as unknown as Intl.Segments;
        });
      await openPage({ goal: `${"word ".repeat(4000)}end` });
      segment.mockRestore();

      expect(text("coverage-detail-goal")).toBe(
        `${"word ".repeat(20).trimEnd()}… ${enMessages.coverage.readMore}`,
      );
      expect(taken.length).toBeGreaterThan(0);
      // The preview and the few characters after it that decide the cut.
      expect(Math.max(...taken)).toBeLessThanOrEqual(104);
    }, 15_000);

    it.each([".", "?!", "...", ".)"])("shows the goal whole when only %s is past the limit", async (tail) => {
      // An ellipsis in place of a closing mark would hide nothing.
      const goal = `${"word ".repeat(19)}doing${tail}`;
      await openPage({ goal, description: null });

      expect(text("coverage-detail-goal")).toBe(goal);
      expect(byId("coverage-detail-description-toggle")).toBeNull();
    }, 15_000);

    it("never cuts an emoji in half", async () => {
      // Counted by characters, not by UTF-16 units: the odd offset would
      // leave half a surrogate pair at the cut.
      await openPage({ goal: `a${"😀".repeat(120)}` });

      const shown = text("coverage-detail-goal")!;
      expect(shown).toBe(`a${"😀".repeat(99)}… ${enMessages.coverage.readMore}`);
      expect(shown.isWellFormed()).toBe(true);

      // And a hundred of them fit whole, though they take two hundred units.
      act(() => root.unmount());
      root = createRoot(container);
      await openPage({ goal: "😀".repeat(100), description: null });
      expect(text("coverage-detail-goal")).toBe("😀".repeat(100));
    }, 15_000);

    it("keeps the link by a short goal: the description is behind it", async () => {
      await openPage({ goal: "Sign the contract sooner." });

      expect(text("coverage-detail-goal")).toBe(
        `Sign the contract sooner. ${enMessages.coverage.readMore}`,
      );
    }, 15_000);
  });

  it("asks for nothing on an archived process, and comes back to work on a restore", async () => {
    // HRP-1286: what was to do reads as what is not done, the table's next
    // actions are off, and nothing invites to accept or generate. Restore
    // brings the status the server answers with, and the coverage is read
    // again - no reload of the page.
    search = "tab=table";
    getContainer.mockResolvedValue({ ...CONTAINER, status: "archived" });
    listSteps.mockResolvedValue(WORK_STEPS);
    listPrimitives.mockResolvedValue([]);
    latestDecomposition.mockResolvedValue(null);
    getCoverage.mockReset().mockResolvedValue(COVERAGE);
    updateContainer.mockReset().mockResolvedValue({ ...CONTAINER, status: "draft" });
    const heading = () => byId("coverage-to-finish")!.querySelector("h2")!.textContent;
    const next = () => byId("coverage-btn-next-s7") as HTMLButtonElement;

    await render(<ContainerPage />);

    expect(byId("coverage-detail-status")!.dataset.status).toBe("archived");
    expect(heading()).toBe(enMessages.coverage.toFinishTitleArchived);
    expect(next().disabled).toBe(true);
    expect(byId("coverage-detail-accept-hint")).toBeNull();
    expect(byId("coverage-btn-generate")).toBeNull();
    expect(byId("coverage-to-finish-create-all")).toBeNull();
    expect(getCoverage).toHaveBeenCalledTimes(1);
    // The page hands the archive down to the step panel: the off instruction
    // button names it as the reason.
    await click(byId("coverage-match-row-s3"));
    expect((byId("coverage-btn-get-skill-s3") as HTMLButtonElement).title).toBe(enMessages.coverage.archivedReadOnly);
    // And to the AI roles guide under the map.
    expect(byId("coverage-guide-skill-s3")!.title).toBe(enMessages.coverage.archivedReadOnly);

    await click(byId("coverage-btn-actions"));
    expect(byId("coverage-btn-archive")).toBeNull();
    expect(byId("coverage-btn-edit")).toBeNull();
    await click(byId("coverage-btn-restore"));

    expect(updateContainer).toHaveBeenCalledExactlyOnceWith("c-1", { status: "draft" });
    expect(byId("coverage-detail-status")!.dataset.status).toBe("draft");
    expect(heading()).toBe(enMessages.coverage.toFinishTitle);
    expect(next().disabled).toBe(false);
    expect(byId("coverage-detail-accept-hint")).not.toBeNull();
    expect(getCoverage).toHaveBeenCalledTimes(2);
  }, 15_000);

  it("does not say how to get steps on an archived process without any", async () => {
    getContainer.mockResolvedValue({ ...CONTAINER, status: "archived" });
    listSteps.mockResolvedValue([]);
    listPrimitives.mockResolvedValue([]);
    latestDecomposition.mockResolvedValue(null);
    getCoverage.mockResolvedValue({ ...COVERAGE, steps: [] });

    await render(<ContainerPage />);

    expect(text("coverage-coverage-empty")).toBe(enMessages.coverage.noStepsTitle);
  }, 15_000);

  // HRP-1313: the demo's own process, unchanged, gets prepared steps and
  // nothing is charged - the confirmation stays, the price goes.
  it.each([
    [false, `${enMessages.coverage.generateConfirm} It costs 120 credits.`],
    [true, enMessages.coverage.generateConfirm],
  ])("names the price of a breakdown unless it is the demo preset (%s)", async (preset, said) => {
    instructionCost = 120;
    getContainer.mockResolvedValue({ ...CONTAINER, preset_breakdown: preset });
    listSteps.mockResolvedValue([]);
    listPrimitives.mockResolvedValue([]);
    latestDecomposition.mockResolvedValue(null);
    getCoverage.mockResolvedValue({ ...COVERAGE, steps: [] });

    await render(<ContainerPage />);
    await click(byId("coverage-btn-generate"));

    expect(byId("coverage-generate-confirm")).not.toBeNull();
    expect(byId("confirm-dialog")!.textContent).toContain(said);
    expect(/credits/.test(byId("confirm-dialog")!.textContent ?? "")).toBe(!preset);
  }, 15_000);
});
