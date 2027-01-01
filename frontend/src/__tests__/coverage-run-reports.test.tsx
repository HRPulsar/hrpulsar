// @vitest-environment jsdom
//
// HRP-1295: what the bots report of their runs - the step panel connects a
// bot and shows its runs against the plan, the card's second line carries
// the count or the silence, the hours card the last 30 days by fact. Every
// number is the backend's (`runs`, `hours.fact_30d`); these only lay it out.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeStep } from "./coverage-step-factory";
import type { Lane } from "@/components/coverage/process-lanes";
import type { Coverage, CoverageFact, CoverageRuns, CoverageStep } from "@/lib/api/work";

const issueRunKey = vi.fn();
const revokeRunKey = vi.fn();
const toastSuccess = vi.fn();
const toastError = vi.fn();

// A cold run on a loaded machine takes longer than the 5 s default.
vi.setConfig({ testTimeout: 15_000 });
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { issueRunKey, revokeRunKey },
}));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError } }));
vi.mock("@/hooks/use-permissions", () => ({ usePermissions: () => ({ canAdminister: false }) }));

const { useStepSecondLine } = await import("@/components/coverage/step-meta");
const { ProcessMap } = await import("@/components/coverage/process-map");
const { ProcessTable } = await import("@/components/coverage/process-table");
const { ProcessHours } = await import("@/components/coverage/process-hours");
const { hasUnsavedChanges } = await import("@/hooks/use-unsaved-changes-guard");
const { RunReports } = await import("@/components/coverage/run-reports");
const { InProcess } = await import("./coverage-process-harness");

const DAY = 86_400_000;
// Not secrets: what the backend would hand out once.
const FAKE_KEY = ["hrpr", "fake"].join("_");
const NEW_KEY = ["hrpr", "new"].join("_");
const ANNA = { employee_id: "e-anna", name: "Anna", position: null, status: "active" };

function runs(over: Partial<CoverageRuns> = {}): CoverageRuns {
  return {
    count_30d: 12,
    plan_30d: 30,
    by_status_30d: { done: 12, handed_over: 0, escalated: 0, failed: 0 },
    last_at: new Date(Date.now() - 2 * DAY - 60_000).toISOString(),
    reported_by: [],
    silent: false,
    ...over,
  };
}

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return makeStep({
    title: "Draft the reply",
    codes: ["P1", "P5"],
    required_codes: ["P1", "P5"],
    agent: makeAgent({ pack_id: "p-drafting", pack_code: "drafting", agent_id: "a-claude", agent_name: "Claude", reporting: true }),
    accountable: ANNA,
    hours_per_year: 365,
    skill_status: "ready",
    review_human_share: 50,
    runs: runs(),
  }, over);
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  for (const fn of [issueRunKey, revokeRunKey, toastSuccess, toastError]) fn.mockReset();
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

/** The texts of the second line's parts. */
async function secondLine(row: CoverageStep, lane: Lane): Promise<string[]> {
  function Probe() {
    return <output>{JSON.stringify(useStepSecondLine()(row, lane).map((part) => part.text))}</output>;
  }
  await render(<Probe />);
  return JSON.parse(container.querySelector("output")!.textContent!);
}

