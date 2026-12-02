// @vitest-environment jsdom
//
// HRP-1192 / HRP-1202: a bot instruction being written is followed by one
// poll on the process page, not by the dialog that started it - closing the
// dialog used to stop the watch and leave the step on "Generating" until F5.
// HRP-1280: the page loads the coverage once (`useCoverage`) and hands the
// watch to it; the map, the table, the panel and the AI roles all read that
// one copy, so a reload of it is what every one of them shows.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Coverage, CoverageStep, StepSkill } from "@/lib/api/work";

const getCoverage = vi.fn();
const getSkill = vi.fn();
const toastSuccess = vi.fn();
const toastError = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { getCoverage, getSkill },
}));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError } }));

const { useCoverage } = await import("@/components/coverage/coverage-tab");
const { useSkillWatch } = await import("@/components/coverage/use-skill-watch");

const SKILL: StepSkill = {
  id: "sk-1",
  step_id: "s-1",
  pack_id: null,
  status: "ready",
  skill_name: "check-invoice",
  content: "# Check",
  error_code: null,
  error_message: null,
  generated_at: "2026-11-17T00:00:00Z",
};

const STEP: CoverageStep = {
  step_id: "s-1",
  position: 1,
  title: "Check the invoice",
  state: "accepted",
  codes: ["P1"],
  required_codes: ["P1"],
  in_scope: true,
  mode: "automatable",
  quality: "strong",
  verdict: "agent",
  agent: { pack_id: "p-1", pack_code: "extraction", agent_id: null, agent_name: null },
  human: null,
  human_backup: false,
  executors: [],
  accountable: null,
  needs_accountable: false,
  gap_label: null,
  hours_per_year: null,
  hire_need: null,
  skill_status: "generating",
  tentative: false,
  review_human_share: null,
};

const COVERAGE: Coverage = {
  container_id: "c-1",
  status: "active",
  mapping_pending: false,
  candidate_step_ids: ["s-1"],
  shares: null,
  hours: {
    total: 0,
    moves: 0,
    to_review: 0,
    stays: 0,
    unestimated: 0,
    to_review_after: 0,
    freed: 0,
    automated: 0,
  },
  quality: { no: 0, draft: 0, strong: 1, better_than_human: 0 },
  hourly_rate: null,
  hourly_rate_currency: null,
  money: null,
  review_human_share_default: 50,
  steps: [STEP],
};

const withStatus = (...statuses: StepSkill["status"][]): Coverage => ({
  ...COVERAGE,
  steps: statuses.map((skill_status, i) => ({
    ...STEP,
    step_id: `s-${i + 1}`,
    position: i + 1,
    skill_status,
  })),
});

/** The process page's side: one watch, handed to the coverage it loads.
 * The rows stand for every place that shows a step's instruction status. */
function Page() {
  const skillWatch = useSkillWatch();
  const { coverage, load } = useCoverage("c-1", skillWatch);
  return (
    <>
      <button type="button" data-testid="reload" onClick={() => void load()} />
      {coverage?.steps.map((s) => (
        <span key={s.step_id} data-testid={`status-${s.step_id}`} data-status={s.skill_status} />
      ))}
    </>
  );
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  for (const fn of [getCoverage, getSkill, toastSuccess, toastError]) fn.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
});

async function render() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <Page />
      </NextIntlClientProvider>,
    );
  });
}

const statusOf = (id: string) =>
  document.querySelector<HTMLElement>(`[data-testid="status-${id}"]`)?.dataset.status;

async function reload() {
  await act(async () => {
    document.querySelector<HTMLElement>('[data-testid="reload"]')!.click();
  });
}

async function tick(ms = 3_000) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

