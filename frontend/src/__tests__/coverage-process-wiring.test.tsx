// @vitest-environment jsdom
//
// HRP-1398: the process page as a whole - what it asks the API for and in
// which order, what a write reads again, and who is offered what. The parts
// have their own tests (coverage-process-screen, coverage-step-bot, ...);
// here the page wires them: a right, the archive, the demo and the reload
// after a write reach every part from one place.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeHuman, makeStep, makeWorkStep } from "./coverage-step-factory";
import { ApiError } from "@/lib/api";
import type {
  Coverage,
  CoverageHuman,
  CoverageStep,
  DecompositionSession,
  WorkContainer,
  WorkStep,
} from "@/lib/api/work";

const api = {
  getCoverage: vi.fn(),
  getContainer: vi.fn(),
  listSteps: vi.fn(),
  listPrimitives: vi.fn(),
  latestDecomposition: vi.fn(),
  updateStep: vi.fn(),
  generateSkill: vi.fn(),
  listPeople: vi.fn(),
  createHireNeed: vi.fn(),
  issueRunKey: vi.fn(),
  listAgents: vi.fn(),
  listPacks: vi.fn(),
  registerAgent: vi.fn(),
  startDecomposition: vi.fn(),
  applyDecomposition: vi.fn(),
  cancelDecomposition: vi.fn(),
};
const toastSuccess = vi.fn();
const toastError = vi.fn();
let demo = false;
let managesRecruitment = true;
let botSkillsOpen = true;
const refresh = vi.fn();

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "c-1" }),
  usePathname: () => "/coverage/c-1",
  useSearchParams: () => new URLSearchParams(window.location.search),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: api,
}));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user: demo ? { tenant_is_demo: true } : null, refresh }),
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({
    canAdminister: true,
    canViewSection: (section: string) => section !== "bot-skills" || botSkillsOpen,
    canManageSection: (section: string) => section !== "recruitment" || managesRecruitment,
  }),
}));
vi.mock("@/hooks/use-cost-confirmation", () => ({ useCostConfirmation: () => ({ cost: null }) }));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError, warning: vi.fn() } }));

const { default: ContainerPage } = await import("@/app/(dashboard)/coverage/[id]/page");
const { ToFinish } = await import("@/components/coverage/to-finish");

// --- a small process: a bot's step, code's step, a draft to check, a gap ----

const ANNA: CoverageHuman = makeHuman({
  employee_id: "e-anna",
  name: "Anna Petrova",
  position: null,
  label: "assessed",
  missing_codes: [],
  score: 87,
});

const STEPS: CoverageStep[] = [
  makeStep({
    step_id: "s1",
    position: 1,
    title: "Sort the requests",
    mode: "automatable",
    lane: "ai",
    hours_lane: "ai",
    ai_step: true,
    agent: makeAgent({ pack_id: "p-triage", pack_code: "triage", agent_id: "a-1", agent_name: "Helpdesk bot" }),
    skill_status: "ready",
    hours_per_year: 100,
  }),
  makeStep({
    step_id: "s2",
    position: 2,
    title: "Sync the records",
    mode: "automatable",
    lane: "ai",
    hours_lane: "ai",
    ai_step: true,
    agent: makeAgent({
      pack_id: "p-triage",
      pack_code: "triage",
      agent_id: "a-sync",
      agent_name: "sync.py",
      agent_manual: true,
      agent_category: "code",
    }),
    code_does: true,
    hours_per_year: 50,
  }),
  makeStep({
    step_id: "s3",
    position: 3,
    title: "Check the documents",
    agent: makeAgent({ pack_id: "p-extraction", pack_code: "extraction" }),
    needs_accountable: true,
    needs_instruction: true,
    open_items: ["checkers", "bots", "instructions"],
    candidates: [ANNA],
    candidates_count: 1,
    hours_per_year: 400,
    review_human_share: 50,
  }),
  makeStep({
    step_id: "s4",
    position: 4,
    title: "Approve the payment",
    mode: "blocked_judgment",
    lane: "people",
    hours_lane: "people",
    verdict: "gap",
    ai_step: false,
    quality: "no",
    agent: null,
    todo: "no_owner",
    open_items: ["people"],
    hours_per_year: 40,
  }),
];

const COVERAGE: Coverage = {
  container_id: "c-1",
  status: "active",
  mapping_pending: false,
  candidate_step_ids: ["s1", "s2", "s3"],
  shares: { moves: 25, to_review: 68, stays: 7 },
  hours: { total: 590, moves: 150, to_review: 400, stays: 40, unestimated: 0, to_review_after: 200, freed: 350, automated: 150, fact_30d: null },
  quality: { no: 1, draft: 0, strong: 3, better_than_human: 0 },
  hourly_rate: null,
  hourly_rate_currency: null,
  money: null,
  review_human_share_default: 50,
  bots: [],
  steps: STEPS,
};

const stored = (id: string, over: Partial<WorkStep> = {}): WorkStep =>
  makeWorkStep({
    id,
    position: Number(id.slice(1)),
    title: STEPS.find((s) => s.step_id === id)!.title,
    hours_per_run: 1,
    runs_per_year: 10,
    state: "accepted",
    ...over,
  });
const WORK_STEPS = STEPS.map((s) => stored(s.step_id));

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

const session = (status: DecompositionSession["status"], steps: string[] = []): DecompositionSession => ({
  id: "sess-1",
  container_id: "c-1",
  status,
  phase: null,
  error_code: null,
  error_message: null,
  payload: { steps: steps.map((title) => ({ title })) } as DecompositionSession["payload"],
  created_at: "2026-01-01T00:00:00Z",
  finished_at: null,
});

// --- rendering ---------------------------------------------------------------

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  demo = false;
  managesRecruitment = true;
  botSkillsOpen = true;
  refresh.mockReset();
  refresh.mockResolvedValue(true);
  window.history.replaceState(null, "", "/coverage/c-1");
  for (const fn of [...Object.values(api), toastSuccess, toastError]) fn.mockReset();
  api.getContainer.mockResolvedValue(CONTAINER);
  api.listSteps.mockResolvedValue(WORK_STEPS);
  api.listPrimitives.mockResolvedValue([]);
  api.latestDecomposition.mockResolvedValue(null);
  // A new object on every read, as the API answers: a row read again is
  // another row.
  api.getCoverage.mockImplementation(async () => structuredClone(COVERAGE));
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
});

