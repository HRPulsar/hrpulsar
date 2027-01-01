// @vitest-environment jsdom
//
// HRP-1293: the card's second line - who checks a step AI drafts, who
// answers for a step AI or people do, or that nobody does yet - under a first
// line that always says who drafts or does the step (QA 14.12, tasks 1 and
// 2). The map draws both; the table leaves the checker to its column.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import enMessages from "../../messages/en.json";
// The factory's default step is this suite's: one AI drafts for a role.
import { InProcess } from "./coverage-process-harness";
import { makeAgent, makeHuman, makeStep as step } from "./coverage-step-factory";
import type { Lane } from "@/components/coverage/process-lanes";
import { ProcessMap } from "@/components/coverage/process-map";
import { ProcessTable } from "@/components/coverage/process-table";
import { type SecondPart, useStepSecondLine } from "@/components/coverage/step-meta";
import type { Coverage, CoverageStep } from "@/lib/api/work";

const ANNA = { employee_id: "e-anna", name: "Anna", position: null, status: "active" };

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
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

async function secondLine(row: CoverageStep, lane: Lane): Promise<SecondPart[]> {
  function Probe() {
    return <output>{JSON.stringify(useStepSecondLine()(row, lane))}</output>;
  }
  await render(<Probe />);
  return JSON.parse(container.querySelector("output")!.textContent!);
}

describe("useStepSecondLine", () => {
  it("names who checks a step AI drafts", async () => {
    expect(await secondLine(step({ accountable: ANNA }), "review")).toEqual([{ text: "Checks: Anna" }]);
  });

  it("names who answers for a step AI does", async () => {
    expect(await secondLine(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, accountable: ANNA }), "ai")).toEqual([
      { text: "Answers: Anna" },
    ]);
  });

  it("names who answers for a step people do (QA task 1)", async () => {
    expect(await secondLine(step({ mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false, accountable: ANNA }), "people")).toEqual([
      { text: "Answers: Anna" },
    ]);
  });

  it("says nobody is named where the step asks for someone (QA task 2)", async () => {
    const missing = (text: string) => [{ text, tone: "missing" }];
    expect(await secondLine(step({ needs_accountable: true }), "review")).toEqual(missing("Checker not set"));
    expect(await secondLine(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, needs_accountable: true }), "ai")).toEqual(
      missing("Nobody answers for it yet"),
    );
    expect(await secondLine(step({ mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false, needs_accountable: true }), "people")).toEqual(
      missing("Nobody answers for it yet"),
    );
  });

  it("says nothing where nobody is named and the step asks for nobody", async () => {
    expect(await secondLine(step(), "review")).toEqual([]);
    expect(await secondLine(step({ mode: "blocked_judgment", lane: "people", hours_lane: "people", ai_step: false }), "people")).toEqual([]);
  });
});