describe("the card's second line", () => {
  it("adds the runs of 30 days after who checks", async () => {
    expect(await secondLine(step(), "review")).toEqual(["Checks: Anna", "12 runs in 30 days"]);
    expect(await secondLine(step({ runs: runs({ count_30d: 1 }) }), "review")).toEqual(["Checks: Anna", "1 run in 30 days"]);
  });

  it("says nothing new without runs in 30 days, or on a step people do", async () => {
    expect(await secondLine(step({ runs: null }), "review")).toEqual(["Checks: Anna"]);
    expect(await secondLine(step({ runs: runs({ count_30d: 0 }) }), "review")).toEqual(["Checks: Anna"]);
    // A step people do is not its bot's to run: who answers, no runs.
    expect(await secondLine(step({ mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false }), "people")).toEqual([
      "Answers: Anna",
    ]);
  });

  it("says the bot went silent instead of its count", async () => {
    expect(await secondLine(step({ runs: runs({ silent: true }) }), "review")).toEqual([
      "Checks: Anna",
      "No reports for 7 days",
    ]);
  });

  const COVERAGE: Coverage = {
    container_id: "c-1",
    status: "active",
    mapping_pending: false,
    candidate_step_ids: [],
    shares: null,
    hours: { total: 0, moves: 0, to_review: 0, stays: 0, unestimated: 0, to_review_after: 0, freed: 0, automated: 0, fact_30d: null },
    quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
    hourly_rate: null,
    hourly_rate_currency: null,
    money: null,
    review_human_share_default: 50,
    bots: [],
    steps: [step(), step({ step_id: "s2", position: 2, runs: runs({ silent: true }) })],
  };
  const second = (id: string) => byId(`coverage-step-second-${id}`)!;

  it("marks a silent bot on the map's card with an orange dot", async () => {
    await render(
      <InProcess>
        <ProcessMap coverage={COVERAGE} focus={null} selected={null} onSelect={() => {}} />
      </InProcess>,
    );

    expect(second("s1").textContent).toBe("Checks: Anna · 12 runs in 30 days");
    expect(second("s1").dataset.silent).toBeUndefined();
    expect(second("s2").textContent).toBe("Checks: Anna · No reports for 7 days");
    expect(second("s2").title).toBe("Checks: Anna · No reports for 7 days");
    expect(second("s2").dataset.silent).toBe("");
    expect(second("s2").querySelector("[aria-hidden]")).not.toBeNull();
  });

  it("shows the runs in the table's row, which leaves the checker to its column", async () => {
    await render(
      <InProcess>
        <ProcessTable coverage={COVERAGE} focus={null} selected={null} openItems={0} onSelect={() => {}} />
      </InProcess>,
    );

    expect(second("s1").textContent).toBe("12 runs in 30 days");
    expect(second("s2").textContent).toBe("No reports for 7 days");
  });
});

describe("the hours card", () => {
  const FACT: CoverageFact = { freed: 41.6, plan_freed: 60.2, steps_reporting: 2, ai_steps: 3 };
  const coverage = (fact: CoverageFact | null): Coverage => ({
    container_id: "c-1",
    status: "active",
    mapping_pending: false,
    candidate_step_ids: [],
    shares: null,
    hours: {
      total: 1000,
      moves: 400,
      to_review: 200,
      stays: 400,
      unestimated: 0,
      to_review_after: 100,
      freed: 500,
      automated: 0,
      fact_30d: fact,
    },
    quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
    hourly_rate: 50,
    hourly_rate_currency: null,
    money: null,
    review_human_share_default: 50,
    bots: [],
    steps: [],
  });

  it("says the last 30 days by fact against the plan", async () => {
    await render(<ProcessHours coverage={coverage(FACT)} />);
    expect(byId("coverage-hours-fact")!.textContent).toBe(
      "Last 30 days: 42 h freed · plan 60 h · 2 of 3 steps reporting",
    );
  });

  it("keeps a first small fact in sight: a tenth of an hour below 10 h", async () => {
    const line = async (fact: CoverageFact) => {
      await render(<ProcessHours coverage={coverage(fact)} />);
      return byId("coverage-hours-fact")!.textContent;
    };
    // Three runs of a 5-minute step: 0.12 h freed, not "0 h".
    expect(await line({ ...FACT, freed: 0.12, plan_freed: 28.4 })).toBe(
      "Last 30 days: 0.1 h freed · plan 28 h · 2 of 3 steps reporting",
    );
    expect(await line({ ...FACT, freed: 0.04, plan_freed: 9.94 })).toBe(
      "Last 30 days: < 0.1 h freed · plan 9.9 h · 2 of 3 steps reporting",
    );
    expect(await line({ ...FACT, freed: 0, plan_freed: 0.5 })).toBe(
      "Last 30 days: 0 h freed · plan 0.5 h · 2 of 3 steps reporting",
    );
  });

  it("has no fact line while no AI step reported", async () => {
    await render(<ProcessHours coverage={coverage(null)} />);
    expect(byId("coverage-hours-fact")).toBeNull();
  });
});

