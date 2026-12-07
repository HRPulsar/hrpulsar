// @vitest-environment jsdom
//
// HRP-1293: the card's second line - who checks a step AI drafts, who
// answers for a step AI does. The map and the table draw the same parts.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import enMessages from "../../messages/en.json";
import type { Lane } from "@/components/coverage/process-lanes";
import { ProcessMap } from "@/components/coverage/process-map";
import { ProcessTable } from "@/components/coverage/process-table";
import { useStepSecondLine } from "@/components/coverage/step-meta";
import type { Coverage, CoverageStep } from "@/lib/api/work";

const ANNA = { employee_id: "e-anna", name: "Anna", position: null };

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return {
    step_id: "s1",
    position: 1,
    title: "Step",
    state: "accepted",
    codes: ["P1"],
    required_codes: ["P1"],
    in_scope: true,
    mode: "draft_then_review",
    quality: "strong",
    verdict: "agent",
    agent: { pack_id: "p1", pack_code: "drafting", agent_id: null, agent_name: null },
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
    review_human_share: null,
    todo: null,
    ...over,
  };
}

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

async function secondLine(row: CoverageStep, lane: Lane): Promise<string[]> {
  function Probe() {
    return <output>{JSON.stringify(useStepSecondLine()(row, lane))}</output>;
  }
  await render(<Probe />);
  return JSON.parse(container.querySelector("output")!.textContent!);
}

describe("useStepSecondLine", () => {
  it("names who checks a step AI drafts", async () => {
    expect(await secondLine(step({ accountable: ANNA }), "review")).toEqual(["Checks: Anna"]);
  });

  it("names who answers for a step AI does", async () => {
    expect(await secondLine(step({ mode: "automatable", accountable: ANNA }), "ai")).toEqual(["Answers: Anna"]);
  });

  it("says nothing on a step people do", async () => {
    expect(await secondLine(step({ mode: "blocked_judgment", accountable: ANNA }), "people")).toEqual([]);
  });

  it("says nothing while nobody is named: the first line asks for them", async () => {
    expect(await secondLine(step({ needs_accountable: true }), "review")).toEqual([]);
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
  },
  quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
  hourly_rate: null,
  hourly_rate_currency: null,
  money: null,
  review_human_share_default: 50,
  steps: [
    step({ step_id: "s1", accountable: { ...ANNA, name: "Anna Maria Petrova-Vodkina" } }),
    step({ step_id: "s2", position: 2, mode: "blocked_judgment", verdict: "human", accountable: ANNA }),
  ],
};
const CTX = { candidates: new Set<string>(), botsRequired: true };
const second = (id: string) => document.querySelector<HTMLElement>(`[data-testid="coverage-step-second-${id}"]`);

describe("the second line", () => {
  it("is one truncated line on the map's card, with the full text in its title", async () => {
    await render(<ProcessMap coverage={COVERAGE} ctx={CTX} focus={null} selected={null} onSelect={() => {}} />);

    const line = second("s1")!;
    expect(line.textContent).toBe("Checks: Anna Maria Petrova-Vodkina");
    expect(line.title).toBe("Checks: Anna Maria Petrova-Vodkina");
    expect(line.className).toContain("truncate");
    expect(second("s2")).toBeNull();
  });

  it("leaves the checker out of the table's row: it has a Who checks column", async () => {
    await render(
      <ProcessTable coverage={COVERAGE} ctx={CTX} focus={null} selected={null} openItems={0} onSelect={() => {}} />,
    );

    expect(second("s1")).toBeNull();
    const row = document.querySelector('[data-testid="coverage-match-row-s1"]')!;
    expect(row.textContent!.match(/Anna Maria Petrova-Vodkina/g)).toHaveLength(1);
  });
});