describe("a step whose bot is code (HRP-1324)", () => {
  const bot = (category: "code" | "chat") => makeAgent({
    pack_id: "p1",
    pack_code: "drafting",
    agent_id: "a1",
    agent_name: "parser.py",
    agent_manual: true,
    agent_category: category,
  });
  const coverage = (category: "code" | "chat"): Coverage => ({
    ...COVERAGE,
    // `code_does` is the backend's word: a code bot on the step.
    steps: [
      step({
        step_id: "s1",
        mode: "automatable",
        lane: "ai",
        hours_lane: "ai",
        ai_step: true,
        agent: bot(category),
        code_does: category === "code",
      }),
      step({ step_id: "s2", position: 2, agent: bot(category), code_does: category === "code" }),
    ],
  });
  const row = (id: string) => document.querySelector<HTMLElement>(`[data-testid="coverage-match-row-${id}"]`)!;
  const map = (category: "code" | "chat") =>
    render(
      <InProcess>
        <ProcessMap coverage={coverage(category)} focus={null} selected={null} onSelect={() => {}} />
      </InProcess>,
    );
  const table = (category: "code" | "chat") =>
    render(
      <InProcess>
        <ProcessTable coverage={coverage(category)} focus={null} selected={null} openItems={0} onSelect={() => {}} />
      </InProcess>,
    );

  it("is Your code on the map's card, in the lane it shares with AI", async () => {
    await map("code");
    expect(row("s1").textContent).toContain("Your code: parser.py");
    expect(row("s2").textContent).toContain("Your code: parser.py");
    expect(row("s1").textContent).not.toContain("Your bot");
    // One lane, one header: the lane's name is not the step's to change.
    expect(document.querySelector('[data-testid="coverage-lane-ai"]')!.textContent).toContain(enMessages.coverage.laneAi);
  });

  it("stays Your bot for a model", async () => {
    await map("chat");
    expect(row("s1").textContent).toContain("Your bot: parser.py");
  });

  it("names the table row's lane icon by what does the step", async () => {
    const title = (id: string) => row(id).querySelector("[title]")!.getAttribute("title");
    await table("code");
    expect([title("s1"), title("s2")]).toEqual([enMessages.coverage.laneAiCode, enMessages.coverage.laneReviewCode]);
    expect(row("s1").textContent).toContain("Your code: parser.py");

    await table("chat");
    expect([title("s1"), title("s2")]).toEqual([enMessages.coverage.laneAi, enMessages.coverage.laneReview]);
  });

  it("counts the runs of a code step's bot on its card, as of any bot's", async () => {
    const runs = {
      count_30d: 3,
      plan_30d: null,
      by_status_30d: { done: 3, handed_over: 0, escalated: 0, failed: 0 },
      last_at: "2026-12-20T10:00:00Z",
      reported_by: [],
      silent: false,
    };
    const coded = step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, agent: bot("code"), code_does: true, runs });
    expect(await secondLine(coded, "ai")).toEqual([
      { text: "3 runs in 30 days" },
    ]);
  });

  it("names the code as the panel does - the name typed, else its code bot's, else the chip's words (QA 21.12)", async () => {
    const steps = [
      // A name typed outranks the code bot's.
      step({
        step_id: "s1",
        mode: "automatable",
        lane: "ai",
        hours_lane: "ai",
        ai_step: true,
        agent: bot("code"),
        code_name: "Python",
        code_does: true,
      }),
      // A code step whose bot left with its old role keeps the bot's name.
      step({
        step_id: "s2",
        position: 2,
        mode: "automatable",
        lane: "ai",
        hours_lane: "ai",
        ai_step: true,
        by_code: true,
        code_name: "sync.py",
        code_does: true,
      }),
      step({ step_id: "s3", position: 3, agent: bot("code"), code_does: true }),
      // Marked as code's with no name: the chip's words.
      step({ step_id: "s4", position: 4, mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, by_code: true, code_does: true }),
      step({ step_id: "s5", position: 5, by_code: true, code_does: true }),
    ];
    const lines = () => ["s1", "s2", "s3", "s4", "s5"].map((id) => row(id).textContent);
    await render(
      <InProcess>
        <ProcessMap coverage={{ ...COVERAGE, steps }} focus={null} selected={null} onSelect={() => {}} />
      </InProcess>,
    );
    const expected = [
      "Your code: Python",
      "Your code: sync.py",
      "Your code: parser.py",
      enMessages.coverage.laneAiCode,
      enMessages.coverage.laneReviewCode,
    ];
    lines().forEach((text, i) => expect(text).toContain(expected[i]));
    expect(lines().join(" ")).not.toContain("no bot yet");
    await render(
      <InProcess>
        <ProcessTable coverage={{ ...COVERAGE, steps }} focus={null} selected={null} openItems={0} onSelect={() => {}} />
      </InProcess>,
    );
    lines().forEach((text, i) => expect(text).toContain(expected[i]));
  });
});

const COVERAGE: Coverage = {
  container_id: "c-1",
  status: "active",
  mapping_pending: false,
  candidate_step_ids: [],
  shares: { moves: 0, to_review: 0, stays: 0 },
  hours: {
    total: 0,
    moves: 0,
    to_review: 0,
    stays: 0,
    unestimated: 0,
    to_review_after: 0,
    freed: 0,
    automated: 0,
    fact_30d: null,
  },
  quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
  hourly_rate: null,
  hourly_rate_currency: null,
  money: null,
  review_human_share_default: 50,
  bots: [],
  steps: [
    step({ step_id: "s1", accountable: { ...ANNA, name: "Anna Maria Petrova-Vodkina" }, open_items: ["bots"] }),
    step({
      step_id: "s2",
      position: 2,
      mode: "blocked_judgment",
      lane: "people",
      hours_lane: "people",
      verdict: "human",
      ai_step: false,
      accountable: ANNA,
    }),
  ],
};
const second = (id: string) => document.querySelector<HTMLElement>(`[data-testid="coverage-step-second-${id}"]`);

