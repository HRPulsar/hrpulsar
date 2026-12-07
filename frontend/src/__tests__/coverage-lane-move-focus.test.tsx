// @vitest-environment jsdom
//
// HRP-1287: a card moved to another lane gets the keyboard back once the
// coverage reloads with it there - only after a move that landed. A move
// whose save failed must not take the keyboard later, when the same step
// reaches that lane another way (the panel's menu).

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Coverage, CoverageStep } from "@/lib/api/work";

// The drop itself is dnd-kit's and needs a real layout; here the test makes
// it, by calling the map's drop handler.
const drop: { onDragEnd?: (e: { active: { id: string }; over: { id: string } | null }) => void } = {};
vi.mock("@dnd-kit/core", async (importOriginal) => {
  const real = await importOriginal<typeof import("@dnd-kit/core")>();
  return {
    ...real,
    DndContext: ({ onDragEnd, children }: { onDragEnd: typeof drop.onDragEnd; children: ReactNode }) => {
      drop.onDragEnd = onDragEnd;
      return children;
    },
  };
});

const { ProcessMap } = await import("@/components/coverage/process-map");

const step = (over: Partial<CoverageStep> = {}): CoverageStep => ({
  step_id: "s1",
  position: 1,
  title: "Draft the summary",
  state: "accepted",
  codes: ["P1", "P5"],
  required_codes: ["P1", "P5"],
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
});

const coverage = (row: CoverageStep) =>
  ({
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
    steps: [row],
  }) satisfies Coverage;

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

async function map(row: CoverageStep, onOverride: () => Promise<boolean>) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ProcessMap
          coverage={coverage(row)}
          ctx={{ candidates: new Set(), botsRequired: true }}
          focus={null}
          selected={null}
          onSelect={() => {}}
          canEdit
          onOverride={onOverride}
        />
      </NextIntlClientProvider>,
    );
  });
}

const card = () => document.querySelector<HTMLElement>('[data-testid="coverage-match-row-s1"]')!;

async function dropOnAiAndConfirm() {
  await act(async () => drop.onDragEnd!({ active: { id: "s1" }, over: { id: "s1:ai" } }));
  await act(async () => document.querySelector<HTMLElement>('[data-testid="coverage-move-confirm"]')!.click());
  document.body.focus();
}

describe("the keyboard after a lane move", () => {
  it("goes back to the card once the coverage shows it in the new lane", async () => {
    const onOverride = vi.fn(async () => true);
    await map(step(), onOverride);
    await dropOnAiAndConfirm();
    expect(onOverride).toHaveBeenCalledWith("s1", { manual_mode: "automatable" });

    await map(step({ mode: "automatable", mode_manual: true }), onOverride);
    expect(card().dataset.lane).toBe("ai");
    expect(document.activeElement).toBe(card());
  });

  it("stays where it is after a move whose save failed, when the step reaches that lane later", async () => {
    const onOverride = vi.fn(async () => false);
    await map(step(), onOverride);
    await dropOnAiAndConfirm();

    // Later the panel's menu puts the step there: the reload is not the move's.
    await map(step({ mode: "automatable", mode_manual: true }), onOverride);
    expect(card().dataset.lane).toBe("ai");
    expect(document.activeElement).not.toBe(card());
  });
});