async function open() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ContainerPage />
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

async function click(id: string) {
  const el = byId(id);
  expect(el, id).toBeTruthy();
  await act(async () => {
    el!.click();
  });
}

/** The tab is in the address: the page draws it on its next render, which the
 * router stands for here. */
async function openSteps() {
  await click("coverage-tab-steps");
  await open();
}

async function type(id: string, value: string) {
  const el = byId(id) as HTMLInputElement;
  expect(el, id).toBeTruthy();
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** Every request so far, in the order it was sent. */
const sent = () =>
  Object.entries(api)
    .flatMap(([name, fn]) => fn.mock.invocationCallOrder.map((at) => [at, name] as const))
    .sort((a, b) => a[0] - b[0])
    .map(([, name]) => name);

/** What opening the page asks for. */
const OPENING = ["getCoverage", "getContainer", "listSteps", "listPrimitives", "latestDecomposition"];
/** The requests after the page opened. */
const since = () => sent().slice(OPENING.length);

// --- what the page reads -------------------------------------------------------

describe("the process page's requests", () => {
  it("reads the coverage, then the process, its steps, the catalog and the last breakdown - each once", async () => {
    await open();

    expect(sent()).toEqual(OPENING);
    expect(byId("coverage-map")).not.toBeNull();
  });
});

describe("the first skill the reader may open (HRP-1363)", () => {
  const LINK = "coverage-link-bot-skill-s1";
  const read = (bot_skill_id: string | null): Coverage => ({
    ...structuredClone(COVERAGE),
    mapping_pending: true, // read again every ten seconds
    steps: STEPS.map((s) => (s.step_id === "s1" ? { ...s, bot_skill_id } : s)),
  });
  const polls = (times: number) => act(async () => void (await vi.advanceTimersByTimeAsync(10_000 * times)));

  beforeEach(() => {
    vi.useFakeTimers();
    botSkillsOpen = false;
  });

  it("opens Bot skills without a reload of the page: the account is read again, then the link is there", async () => {
    refresh.mockImplementation(async () => (botSkillsOpen = true));
    api.getCoverage.mockResolvedValue(read(null));
    await open();
    await click("coverage-match-row-s1");
    expect(refresh).not.toHaveBeenCalled();

    api.getCoverage.mockResolvedValue(read("sk-1"));
    await polls(1);
    expect(refresh).toHaveBeenCalledTimes(1);
    await open(); // the page drawn with the account it was given
    expect(byId(LINK)!.getAttribute("href")).toBe("/bot-skills/sk-1");
  });

  it("asks again with the next reading when the account could not be read, and opens on the answer", async () => {
    refresh.mockResolvedValueOnce(false).mockImplementation(async () => (botSkillsOpen = true));
    api.getCoverage.mockImplementation(async () => read("sk-1"));
    await open();
    await click("coverage-match-row-s1");
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(byId(LINK)).toBeNull();
    await polls(1);
    expect(refresh).toHaveBeenCalledTimes(2);
    await open();
    expect(byId(LINK)).not.toBeNull();
    for (let i = 0; i < 3; i++) await polls(1);
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("gives up after three failures", async () => {
    refresh.mockResolvedValue(false);
    api.getCoverage.mockImplementation(async () => read("sk-1"));
    await open();
    for (let i = 0; i < 5; i++) await polls(1);
    expect(api.getCoverage).toHaveBeenCalledTimes(6);
    expect(refresh).toHaveBeenCalledTimes(3);
  });

  it("does not ask while the last question is unanswered", async () => {
    refresh.mockReturnValue(new Promise(() => {}));
    api.getCoverage.mockImplementation(async () => read("sk-1"));
    await open();
    for (let i = 0; i < 3; i++) await polls(1);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("asks once where the matrix keeps the section closed, and shows no link", async () => {
    // The skill deleted meanwhile, and a new one made: still not asked again.
    const skills = ["sk-1", null, "sk-2", "sk-2"];
    api.getCoverage.mockImplementation(async () => read(skills.shift()!));
    await open();
    await click("coverage-match-row-s1");
    for (let i = 0; i < 3; i++) await polls(1);
    expect(api.getCoverage).toHaveBeenCalledTimes(4);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(byId("coverage-btn-get-skill-s1")).not.toBeNull();
    expect(byId(LINK)).toBeNull();
  });
});

// --- a write, and what is read again ---------------------------------------------

describe("after a write on the process page", () => {
  it("takes the saved step into the page's copy and reads the coverage again, once (the panel's Confirm)", async () => {
    api.updateStep.mockResolvedValue(stored("s3", { accountable_employee_id: "e-anna", notes: "Checked on Fridays" }));
    await open();
    await click("coverage-match-row-s3");
    expect(byId("coverage-step-notes-s3")).toBeNull();

    await click("coverage-accountable-s3-confirm");

    expect(api.updateStep).toHaveBeenCalledExactlyOnceWith("s3", { accountable_employee_id: "e-anna" });
    expect(since()).toEqual(["updateStep", "getCoverage"]);
    // The step as the PATCH answered it, not as the page first read it.
    expect(byId("coverage-step-notes-s3")!.textContent).toContain("Checked on Fridays");
    expect(toastError).not.toHaveBeenCalled();
  });

  it("says why a save failed and reads nothing again", async () => {
    api.updateStep.mockRejectedValue(new Error("Not enough credits."));
    await open();
    await click("coverage-match-row-s3");

    await click("coverage-accountable-s3-confirm");

    expect(toastError).toHaveBeenCalledExactlyOnceWith("Not enough credits.");
    expect(since()).toEqual(["updateStep"]);
    expect((byId("coverage-accountable-s3-confirm") as HTMLButtonElement).disabled).toBe(false);
  });

  it("keeps a change of the split off until the step is read again (Not done by code)", async () => {
    let land: (step: WorkStep) => void = () => {};
    let read: (coverage: Coverage) => void = () => {};
    api.updateStep.mockImplementation(() => new Promise<WorkStep>((resolve) => (land = resolve)));
    await open();
    // The read that follows the save takes its time, as over a network.
    api.getCoverage.mockImplementationOnce(() => new Promise<Coverage>((resolve) => (read = resolve)));
    await click("coverage-match-row-s2");
    const button = () => byId("coverage-btn-not-code-s2") as HTMLButtonElement;

    await click("coverage-btn-not-code-s2");
    expect(api.updateStep).toHaveBeenCalledExactlyOnceWith("s2", {
      by_code: false,
      code_name: null,
      manual_agent_id: null,
    });
    expect(button().disabled).toBe(true);
    expect(since()).toEqual(["updateStep"]);

    await act(async () => land(stored("s2")));
    // Landed, and the coverage is asked for: the row on screen is still the
    // one the change was made from.
    expect(since()).toEqual(["updateStep", "getCoverage"]);
    expect(button().disabled).toBe(true);

    await act(async () => read(structuredClone(COVERAGE)));
    expect(button().disabled).toBe(false);
    expect(since()).toEqual(["updateStep", "getCoverage"]);
  });

  it("lets the change be pressed again when it did not land, with nothing read again", async () => {
    api.updateStep.mockRejectedValue(new Error("offline"));
    await open();
    await click("coverage-match-row-s2");

    await click("coverage-btn-not-code-s2");

    expect(toastError).toHaveBeenCalledExactlyOnceWith("offline");
    expect(since()).toEqual(["updateStep"]);
    expect((byId("coverage-btn-not-code-s2") as HTMLButtonElement).disabled).toBe(false);
  });

  it("saves the hours of several steps and reads the coverage again once", async () => {
    api.updateStep.mockImplementation(async (id: string, patch: Partial<WorkStep>) => stored(id, patch));
    await open();
    await click("coverage-btn-weights");
    await type("coverage-weights-step-s1-input-hours", "2");
    await type("coverage-weights-step-s3-input-hours", "3");

    await click("coverage-btn-weights-save");

    expect(api.updateStep.mock.calls).toEqual([
      ["s1", { hours_per_run: 2 }],
      ["s3", { hours_per_run: 3 }],
    ]);
    expect(since()).toEqual(["updateStep", "updateStep", "getCoverage"]);
    expect(byId("coverage-weights-wizard")).toBeNull();

    // The page's copy took both: opened again, the editor starts from them.
    await click("coverage-btn-weights");
    expect((byId("coverage-weights-step-s1-input-hours") as HTMLInputElement).value).toBe("2");
    expect((byId("coverage-weights-step-s3-input-hours") as HTMLInputElement).value).toBe("3");
  }, 15_000);

  it("keeps the hours that did save when a later step refuses: one read, the editor stays open", async () => {
    api.updateStep
      .mockImplementationOnce(async (id: string, patch: Partial<WorkStep>) => stored(id, patch))
      .mockRejectedValueOnce(new Error("Not enough credits."));
    await open();
    await click("coverage-btn-weights");
    await type("coverage-weights-step-s1-input-hours", "2");
    await type("coverage-weights-step-s3-input-hours", "3");

    await click("coverage-btn-weights-save");

    expect(toastError).toHaveBeenCalledExactlyOnceWith("Not enough credits.");
    expect(since()).toEqual(["updateStep", "updateStep", "getCoverage"]);
    expect(byId("coverage-weights-wizard")).not.toBeNull();
  }, 15_000);

  it("does not send again the hours that did save before a step refused, and keeps what was typed", async () => {
    let refuse = true;
    api.updateStep.mockImplementation(async (id: string, patch: Partial<WorkStep>) => {
      if (id === "s4" && refuse) throw new Error("Not enough credits.");
      return stored(id, patch);
    });
    await open();
    await click("coverage-btn-weights");
    for (const id of ["s1", "s3", "s4"]) await type(`coverage-weights-step-${id}-input-hours`, "2");
    await click("coverage-btn-weights-save");
    expect(api.updateStep.mock.calls.map(([id]) => id)).toEqual(["s1", "s3", "s4"]);
    expect((byId("coverage-weights-step-s4-input-hours") as HTMLInputElement).value).toBe("2");

    refuse = false;
    await click("coverage-btn-weights-save");
    // Saved and paid for: only the refused one goes out.
    expect(api.updateStep.mock.calls.slice(3)).toEqual([["s4", { hours_per_run: 2 }]]);
    expect(since().filter((name) => name === "getCoverage")).toHaveLength(2);
    expect(byId("coverage-weights-wizard")).toBeNull();
  }, 15_000);

  it("closes the hours saved with nothing changed: no PATCH, nothing read again", async () => {
    await open();
    await click("coverage-btn-weights");
    await click("coverage-btn-weights-save");

    expect(since()).toEqual([]);
    expect(byId("coverage-weights-wizard")).toBeNull();
  });

  it("keeps the view and the panel when the reading after a save fails: a line with Try again, the step held", async () => {
    api.updateStep.mockResolvedValue(stored("s3", { accountable_employee_id: "e-anna" }));
    await open();
    await click("coverage-match-row-s3");
    api.getCoverage.mockRejectedValueOnce(new Error("offline"));
    await click("coverage-accountable-s3-confirm");
    const confirm = () => byId("coverage-accountable-s3-confirm") as HTMLButtonElement;
    expect(byId("coverage-map")).not.toBeNull();
    expect(byId("coverage-step-panel")).not.toBeNull();
    expect(byId("coverage-coverage-load-failed")!.textContent).toContain(enMessages.coverage.coverageStale);
    // The row is from before the save: the same paid change once more.
    expect(confirm().disabled).toBe(true);

    await click("coverage-coverage-load-retry");
    expect(byId("coverage-coverage-load-failed")).toBeNull();
    expect(confirm().disabled).toBe(false);
  });

  it("keeps the keyboard in the window whose save was refused, not in the panel under it", async () => {
    let refuse: (err: Error) => void = () => {};
    api.updateStep.mockImplementation(() => new Promise<WorkStep>((_, reject) => (refuse = reject)));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-btn-step-hours-s3");
    await type("coverage-weights-step-s3-input-hours", "2");
    const save = byId("coverage-btn-weights-save") as HTMLButtonElement;
    await act(async () => save.focus());
    await click("coverage-btn-weights-save");
    // jsdom leaves the keyboard on a control turned off; a browser drops it.
    // `blur` does nothing on one that is off, and Base UI would answer it.
    await act(async () => {
      const stop = (e: Event) => e.stopImmediatePropagation();
      window.addEventListener("focusout", stop, true);
      save.disabled = false;
      save.blur();
      save.disabled = true;
      window.removeEventListener("focusout", stop, true);
    });
    expect(document.activeElement).toBe(document.body);

    await act(async () => refuse(new Error("Not enough credits.")));
    expect(document.activeElement).toBe(byId("coverage-weights-wizard"));
  }, 15_000);

  it("keeps a window open with what is typed there when the reading fails under it", async () => {
    let refuse = true;
    api.updateStep.mockImplementation(async (id: string, patch: Partial<WorkStep>) => {
      if (id === "s3" && refuse) throw new Error("Not enough credits.");
      return stored(id, patch);
    });
    await open();
    await click("coverage-btn-weights");
    for (const id of ["s1", "s3"]) await type(`coverage-weights-step-${id}-input-hours`, "2");
    api.getCoverage.mockRejectedValueOnce(new Error("offline"));
    await click("coverage-btn-weights-save");

    expect(byId("coverage-coverage-load-failed")).not.toBeNull();
    expect((byId("coverage-weights-step-s3-input-hours") as HTMLInputElement).value).toBe("2");
    refuse = false;
    await click("coverage-btn-weights-save");
    expect(api.updateStep.mock.calls.slice(2)).toEqual([["s3", { hours_per_run: 2 }]]);
    expect(byId("coverage-coverage-load-failed")).toBeNull();
  }, 15_000);

  it("shows the load error in place of the view when nothing was read before", async () => {
    api.getCoverage.mockRejectedValueOnce(new Error("offline"));
    await open();
    expect(byId("coverage-map")).toBeNull();
    expect(byId("coverage-coverage-load-failed")!.textContent).toContain(enMessages.common.loadFailed);

    await click("coverage-coverage-load-retry");
    expect(byId("coverage-map")).not.toBeNull();
  });

  const isOff = (id: string) => (byId(id) as HTMLButtonElement).disabled;

  it.each<[string, () => Promise<void>]>([
    ["closed and opened again", async () => {
      await click("coverage-step-panel-close");
      expect(byId("coverage-step-panel")).toBeNull();
      await click("coverage-match-row-s3");
    }],
    ["left for another step and back", async () => {
      await click("coverage-match-row-s2");
      expect(isOff("coverage-btn-not-code-s2")).toBe(false);
      await click("coverage-match-row-s3");
    }],
  ])("holds the step while its change is out, the panel %s", async (_, away) => {
    let land: (step: WorkStep) => void = () => {};
    api.updateStep.mockImplementation(() => new Promise<WorkStep>((resolve) => (land = resolve)));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-accountable-s3-confirm");
    await away();
    expect(isOff("coverage-accountable-s3-confirm")).toBe(true);
    await click("coverage-accountable-s3-confirm");
    expect(api.updateStep).toHaveBeenCalledTimes(1);

    await act(async () => land(stored("s3")));
    expect(isOff("coverage-accountable-s3-confirm")).toBe(false);
  });

  it.each([
    ["before", [0, 1]],
    ["after", [1, 0]],
  ])("does not free a step whose first change is read %s its second one lands", async (_, order) => {
    const lands: ((step: WorkStep) => void)[] = [];
    const reads: ((coverage: Coverage) => void)[] = [];
    api.updateStep.mockImplementation(() => new Promise<WorkStep>((resolve) => lands.push(resolve)));
    await open();
    api.getCoverage.mockImplementation(() => new Promise<Coverage>((resolve) => reads.push(resolve)));
    await click("coverage-match-row-s2");
    await type("coverage-code-name-s2", "Python");
    await act(async () => byId("coverage-code-name-s2")!.dispatchEvent(new FocusEvent("focusout", { bubbles: true })));
    await click("coverage-btn-not-code-s2");
    await act(async () => lands[0](stored("s2")));
    expect(api.updateStep).toHaveBeenCalledTimes(2);

    const answers = [() => reads[0](structuredClone(COVERAGE)), () => lands[1](stored("s2"))];
    for (const i of order) {
      await act(async () => answers[i]());
      expect(isOff("coverage-btn-not-code-s2")).toBe(true);
    }
    await act(async () => reads[1](structuredClone(COVERAGE)));
    expect(isOff("coverage-btn-not-code-s2")).toBe(false);
  });

  it("holds the step's panel for a change saved from a window, until the step is read again", async () => {
    let read: (coverage: Coverage) => void = () => {};
    api.listPeople.mockResolvedValue([
      { employee_id: "e-olga", user_id: "u-olga", name: "Olga Berg", email: null, position_title: null, assignable: true },
    ]);
    api.updateStep.mockResolvedValue(stored("s3"));
    await open();
    await click("coverage-match-row-s3");
    api.getCoverage.mockImplementationOnce(() => new Promise<Coverage>((resolve) => (read = resolve)));
    await click("coverage-btn-assign-accountable-s3");
    await click("coverage-modal-assign-option-e-olga");
    expect(byId("coverage-modal-assign")).toBeNull();
    expect(isOff("coverage-accountable-s3-confirm")).toBe(true);

    await act(async () => read(structuredClone(COVERAGE)));
    expect(isOff("coverage-accountable-s3-confirm")).toBe(false);
  }, 15_000);

  it("a series holds every step of it: another one's panel is off, freed by the refusal or by the reading", async () => {
    // s1 and s3 wait for a bot of one role; Put on s1 asks about s3.
    const role = makeAgent({ pack_id: "p-extraction", pack_code: "extraction" });
    const claude = { agent_id: "a-claude", name: "Claude", pack_id: "p-extraction", pack_code: "extraction" };
    const both: Coverage = {
      ...COVERAGE,
      bots: [claude],
      steps: COVERAGE.steps.map((s) =>
        s.step_id === "s1" || s.step_id === "s3" || s.step_id === "s2"
          ? { ...STEPS[2], step_id: s.step_id, position: s.position, title: s.title, agent: role, fitting_bot_ids: ["a-claude"] }
          : s,
      ),
    };
    api.getCoverage.mockImplementation(async () => structuredClone(both));
    const out: { land: (step: WorkStep) => void; refuse: (err: Error) => void }[] = [];
    api.updateStep.mockImplementation(
      () => new Promise<WorkStep>((land, refuse) => out.push({ land, refuse })),
    );
    await open();
    await click("coverage-match-row-s1");
    await click("coverage-btn-put-bot-s1-a-claude");
    await click("coverage-bot-series-all");
    expect(api.updateStep).toHaveBeenCalledTimes(1);

    // Not its turn yet, and held all the same.
    await click("coverage-match-row-s3");
    expect(isOff("coverage-accountable-s3-confirm")).toBe(true);
    expect(isOff("coverage-btn-put-bot-s3-a-claude")).toBe(true);
    await click("coverage-accountable-s3-confirm");
    expect(api.updateStep).toHaveBeenCalledTimes(1);

    let read: (coverage: Coverage) => void = () => {};
    api.getCoverage.mockImplementationOnce(() => new Promise<Coverage>((resolve) => (read = resolve)));
    await act(async () => out[0].land(stored("s1", { manual_agent_id: "a-claude" })));
    await act(async () => out[1].refuse(new Error("Not enough credits.")));
    // s2 was refused, s3 never sent: free. s1 is saved: until its row is read.
    expect(isOff("coverage-accountable-s3-confirm")).toBe(false);
    await click("coverage-match-row-s1");
    expect(isOff("coverage-accountable-s1-confirm")).toBe(true);
    await act(async () => read(structuredClone(both)));
    expect(isOff("coverage-accountable-s1-confirm")).toBe(false);
  }, 15_000);

  it("does not take a poll sent before the save for the row the save waits for", async () => {
    vi.useFakeTimers();
    const reads: ((coverage: Coverage) => void)[] = [];
    api.getCoverage.mockResolvedValueOnce({ ...structuredClone(COVERAGE), mapping_pending: true });
    api.updateStep.mockResolvedValue(stored("s3", { accountable_employee_id: "e-anna" }));
    await open();
    await click("coverage-match-row-s3");
    api.getCoverage.mockImplementation(() => new Promise<Coverage>((resolve) => reads.push(resolve)));
    const confirm = () => byId("coverage-accountable-s3-confirm") as HTMLButtonElement;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    await click("coverage-accountable-s3-confirm");
    expect(reads).toHaveLength(2);
    // The poll's answer, from before the save, comes first.
    await act(async () => reads[0](structuredClone(COVERAGE)));
    expect(confirm().disabled).toBe(true);
    await act(async () => reads[1](structuredClone(COVERAGE)));
    expect(confirm().disabled).toBe(false);
  });

  it("does not hold another step's controls for the change of the one left", async () => {
    api.updateStep.mockImplementation(() => new Promise(() => {}));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-accountable-s3-confirm");
    expect((byId("coverage-accountable-s3-confirm") as HTMLButtonElement).disabled).toBe(true);

    await click("coverage-match-row-s2");
    expect((byId("coverage-btn-not-code-s2") as HTMLButtonElement).disabled).toBe(false);
  });

  it("keeps the assign window open with its reason when the save failed", async () => {
    api.listPeople.mockResolvedValue([
      { employee_id: "e-olga", user_id: "u-olga", name: "Olga Berg", email: null, position_title: null, assignable: true },
    ]);
    api.updateStep.mockRejectedValue(new Error("offline"));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-btn-assign-accountable-s3");
    await click("coverage-modal-assign-option-e-olga");

    expect(toastError).toHaveBeenCalledExactlyOnceWith("offline");
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(byId("coverage-modal-assign")).not.toBeNull();
    expect(since()).toEqual(["listPeople", "updateStep"]);
  });

  it("reads the coverage again after a person is named in the assign window", async () => {
    api.listPeople.mockResolvedValue([
      { employee_id: "e-olga", user_id: "u-olga", name: "Olga Berg", email: null, position_title: null, assignable: true },
    ]);
    api.updateStep.mockResolvedValue(stored("s3", { accountable_employee_id: "e-olga" }));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-btn-assign-accountable-s3");

    await click("coverage-modal-assign-option-e-olga");

    expect(api.updateStep).toHaveBeenCalledExactlyOnceWith("s3", { accountable_employee_id: "e-olga" });
    expect(since()).toEqual(["listPeople", "updateStep", "getCoverage"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(enMessages.coverage.assignSaved);
    expect(byId("coverage-modal-assign")).toBeNull();

    // The page's copy took the answer: the window, opened again, offers to
    // clear the person the coverage row does not name yet.
    await click("coverage-btn-assign-accountable-s3");
    expect(byId("coverage-modal-assign-btn-clear")).not.toBeNull();
  }, 15_000);

  it("reads the coverage again after a hire need is opened from a step", async () => {
    api.createHireNeed.mockResolvedValue({ id: "h-1", talent_card_id: "tc-1" });
    await open();
    await click("coverage-match-row-s4");
    await click("coverage-btn-hire-s4");

    await click("coverage-btn-hire-submit");

    expect(api.createHireNeed).toHaveBeenCalledExactlyOnceWith("c-1", {
      step_ids: ["s4"],
      label: "hire",
      internal_search_allowed: true,
    });
    expect(since()).toEqual(["createHireNeed", "getCoverage"]);
    expect(byId("coverage-modal-hire")).toBeNull();
  });

  it.each([
    ["the step panel", "coverage-btn-get-skill-s3"],
    ["the AI roles guide", "coverage-guide-skill-s3"],
  ])("reads the coverage again once a bot instruction is queued from %s", async (_from, button) => {
    api.generateSkill.mockResolvedValue({});
    await open();
    await click("coverage-match-row-s3");

    await click(button);
    await click("coverage-skill-confirm-btn-confirm");

    expect(api.generateSkill).toHaveBeenCalledExactlyOnceWith("s3");
    expect(since()).toEqual(["generateSkill", "getCoverage"]);
    expect(byId("coverage-modal-skill")).toBeNull();
  });

  it("reads the coverage again when a bot instruction could not be queued, and says why", async () => {
    api.generateSkill.mockRejectedValue(new Error("Not enough credits."));
    await open();
    await click("coverage-match-row-s3");

    await click("coverage-btn-get-skill-s3");
    await click("coverage-skill-confirm-btn-confirm");

    expect(api.generateSkill).toHaveBeenCalledExactlyOnceWith("s3");
    expect(since()).toEqual(["generateSkill", "getCoverage"]);
    // The window stays, with the reason in it.
    expect(byId("coverage-skill-error")!.textContent).toBe("Not enough credits.");
  });

  it("reads the coverage again once every missing instruction is queued from To finish", async () => {
    api.generateSkill.mockResolvedValue({});
    await open();

    await click("coverage-to-finish-create-all");
    await click("coverage-to-finish-create-all-confirm");

    expect(api.generateSkill.mock.calls).toEqual([["s3"]]);
    expect(since()).toEqual(["generateSkill", "getCoverage"]);
  });

  it("reads the coverage again when the window with a bot's new run key is closed, not before", async () => {
    api.issueRunKey.mockResolvedValue({ key: "hrp_run_1" });
    await open();
    await click("coverage-match-row-s1");

    await click("coverage-btn-runs-connect-s1");
    expect(api.issueRunKey).toHaveBeenCalledExactlyOnceWith("a-1");
    expect(byId("coverage-runs-key")!.textContent).toBe("hrp_run_1");
    expect(since()).toEqual(["issueRunKey"]);

    await click("coverage-runs-key-done");
    expect(since()).toEqual(["issueRunKey", "getCoverage"]);
  });

  it("reads the coverage again after a bot is put on a step from \"I have a bot for this\"", async () => {
    api.listAgents.mockResolvedValue({
      items: [{ id: "a-x", name: "Parser", pack_id: "p-extraction", pack_code: "extraction" }],
      total: 1,
    });
    api.listPacks.mockResolvedValue([{ id: "p-extraction", code: "extraction", title_en: "Extraction", tenant_id: null }]);
    api.updateStep.mockResolvedValue(stored("s3", { manual_agent_id: "a-x" }));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-btn-use-agent-s3");

    await click("coverage-btn-use-agent-s3-agent-a-x");

    expect(api.updateStep).toHaveBeenCalledExactlyOnceWith("s3", { manual_agent_id: "a-x" });
    expect(since()).toEqual(["listAgents", "listPacks", "updateStep", "getCoverage"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith(enMessages.coverage.botLinked);
  });

  it("has the step with its new bot on the Steps tab at once", async () => {
    api.listAgents.mockResolvedValue({ items: [{ id: "a-x", name: "Parser", pack_id: "p-extraction", pack_code: "extraction" }], total: 1 });
    api.listPacks.mockResolvedValue([{ id: "p-extraction", code: "extraction", title_en: "Extraction", tenant_id: null }]);
    // Whatever the PATCH answers is the page's step from then on.
    api.updateStep.mockResolvedValue(stored("s3", { manual_agent_id: "a-x", manual_pack_id: "p-extraction", title: "Check the papers" }));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-btn-use-agent-s3");
    await click("coverage-btn-use-agent-s3-agent-a-x");
    await openSteps();

    expect((byId("coverage-step-row-s3-title") as HTMLInputElement).value).toBe("Check the papers");
    expect(since()).not.toContain("listSteps");
  });

  it("reads the page once for a bot registered and put on no step", async () => {
    api.listAgents.mockResolvedValue({ items: [], total: 0 });
    api.listPacks.mockResolvedValue([]);
    api.registerAgent.mockResolvedValue({ id: "a-new" });
    api.updateStep.mockRejectedValue(new Error("Not enough credits."));
    await open();
    await click("coverage-match-row-s3");
    await click("coverage-btn-use-agent-s3");
    await type("coverage-btn-use-agent-s3-input", "Mistral");
    await click("coverage-btn-use-agent-s3-save");

    expect(since()).toEqual(["listAgents", "listPacks", "registerAgent", "updateStep", "getCoverage"]);
    expect(toastError).toHaveBeenCalledExactlyOnceWith("Not enough credits.");
    expect(byId("coverage-btn-use-agent-s3-dialog")).not.toBeNull();
  });

  describe("a bot put on several steps from the AI roles guide", () => {
    const USE = "coverage-guide-group-extraction-use-agent";
    const NO_BOT = makeAgent({ pack_id: "p-extraction", pack_code: "extraction" });
    beforeEach(() => {
      const steps = STEPS.map((s) => (s.step_id === "s1" ? { ...s, agent: NO_BOT } : s));
      api.getCoverage.mockImplementation(async () => structuredClone({ ...COVERAGE, steps }));
      api.listAgents.mockResolvedValue({ items: [{ id: "a-x", name: "Parser", pack_id: "p-extraction", pack_code: "extraction" }], total: 1 });
      api.listPacks.mockResolvedValue([{ id: "p-extraction", code: "extraction", title_en: "Extraction", tenant_id: null }]);
    });

    it("reads the coverage once after the whole series", async () => {
      api.updateStep.mockImplementation(async (id: string, patch: Partial<WorkStep>) => stored(id, patch));
      await open();
      await click(USE);
      await click(`${USE}-agent-a-x`);

      expect(api.updateStep.mock.calls.map(([id]) => id)).toEqual(["s1", "s3"]);
      // The process as it is at the press, one reading for the page after the
      // last step, none in between.
      expect(since()).toEqual(["listSteps", "listAgents", "listPacks", "listSteps", "getCoverage", "updateStep", "updateStep", "getCoverage"]);
    });

    it("reads it once when the series stopped midway, with the step that was saved in the page's copy", async () => {
      api.updateStep
        .mockImplementationOnce(async (id: string, patch: Partial<WorkStep>) => stored(id, { ...patch, title: "Sort the mail" }))
        .mockRejectedValueOnce(new Error("Not enough credits."));
      await open();
      await click(USE);
      await click(`${USE}-agent-a-x`);

      expect(toastError).toHaveBeenCalledExactlyOnceWith(
        expect.stringContaining("The bot is on 1 of 2 steps; the rest are unchanged. Put it on again to finish them. Reason: Not enough credits."),
      );
      expect(since().slice(-4)).toEqual(["getCoverage", "updateStep", "updateStep", "getCoverage"]);
      expect(byId(`${USE}-dialog`)).not.toBeNull();
      await openSteps();
      expect((byId("coverage-step-row-s1-title") as HTMLInputElement).value).toBe("Sort the mail");
    });
  });
});

// --- who is offered what -----------------------------------------------------------

describe("the rights on the process page", () => {
  const present = (ids: string[]) => ids.filter((id) => byId(id) !== null);
  /** What only an editor is offered on the page and in the panel of step 3. */
  const EDITS = [
    "coverage-btn-weights",
    "coverage-to-finish-create-all",
    "coverage-accountable-s3-confirm",
    "coverage-btn-assign-accountable-s3",
    "coverage-btn-step-hours-s3",
    "coverage-btn-change-pack-s3",
    "coverage-btn-change-mode-s3",
  ];
  /** What needs `manage` on the section: the bot registry and the run key. */
  const MANAGES = ["coverage-btn-use-agent-s3", "coverage-guide-group-extraction-use-agent"];

  async function openAs(access: WorkContainer["my_access"]) {
    api.getContainer.mockResolvedValue({ ...CONTAINER, my_access: access });
    await open();
    await click("coverage-match-row-s3");
  }
  const skill = (id: string) => byId(id) as HTMLButtonElement;

  it("gives a reader nothing to press, and says who creates an instruction", async () => {
    await openAs("read");

    expect(present([...EDITS, ...MANAGES])).toEqual([]);
    // The suggestion is shown, the instruction buttons are off with the reason.
    expect(byId("coverage-accountable-s3-suggested")).not.toBeNull();
    for (const id of ["coverage-btn-get-skill-s3", "coverage-guide-skill-s3"]) {
      expect(skill(id).disabled, id).toBe(true);
      expect(skill(id).title, id).toBe(enMessages.coverage.instructionReadOnlyHint);
    }
    // A card is a plain button, not one to drag.
    expect(byId("coverage-match-row-s3")!.hasAttribute("aria-roledescription")).toBe(false);
    await click("coverage-match-row-s4");
    expect(present(["coverage-btn-assign-executor-s4", "coverage-btn-hire-s4"])).toEqual([]);
    await click("coverage-match-row-s1");
    expect(byId("coverage-btn-runs-connect-s1")).toBeNull();
  });

  it("lets an editor of the process change its steps, but not name bots or open a hire need", async () => {
    await openAs("edit");

    expect(present(EDITS)).toEqual(EDITS);
    expect(present(MANAGES)).toEqual([]);
    for (const id of ["coverage-btn-get-skill-s3", "coverage-guide-skill-s3"]) {
      expect(skill(id).disabled, id).toBe(false);
      expect(skill(id).title, id).toBe("");
    }
    expect(byId("coverage-match-row-s3")!.getAttribute("aria-roledescription")).toBe("draggable step");
    await click("coverage-match-row-s4");
    expect(present(["coverage-btn-assign-executor-s4", "coverage-btn-hire-s4"])).toEqual([
      "coverage-btn-assign-executor-s4",
    ]);
    await click("coverage-match-row-s1");
    expect(byId("coverage-btn-runs-connect-s1")).toBeNull();
  });

  it.each([
    [true, ["coverage-btn-assign-executor-s4", "coverage-btn-hire-s4"]],
    [false, ["coverage-btn-assign-executor-s4"]],
  ])("lets who manages the section name bots; a hire need takes Recruitment too (%s)", async (recruitment, onGap) => {
    managesRecruitment = recruitment;
    await openAs("manage");

    expect(present([...EDITS, ...MANAGES])).toEqual([...EDITS, ...MANAGES]);
    await click("coverage-match-row-s4");
    expect(present(["coverage-btn-assign-executor-s4", "coverage-btn-hire-s4"])).toEqual(onGap);
    await click("coverage-match-row-s1");
    expect(byId("coverage-btn-runs-connect-s1")).not.toBeNull();
  });

  it("asks a demo visitor for no bots: not in To finish, not on the map, not in the table's next action", async () => {
    const todo = () => byId("coverage-match-row-s3")!.dataset.todo;
    await open();
    expect(byId("coverage-to-finish-bots")).not.toBeNull();
    expect(todo()).toBe("checkers bots instructions");

    act(() => root.unmount());
    root = createRoot(container);
    demo = true;
    // What is open on a step is the backend's word: a demo's coverage asks
    // for a bot on none - the answer is put in here, so the card's
    // `data-todo` below only repeats it. What this test holds of the page's
    // own wiring is the To finish list: no bots item on a demo.
    const demoSteps = STEPS.map((s) => (s.step_id === "s3" ? { ...s, open_items: ["checkers", "instructions"] } : s));
    api.getCoverage.mockImplementation(async () => structuredClone({ ...COVERAGE, steps: demoSteps }));
    await open();
    expect(byId("coverage-to-finish-bots")).toBeNull();
    expect(todo()).toBe("checkers instructions");
    await click("coverage-match-row-s3");
    expect(byId("coverage-step-panel")).not.toBeNull();
    await click("coverage-tab-table");
    expect(byId("coverage-match-row-s3")!.dataset.todo).toBe("checkers instructions");
  });
});

// --- the breakdown run -----------------------------------------------------------------

describe("the breakdown run on the process page", () => {
  const applied = () => {
    api.applyDecomposition.mockResolvedValue({});
    // What the page reads once the draft is applied.
    api.getContainer.mockResolvedValue(CONTAINER);
    api.listSteps.mockResolvedValueOnce([]).mockResolvedValue(WORK_STEPS);
    api.latestDecomposition.mockResolvedValueOnce(session("ready", ["A", "B"])).mockResolvedValue(null);
  };

  it("applies the first breakdown by itself, once, and reads the process again", async () => {
    applied();
    await open();

    expect(api.applyDecomposition).toHaveBeenCalledTimes(1);
    expect(api.applyDecomposition.mock.calls[0][0]).toBe("sess-1");
    expect(api.applyDecomposition.mock.calls[0][2]).toBe(false);
    expect(since()).toEqual(["applyDecomposition", "getContainer", "listSteps", "latestDecomposition", "getCoverage"]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("4 steps added");
    expect(byId("coverage-banner-generating")).toBeNull();
  });

  it("does not apply a breakdown for a reader", async () => {
    applied();
    api.getContainer.mockResolvedValue({ ...CONTAINER, my_access: "read" });
    await open();

    expect(api.applyDecomposition).not.toHaveBeenCalled();
    expect(byId("coverage-banner-generating")!.dataset.status).toBe("ready");
    expect(byId("coverage-btn-apply-generation")).toBeNull();
  });

  it("waits for Apply where steps would be replaced, and sends a retry under the same key", async () => {
    api.latestDecomposition.mockResolvedValueOnce(session("ready", ["A"])).mockResolvedValue(null);
    api.applyDecomposition.mockRejectedValueOnce(new Error("Network error")).mockResolvedValue({});
    await open();
    expect(api.applyDecomposition).not.toHaveBeenCalled();

    await click("coverage-btn-apply-generation");
    expect(toastError).toHaveBeenCalledExactlyOnceWith("Network error");
    expect(since()).toEqual(["applyDecomposition"]);

    await click("coverage-btn-apply-generation");
    const [first, second] = api.applyDecomposition.mock.calls;
    expect(second).toEqual(["sess-1", first[1], false]);
    expect(since()).toEqual([
      "applyDecomposition",
      "applyDecomposition",
      "getContainer",
      "listSteps",
      "latestDecomposition",
      "getCoverage",
    ]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("4 steps added");
  });

  it("asks before a draft replaces the company's work, and applies it by force under the same key", async () => {
    api.latestDecomposition.mockResolvedValueOnce(session("ready", ["A"])).mockResolvedValue(null);
    api.applyDecomposition
      .mockRejectedValueOnce(
        new ApiError(
          409,
          "Applying this draft would discard generated skills or edited steps",
          { code: "work_apply_would_discard", work: true, run_steps: 0 },
          "work_apply_would_discard",
        ),
      )
      .mockResolvedValue({});
    await open();

    await click("coverage-btn-apply-generation");
    // A question, not an error: nothing is reported and nothing read again.
    expect(byId("coverage-apply-force-confirm")).not.toBeNull();
    expect(toastError).not.toHaveBeenCalled();
    expect(since()).toEqual(["applyDecomposition"]);

    await click("coverage-apply-force-confirm");
    const [asked, forced] = api.applyDecomposition.mock.calls;
    expect(asked[1]).toBeTruthy();
    expect(asked).toEqual(["sess-1", asked[1], false]);
    // The same key: the draft is applied once, however many times it is sent.
    expect(forced).toEqual(["sess-1", asked[1], true]);
    expect(since()).toEqual([
      "applyDecomposition",
      "applyDecomposition",
      "getContainer",
      "listSteps",
      "latestDecomposition",
      "getCoverage",
    ]);
    expect(toastSuccess).toHaveBeenCalledExactlyOnceWith("4 steps added");
    expect(byId("coverage-banner-generating")).toBeNull();
    // Answered: the question is gone with the draft.
    expect(byId("coverage-apply-force-confirm")).toBeNull();
  });

  it("starts a first breakdown at once where nothing is replaced and nothing is charged", async () => {
    api.listSteps.mockResolvedValue([]);
    api.getCoverage.mockResolvedValue({ ...COVERAGE, steps: [] });
    api.startDecomposition.mockResolvedValue(session("running"));
    await open();

    await click("coverage-btn-generate");

    expect(byId("confirm-dialog")).toBeNull();
    expect(api.startDecomposition).toHaveBeenCalledExactlyOnceWith("c-1");
    expect(since()).toEqual(["startDecomposition"]);
    expect(byId("coverage-banner-generating")!.dataset.status).toBe("running");
    expect(byId("coverage-btn-generate")).toBeNull();
  });

  it("follows a running breakdown every five seconds and reads the whole page when it ended elsewhere", async () => {
    vi.useFakeTimers();
    api.listSteps.mockResolvedValue([]);
    api.getCoverage.mockResolvedValue({ ...COVERAGE, steps: [] });
    api.latestDecomposition
      .mockResolvedValueOnce(session("running"))
      .mockResolvedValueOnce(session("running"))
      .mockResolvedValue({ ...session("applied"), finished_at: "2026-01-01T00:01:00Z" });
    await open();
    expect(byId("coverage-banner-generating")!.dataset.status).toBe("running");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    // Still running: only the run is asked about.
    expect(since()).toEqual(["latestDecomposition"]);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    // Applied by someone else: the page reads itself again, the banner goes.
    expect(since()).toEqual([
      "latestDecomposition",
      "latestDecomposition",
      "getContainer",
      "listSteps",
      "listPrimitives",
      "latestDecomposition",
    ]);
    expect(byId("coverage-banner-generating")).toBeNull();

    // Nothing runs any more: the poll stopped.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(since()).toHaveLength(6);
  });

  it("discards a running breakdown", async () => {
    api.listSteps.mockResolvedValue([]);
    api.getCoverage.mockResolvedValue({ ...COVERAGE, steps: [] });
    api.latestDecomposition.mockResolvedValue(session("running"));
    api.cancelDecomposition.mockResolvedValue(session("cancelled"));
    await open();

    await click("coverage-btn-discard-generation");

    expect(api.cancelDecomposition).toHaveBeenCalledExactlyOnceWith("sess-1");
    expect(since()).toEqual(["cancelDecomposition"]);
    expect(byId("coverage-banner-generating")).toBeNull();
    expect(byId("coverage-btn-generate")).not.toBeNull();
  });
});

// --- a part without the page ---------------------------------------------------------

describe("a part of the process page outside it", () => {
  it("fails naming the process it is missing, not drawn as a reader's with nothing to press", async () => {
    const logged = vi.spyOn(console, "error").mockImplementation(() => {});
    await expect(
      act(async () => {
        root.render(
          <NextIntlClientProvider locale="en" messages={enMessages}>
            <ToFinish items={[]} focus={null} onFocus={() => {}} readyInstructions={0} />
          </NextIntlClientProvider>,
        );
      }),
    ).rejects.toThrow("useProcess: no process context");
    logged.mockRestore();
  });
});