describe("the second line", () => {
  it("is one truncated line on the map's card, with the full text in its title", async () => {
    await render(
      <InProcess>
        <ProcessMap coverage={COVERAGE} focus={null} selected={null} onSelect={() => {}} />
      </InProcess>,
    );

    const line = second("s1")!;
    expect(line.textContent).toBe("Checks: Anna Maria Petrova-Vodkina");
    expect(line.title).toBe("Checks: Anna Maria Petrova-Vodkina");
    expect(line.className).toContain("truncate");
    // QA task 1: a step people do names who answers for it, too.
    expect(second("s2")!.textContent).toBe("Answers: Anna");
  });

  const DEEPSEEK = makeAgent({ pack_id: "p1", pack_code: "drafting", agent_id: "a1", agent_name: "DeepSeek", agent_manual: true });
  const RECRUITER = makeHuman({ employee_id: "e-rec", name: "Recruiter 2010", position: null, label: "assigned" as const, missing_codes: [] });
  const firstLine = (id: string) =>
    document.querySelector<HTMLElement>(`[data-testid="coverage-match-row-${id}"] > span:nth-of-type(2)`)!;
  // What QA saw: a drafted step with its bot and no checker, and a people's
  // step with its doer and nobody answering - each said only what was missing.
  const ASKING: Coverage = {
    ...COVERAGE,
    steps: [
      step({ step_id: "s1", agent: DEEPSEEK, needs_accountable: true, open_items: ["checkers"] }),
      step({
        step_id: "s2",
        position: 2,
        mode: "blocked_judgment",
        lane: "people",
        hours_lane: "people",
        verdict: "human",
        ai_step: false,
        executors: [RECRUITER],
        human: RECRUITER,
        needs_accountable: true,
        open_items: ["checkers"],
      }),
      step({
        step_id: "s3",
        position: 3,
        mode: "blocked_judgment",
        lane: "people",
        hours_lane: "people",
        verdict: "human",
        ai_step: false,
        executors: [RECRUITER],
        human: RECRUITER,
        accountable: { ...ANNA, name: "Vladimir Sukhov" },
      }),
      // Its open item is the bot's instruction: the first line's.
      step({
        step_id: "s4",
        position: 4,
        agent: DEEPSEEK,
        accountable: ANNA,
        needs_instruction: true,
        open_items: ["instructions"],
      }),
    ],
  };

  it("keeps who drafts or does the step on the first line, and says who is missing on the second (QA task 2)", async () => {
    await render(
      <InProcess>
        <ProcessMap coverage={ASKING} focus={null} selected={null} onSelect={() => {}} />
      </InProcess>,
    );

    expect(firstLine("s1").textContent).toBe("Your bot: DeepSeek");
    expect(second("s1")!.textContent).toBe("Checker not set");
    expect(second("s1")!.dataset.missing).toBe("");
    // Orange, as it was on the first line.
    expect(second("s1")!.querySelector("span")!.className).toContain("text-orange-700");

    expect(firstLine("s2").textContent).toBe("Recruiter 2010");
    expect(second("s2")!.textContent).toBe("Nobody answers for it yet");
    expect(second("s2")!.dataset.missing).toBe("");

    // The open item's dot stands by the line that says it (review, HRP-1293).
    const dot = (el: HTMLElement) => el.querySelector(".bg-orange-500");
    for (const id of ["s1", "s2"]) {
      expect(dot(firstLine(id))).toBeNull();
      expect(dot(second(id)!)).not.toBeNull();
    }
    expect(dot(firstLine("s4"))).not.toBeNull();
    expect(dot(second("s4")!)).toBeNull();
  });

  it("names who answers for a people's step under who does it (QA task 1)", async () => {
    await render(
      <InProcess>
        <ProcessMap coverage={ASKING} focus={null} selected={null} onSelect={() => {}} />
      </InProcess>,
    );

    expect(firstLine("s3").textContent).toBe("Recruiter 2010");
    expect(second("s3")!.textContent).toBe("Answers: Vladimir Sukhov");
    expect(second("s3")!.dataset.missing).toBeUndefined();
    // Still one line more, however long: the card grows by one line at most.
    const card = document.querySelector('[data-testid="coverage-match-row-s3"]')!;
    expect(card.querySelectorAll(":scope > span")).toHaveLength(3);
  });

  it("says the same in the table: who does it in the row, the checker in its column", async () => {
    await render(
      <InProcess>
        <ProcessTable coverage={ASKING} focus={null} selected={null} openItems={0} onSelect={() => {}} />
      </InProcess>,
    );
    const cells = (id: string) =>
      [...document.querySelectorAll(`[data-testid="coverage-match-row-${id}"] td`)].map((td) => td.textContent);

    // Step, who does it, who checks: the name stays where nobody checks yet.
    expect(cells("s1").slice(1, 4)).toEqual(["Step", "Your bot: DeepSeek", enMessages.coverage.notSet]);
    expect(cells("s2").slice(1, 4)).toEqual(["Step", "Recruiter 2010", enMessages.coverage.notSet]);
    expect(cells("s3").slice(1, 4)).toEqual(["Step", "Recruiter 2010", "Vladimir Sukhov"]);
    for (const id of ["s1", "s2", "s3"]) expect(second(id)).toBeNull();
  });

  it("leaves the checker out of the table's row: it has a Who checks column", async () => {
    await render(
      <InProcess>
        <ProcessTable coverage={COVERAGE} focus={null} selected={null} openItems={0} onSelect={() => {}} />
      </InProcess>,
    );

    expect(second("s1")).toBeNull();
    const row = document.querySelector('[data-testid="coverage-match-row-s1"]')!;
    expect(row.textContent!.match(/Anna Maria Petrova-Vodkina/g)).toHaveLength(1);
  });
});
