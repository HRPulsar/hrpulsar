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
import { makeStep } from "./coverage-step-factory";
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

const updateStep = vi.fn();
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { updateStep },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { ProcessMap } = await import("@/components/coverage/process-map");
const { InProcess } = await import("./coverage-process-harness");

const step = (over: Partial<CoverageStep> = {}): CoverageStep =>
  makeStep({
    title: "Draft the summary",
    codes: ["P1", "P5"],
    required_codes: ["P1", "P5"],
    // A company's AI step with a role and no bot yet.
    open_items: ["bots"],
  }, over);

const coverage = (row: CoverageStep) =>
  ({
    container_id: "c-1",
    status: "active",
    mapping_pending: false,
    candidate_step_ids: [],
    shares: { moves: 0, to_review: 0, stays: 0 },
    hours: { total: 0, moves: 0, to_review: 0, stays: 0, unestimated: 0, to_review_after: 0, freed: 0, automated: 0, fact_30d: null },
    quality: { no: 0, draft: 0, strong: 0, better_than_human: 0 },
    hourly_rate: null,
    hourly_rate_currency: null,
    money: null,
    review_human_share_default: 50,
    bots: [],
    steps: [row],
  }) satisfies Coverage;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  updateStep.mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function map(row: CoverageStep) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <InProcess canEdit rows={row}>
          <ProcessMap coverage={coverage(row)} focus={null} selected={null} onSelect={() => {}} />
        </InProcess>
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
    updateStep.mockResolvedValue({ id: "s1" });
    await map(step());
    await dropOnAiAndConfirm();
    expect(updateStep).toHaveBeenCalledExactlyOnceWith("s1", { manual_mode: "automatable" });

    await map(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, mode_manual: true, awaits_role: true }));
    expect(card().dataset.lane).toBe("ai");
    expect(document.activeElement).toBe(card());
  });

  it("stays where it is after a move whose save failed, when the step reaches that lane later", async () => {
    updateStep.mockRejectedValue(new Error("offline"));
    await map(step());
    await dropOnAiAndConfirm();

    // Later the panel's menu puts the step there: the reload is not the move's.
    await map(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, mode_manual: true, awaits_role: true }));
    expect(card().dataset.lane).toBe("ai");
    expect(document.activeElement).not.toBe(card());
  });
});

describe("a card whose change is under way", () => {
  const draggable = () => card().hasAttribute("aria-roledescription");

  it("is not dragged again until its row is read after the save", async () => {
    let land!: (step: { id: string }) => void;
    updateStep.mockImplementation(() => new Promise((resolve) => (land = resolve)));
    await map(step());
    expect(draggable()).toBe(true);
    await dropOnAiAndConfirm();
    expect(draggable()).toBe(false);
    // Saved, the coverage not read yet: the card is still in its old lane.
    await act(async () => land({ id: "s1" }));
    expect(card().dataset.lane).toBe("review");
    expect(draggable()).toBe(false);

    await map(step({ mode: "automatable", lane: "ai", hours_lane: "ai", ai_step: true, mode_manual: true, awaits_role: true }));
    expect(draggable()).toBe(true);
  });

  it("is dragged again at once when the save was refused", async () => {
    updateStep.mockRejectedValue(new Error("offline"));
    await map(step());
    await dropOnAiAndConfirm();
    expect(draggable()).toBe(true);
  });
});
