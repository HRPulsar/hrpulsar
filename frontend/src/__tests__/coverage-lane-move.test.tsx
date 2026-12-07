// @vitest-environment jsdom
//
// HRP-1287: a step dragged into another lane of its row - who may drag
// which step, and the confirmation that sends the same manual mode as the
// panel's "Change the split by hand".

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { LaneMoveDialog } from "@/components/coverage/lane-move";
import { LANE_MODE, canDrag } from "@/components/coverage/process-lanes";
import { ProcessMap } from "@/components/coverage/process-map";
import type { Coverage, CoverageStep } from "@/lib/api/work";

// The first render of the dialog compiles cold; on a loaded machine it takes
// longer than vitest's 5 s default.
vi.setConfig({ testTimeout: 15_000 });

function step(over: Partial<CoverageStep> = {}): CoverageStep {
  return {
    step_id: "s1",
    position: 1,
    title: "Check the documents",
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

describe("canDrag", () => {
  it("lets an editor drag a step in scope", () => {
    expect(canDrag(step(), true)).toBe(true);
    expect(canDrag(step({ verdict: "gap" }), true)).toBe(true);
  });

  it("keeps a step out of scope, one not split yet, and every step of a reader where they are", () => {
    expect(canDrag(step({ in_scope: false, verdict: "out_of_scope" }), true)).toBe(false);
    expect(canDrag(step({ verdict: "unclassified" }), true)).toBe(false);
    expect(canDrag(step(), false)).toBe(false);
  });
});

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

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

describe("LaneMoveDialog", () => {
  it.each([
    ["ai", "Are you sure an AI agent can do “Check the documents” on its own?"],
    ["review", "Are you sure AI does “Check the documents” with a person checking?"],
    ["people", "Are you sure a person does “Check the documents”?"],
  ] as const)("asks about the lane it was dropped in: %s", async (lane, question) => {
    await render(<LaneMoveDialog move={{ row: step(), lane }} onClose={() => {}} onConfirm={async () => true} />);

    expect(byId("coverage-move-dialog")!.textContent).toContain(question);
  });

  it("sends the lane's manual mode on Confirm and nothing on Cancel", async () => {
    const onConfirm = vi.fn(async () => true);
    const onClose = vi.fn();
    await render(<LaneMoveDialog move={{ row: step(), lane: "ai" }} onClose={onClose} onConfirm={onConfirm} />);

    await act(async () => byId("coverage-move-cancel")!.click());
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();

    await act(async () => byId("coverage-move-confirm")!.click());
    expect(onConfirm).toHaveBeenCalledWith("s1", { manual_mode: LANE_MODE.ai });
  });

  it("stays open on Esc while the move is being saved: the change lands anyway", async () => {
    let saved = () => {};
    const onConfirm = vi.fn(() => new Promise<boolean>((resolve) => (saved = () => resolve(true))));
    const onClose = vi.fn();
    await render(<LaneMoveDialog move={{ row: step(), lane: "ai" }} onClose={onClose} onConfirm={onConfirm} />);

    await act(async () => byId("coverage-move-confirm")!.click());
    await act(async () => {
      byId("coverage-move-dialog")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(onClose).not.toHaveBeenCalled();

    await act(async () => saved());
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("the map's cards", () => {
  const coverage = {
    container_id: "c-1",
    status: "active",
    mapping_pending: false,
    candidate_step_ids: [],
    shares: { moves: 0, to_review: 0, stays: 0 },
    hours: { total: 0, moves: 0, to_review: 0, stays: 0, unestimated: 0, to_review_after: 0, freed: 0, automated: 0 },
    quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
    hourly_rate: null,
    hourly_rate_currency: null,
    money: null,
    review_human_share_default: 50,
    steps: [
      step(),
      step({ step_id: "s2", position: 2, in_scope: false, mode: "blocked_physical", verdict: "out_of_scope", quality: null }),
      step({ step_id: "s3", position: 3, in_scope: false, mode: null, verdict: "unclassified", quality: null }),
    ],
  } satisfies Coverage;
  const ctx = { candidates: new Set<string>(), botsRequired: true };
  const card = (id: string) => byId(`coverage-match-row-${id}`)!;

  it("are draggable for an editor, and say why a step out of scope is not", async () => {
    await render(
      <ProcessMap coverage={coverage} ctx={ctx} focus={null} selected={null} onSelect={() => {}} canEdit onOverride={async () => true} />,
    );

    expect(card("s1").getAttribute("aria-roledescription")).toBe("draggable step");
    expect(card("s2").hasAttribute("aria-roledescription")).toBe(false);
    expect(card("s2").title).toBe("Only people can do this step");
    expect(card("s3").title).toBe("");
  });

  it("tell a screen reader that Space picks a card up - Enter opens it", async () => {
    await render(
      <ProcessMap coverage={coverage} ctx={ctx} focus={null} selected={null} onSelect={() => {}} canEdit onOverride={async () => true} />,
    );

    const described = document.getElementById(card("s1").getAttribute("aria-describedby")!)!;
    expect(described.textContent).toContain("press Space");
    expect(described.textContent).toContain("Enter on a step opens it");
  });

  it("are plain buttons for a reader", async () => {
    await render(<ProcessMap coverage={coverage} ctx={ctx} focus={null} selected={null} onSelect={() => {}} />);

    expect(card("s1").hasAttribute("aria-roledescription")).toBe(false);
    expect(card("s2").title).toBe("");
  });
});