it("follows every step being written with one poll, reloads once, and stops", async () => {
  getCoverage
    .mockResolvedValueOnce(withStatus("generating", "generating"))
    .mockResolvedValue(withStatus("ready", "ready"));
  getSkill.mockResolvedValue(SKILL);

  await render();
  expect(statusOf("s-1")).toBe("generating");
  expect(getSkill).not.toHaveBeenCalled();

  await tick();

  expect(getSkill.mock.calls.map((c) => c[0]).sort()).toEqual(["s-1", "s-2"]);
  expect(getCoverage).toHaveBeenCalledTimes(2);
  expect(statusOf("s-1")).toBe("ready");
  expect(statusOf("s-2")).toBe("ready");
  const said = toastSuccess.mock.calls.map((c) => c[0]);
  expect(said).toContain("The instruction for step 1 is ready");
  expect(said).toContain("The instruction for step 2 is ready");

  // Nothing is generating any more: the poll stops.
  await tick(30_000);
  expect(getSkill).toHaveBeenCalledTimes(2);
  expect(getCoverage).toHaveBeenCalledTimes(2);
});

it("reloads the coverage only once the instruction is written", async () => {
  getCoverage
    .mockResolvedValueOnce(COVERAGE)
    .mockResolvedValue({ ...COVERAGE, steps: [{ ...STEP, skill_status: "ready" }] });
  getSkill.mockResolvedValueOnce({ ...SKILL, status: "generating" }).mockResolvedValue(SKILL);

  await render();
  expect(statusOf("s-1")).toBe("generating");

  await tick();
  // Still writing: nothing reloads.
  expect(getCoverage).toHaveBeenCalledTimes(1);

  await tick();
  expect(getCoverage).toHaveBeenCalledTimes(2);
  expect(statusOf("s-1")).toBe("ready");
});

it("brings a failed generation to the screen in the reader's words", async () => {
  getCoverage
    .mockResolvedValueOnce(COVERAGE)
    .mockResolvedValue({ ...COVERAGE, steps: [{ ...STEP, skill_status: "failed" }] });
  getSkill.mockResolvedValue({
    ...SKILL,
    status: "failed",
    content: null,
    error_code: "overload",
    error_message: "upstream overloaded",
  });

  await render();
  await tick();

  expect(toastError).toHaveBeenCalledWith(`Step 1: ${enMessages.coverage.genErrorOverload}`);
  expect(statusOf("s-1")).toBe("failed");
});

/** A server that answers both the coverage and the skill row from one
 * status, as the real one does. */
function serveSkill(initial: StepSkill["status"]) {
  const server = { status: initial };
  getSkill.mockImplementation(async () => ({
    ...SKILL,
    status: server.status,
    content: server.status === "ready" ? "# Check" : null,
  }));
  getCoverage.mockImplementation(async () => ({
    ...COVERAGE,
    steps: [{ ...STEP, skill_status: server.status }],
  }));
  return server;
}

it("follows a long generation to its late file, with no failure on the way", async () => {
  // Review: the old 4-minute bound reported a five-minute run as failed and
  // left the step on "Generating" when the file came - the server keeps a
  // run alive for 15 minutes.
  const server = serveSkill("generating");

  await render();
  await tick(5 * 60_000);
  expect(toastError).not.toHaveBeenCalled();
  expect(statusOf("s-1")).toBe("generating");

  server.status = "ready";
  await tick();

  expect(toastError).not.toHaveBeenCalled();
  expect(toastSuccess).toHaveBeenCalledWith("The instruction for step 1 is ready");
  expect(statusOf("s-1")).toBe("ready");
});

it("stops silently past the server's cutoff, and follows the next run again", async () => {
  // No answer but "generating" for longer than the server ever keeps a run:
  // the watch stops without claiming a failure it never saw.
  const server = serveSkill("generating");

  await render();
  await tick(17 * 60_000);
  expect(toastError).not.toHaveBeenCalled();
  const calls = getSkill.mock.calls.length;
  await reload();
  await tick(30_000);
  // Given up: the reload that still reads "generating" does not restart it.
  expect(getSkill).toHaveBeenCalledTimes(calls);

  // A later load reads the run failed; the company starts it again.
  server.status = "failed";
  await reload();
  expect(statusOf("s-1")).toBe("failed");
  server.status = "generating";
  await reload();
  expect(statusOf("s-1")).toBe("generating");

  // The new run is followed again and lands without a reload.
  server.status = "ready";
  await tick();
  expect(toastSuccess).toHaveBeenCalledWith("The instruction for step 1 is ready");
  expect(statusOf("s-1")).toBe("ready");
});