describe("run reports in the step panel", () => {
  const onChanged = vi.fn();
  beforeEach(() => onChanged.mockReset());

  const renderReports = (row: CoverageStep, canRegisterAgent = true, canEdit = canRegisterAgent) =>
    render(
      <InProcess canEdit={canEdit} reload={onChanged}>
        <RunReports row={row} lane="review" canRegisterAgent={canRegisterAgent} />
      </InProcess>,
    );
  const status = () => byId("coverage-runs-status-s1")!.textContent;
  const notConnected = step({ runs: null, agent: { ...step().agent!, reporting: false } });

  it("offers Connect to who manages the bots; others read the state", async () => {
    await renderReports(notConnected);
    expect(status()).toBe(enMessages.coverage.runsNotConnected);
    expect(byId("coverage-btn-runs-connect-s1")).not.toBeNull();
    expect(byId("coverage-btn-runs-rotate-s1")).toBeNull();

    await renderReports(notConnected, false);
    expect(status()).toBe(enMessages.coverage.runsNotConnected);
    expect(byId("coverage-runs-s1")!.querySelectorAll("button")).toHaveLength(0);
  });

  it("shows the key once, with the request to send, and never again after the window", async () => {
    issueRunKey.mockResolvedValue({ key: FAKE_KEY, prefix: "hrpr_fake", created_at: "2027-01-10T09:30:00Z" });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await renderReports(notConnected);

    await click(byId("coverage-btn-runs-connect-s1"));
    expect(issueRunKey).toHaveBeenCalledWith("a-claude");
    // The page reloads once the window closes: a reload that fails must not
    // take the panel, and the key in it, away first.
    expect(onChanged).not.toHaveBeenCalled();
    const dialog = byId("coverage-runs-key-dialog")!;
    expect(document.getElementById(dialog.getAttribute("aria-describedby")!)!.textContent).toBe(
      enMessages.coverage.runsKeyOnce,
    );
    expect(byId("coverage-runs-key")!.textContent).toBe(FAKE_KEY);
    // The browser asks before a reload takes the key.
    expect(hasUnsavedChanges()).toBe(true);
    expect(dialog.textContent).toContain(enMessages.coverage.runsKeyOnce);
    expect(dialog.textContent).toContain("HRPULSAR_RUN_KEY");
    // Long lines wrap: the step's id is read without scrolling sideways.
    expect(byId("coverage-runs-key-example")!.className).toContain("whitespace-pre-wrap");
    const example = byId("coverage-runs-key-example")!.textContent!;
    expect(example).toContain(`${window.location.origin}/api/v1/runs`);
    expect(example).toContain('X-API-Key: $HRPULSAR_RUN_KEY');
    expect(example).toContain('"step_id":"s1"');
    // A draft goes to its checker: a review step reports it handed over.
    expect(example).toContain('"status":"handed_over"');
    expect(example).not.toContain(FAKE_KEY);

    await click(byId("coverage-runs-key-copy"));
    expect(writeText).toHaveBeenCalledWith(FAKE_KEY);
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.runsKeyCopied);

    // A click outside does not lose the key: only Done, × or Esc close it.
    await act(async () => {
      document.body.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
      document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      document.body.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
      document.body.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(byId("coverage-runs-key-dialog")).not.toBeNull();

    await click(byId("coverage-runs-key-done"));
    expect(byId("coverage-runs-key-dialog")).toBeNull();
    expect(hasUnsavedChanges()).toBe(false);
    expect(document.body.textContent).not.toContain(FAKE_KEY);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("copies the selected key the old way where there is no Clipboard API (plain http)", async () => {
    issueRunKey.mockResolvedValue({ key: FAKE_KEY, prefix: "hrpr_fake", created_at: "2027-01-10T09:30:00Z" });
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    // What it copies is the selection: read it at the moment of the copy.
    let copied = "";
    const execCommand = vi.fn((command: string) => {
      copied = command === "copy" ? window.getSelection()!.toString() : "";
      return true;
    });
    Object.defineProperty(document, "execCommand", { value: execCommand, configurable: true });
    await renderReports(notConnected);
    await click(byId("coverage-btn-runs-connect-s1"));

    await click(byId("coverage-runs-key-copy"));
    expect(execCommand).toHaveBeenCalledWith("copy");
    expect(copied).toBe(FAKE_KEY);
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.runsKeyCopied);
    expect(toastError).not.toHaveBeenCalled();

    // The browser refuses that too: the key stays selected for a copy by hand.
    execCommand.mockReturnValue(false);
    toastSuccess.mockReset();
    await click(byId("coverage-runs-key-copy"));
    expect(toastError).toHaveBeenCalledWith(enMessages.coverage.runsKeyCopyFailed);
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(window.getSelection()!.toString()).toBe(FAKE_KEY);

    // A browser that throws instead of returning false: the same hand copy.
    execCommand.mockImplementation(() => {
      throw new Error("not allowed");
    });
    toastError.mockReset();
    await click(byId("coverage-runs-key-copy"));
    expect(toastError).toHaveBeenCalledWith(enMessages.coverage.runsKeyCopyFailed);
  });

  it("falls back the same way when the clipboard refuses the key", async () => {
    issueRunKey.mockResolvedValue({ key: FAKE_KEY, prefix: "hrpr_fake", created_at: "2027-01-10T09:30:00Z" });
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const execCommand = vi.fn(() => true);
    Object.defineProperty(document, "execCommand", { value: execCommand, configurable: true });
    await renderReports(notConnected);
    await click(byId("coverage-btn-runs-connect-s1"));

    await click(byId("coverage-runs-key-copy"));
    expect(writeText).toHaveBeenCalledWith(FAKE_KEY);
    expect(execCommand).toHaveBeenCalledWith("copy");
    expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.runsKeyCopied);
  });

  it("says why when no key could be issued, and opens no window", async () => {
    issueRunKey.mockRejectedValue(new Error("Forbidden"));
    await renderReports(notConnected);
    await click(byId("coverage-btn-runs-connect-s1"));

    expect(toastError).toHaveBeenCalledWith("Forbidden");
    expect(byId("coverage-runs-key-dialog")).toBeNull();
    expect(onChanged).not.toHaveBeenCalled();
    expect(status()).toBe(enMessages.coverage.runsNotConnected);
  });

  it("waits for the first report and tells an editor to download a ready instruction again", async () => {
    await renderReports(step({ runs: null }));
    expect(status()).toBe(enMessages.coverage.runsWaiting);
    expect(byId("coverage-runs-s1")!.textContent).toContain(enMessages.coverage.runsDownloadAgain);
    expect(byId("coverage-btn-runs-rotate-s1")).not.toBeNull();
    expect(byId("coverage-btn-runs-revoke-s1")).not.toBeNull();
    expect(byId("coverage-btn-runs-connect-s1")).toBeNull();

    // No instruction yet: nothing to download again.
    await renderReports(step({ runs: null, skill_status: "none" }));
    expect(byId("coverage-runs-s1")!.textContent).not.toContain(enMessages.coverage.runsDownloadAgain);
    // A reader downloads nothing into the bot's runner.
    await renderReports(step({ runs: null }), false, false);
    expect(status()).toBe(enMessages.coverage.runsWaiting);
    expect(byId("coverage-runs-s1")!.textContent).not.toContain(enMessages.coverage.runsDownloadAgain);
  });

  it("names the download again in the key's window only where the instruction is ready", async () => {
    issueRunKey.mockResolvedValue({ key: FAKE_KEY, prefix: "hrpr_fake", created_at: "2027-01-10T09:30:00Z" });
    await renderReports({ ...notConnected, skill_status: "ready" });
    await click(byId("coverage-btn-runs-connect-s1"));
    expect(byId("coverage-runs-key-dialog")!.textContent).toContain(enMessages.coverage.runsDownloadAgain);
    await click(byId("coverage-runs-key-done"));

    await renderReports({ ...notConnected, skill_status: "none" });
    await click(byId("coverage-btn-runs-connect-s1"));
    expect(byId("coverage-runs-key-dialog")!.textContent).not.toContain(enMessages.coverage.runsDownloadAgain);
  });

  it("says a bot with runs no longer reports once its key is gone", async () => {
    await renderReports(step({ agent: { ...step().agent!, reporting: false } }), false);
    expect(status()).toBe("12 runs in 30 days · plan ≈ 30 · last 2d ago");
    expect(byId("coverage-runs-s1")!.textContent).toContain(enMessages.coverage.runsNotConnected);

    await renderReports(step());
    expect(byId("coverage-runs-s1")!.textContent).not.toContain(enMessages.coverage.runsNotConnected);
  });

  it("counts the runs against the plan, with the statuses when some did not go well", async () => {
    await renderReports(step());
    expect(status()).toBe("12 runs in 30 days · plan ≈ 30 · last 2d ago");
    expect(byId("coverage-runs-by-status-s1")).toBeNull();

    await renderReports(
      step({ runs: runs({ count_30d: 12, plan_30d: null, by_status_30d: { done: 9, handed_over: 0, escalated: 2, failed: 1 } }) }),
    );
    expect(status()).toBe("12 runs in 30 days · last 2d ago");
    expect(byId("coverage-runs-by-status-s1")!.textContent).toBe("Done: 9 · Escalated: 2 · Failed: 1");
  });

  it("says when the bot went silent, and who else reported", async () => {
    await renderReports(step({ runs: runs({ silent: true, reported_by: ["Old bot"] }) }));
    const silent = byId("coverage-runs-silent-s1")!;
    expect(silent.textContent).toBe(enMessages.coverage.runsSilent);
    expect(silent.className).toContain("text-orange");
    expect(byId("coverage-runs-s1")!.textContent).toContain("Reported by: Old bot");
  });

  it("revokes the key after a confirmation", async () => {
    revokeRunKey.mockResolvedValue(undefined);
    await renderReports(step());
    await click(byId("coverage-btn-runs-revoke-s1"));
    expect(revokeRunKey).not.toHaveBeenCalled();
    await click(byId("coverage-runs-revoke-confirm"));
    expect(revokeRunKey).toHaveBeenCalledWith("a-claude");
    expect(onChanged).toHaveBeenCalled();
  });

  it("rotates the key after a confirmation and shows the new one", async () => {
    issueRunKey.mockResolvedValue({ key: NEW_KEY, prefix: "hrpr_new", created_at: "2027-01-10T09:30:00Z" });
    await renderReports(step());
    await click(byId("coverage-btn-runs-rotate-s1"));
    expect(issueRunKey).not.toHaveBeenCalled();
    await click(byId("coverage-runs-rotate-confirm"));
    expect(issueRunKey).toHaveBeenCalledWith("a-claude");
    expect(byId("coverage-runs-key")!.textContent).toBe(NEW_KEY);
    expect(onChanged).not.toHaveBeenCalled();
    await click(byId("coverage-runs-key-done"));
    expect(onChanged).toHaveBeenCalledTimes(1);
  });
});
