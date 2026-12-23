// @vitest-environment jsdom
//
// HRP-866 (W6-10) - the AI roles of a process: the steps a bot takes,
// folded by AI role and ordered by the hours behind them. No step for a
// bot - no section. HRP-1280: folded by default under the map, in the
// screen's words; the bot kit downloads from To finish now
// (coverage-process-screen.test.tsx).

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { CoverageStep } from "@/lib/api/work";

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { registerAgent: vi.fn() },
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { AgentGuide, agentGroups } = await import("@/components/coverage/agent-guide");

function step(position: number, pack: string | null, patch: Partial<CoverageStep> = {}): CoverageStep {
  return {
    step_id: `s-${position}`,
    position,
    title: `Step ${position}`,
    state: "accepted",
    codes: [],
    required_codes: [],
    in_scope: true,
    mode: "automatable",
    quality: "strong",
    verdict: "agent",
    agent: pack
      ? { pack_id: `pack-${pack}`, pack_code: pack, agent_id: null, agent_name: null }
      : null,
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
    ...patch,
  };
}

describe("agentGroups", () => {
  it("counts the hours a group frees, not what its checker keeps", () => {
    // HRP-858: the same figure as the summary's "frees up" - a reviewed
    // step hands over only what its checker does not keep.
    const groups = agentGroups([
      step(1, "drafting", { hours_per_year: 100, mode: "review_required", review_human_share: 30 }),
    ]);
    expect(groups[0].hours).toBe(70);
  });

  it("folds the steps by agent type, largest yearly hours first", () => {
    const groups = agentGroups([
      step(3, "extraction", { hours_per_year: 50, mode: "review_required", skill_status: "ready" }),
      step(1, "extraction", { hours_per_year: 100 }),
      step(2, "drafting", { hours_per_year: 300, mode: "draft_then_review" }),
      step(4, "coordinator"),
    ]);

    expect(groups.map((g) => g.packCode)).toEqual(["drafting", "extraction", "coordinator"]);
    const extraction = groups[1];
    expect(extraction.steps.map((s) => s.position)).toEqual([1, 3]);
    expect(extraction.hours).toBe(150);
    expect(extraction.ready).toBe(1);
    expect(extraction.packId).toBe("pack-extraction");
    // No estimate is no hours, not a missing group.
    expect(groups[2].hours).toBe(0);
  });

  it("settles a tie in hours by the first step", () => {
    const groups = agentGroups([
      step(5, "drafting", { hours_per_year: 10 }),
      step(2, "extraction", { hours_per_year: 10 }),
    ]);
    expect(groups.map((g) => g.packCode)).toEqual(["extraction", "drafting"]);
  });

  it("leaves out what no agent takes", () => {
    expect(
      agentGroups([
        // A person the company named outranks the agent that could.
        step(1, "extraction", { verdict: "human", hours_per_year: 500 }),
        // Stays with people: outside the two agent buckets.
        step(2, "extraction", { mode: "blocked_judgment", hours_per_year: 500 }),
        step(3, null, { verdict: "gap" }),
        step(4, null, { verdict: "out_of_scope", mode: null, in_scope: false }),
      ]),
    ).toEqual([]);
  });

  it("keeps the tenant's own pack apart from the built-in one of the same code", () => {
    // HRP-911: two agent types to set up, as the archive's README lists them.
    const own = step(2, "drafting", {
      agent: { pack_id: "own-drafting", pack_code: "drafting", agent_id: null, agent_name: null },
    });
    const groups = agentGroups([step(1, "drafting", { hours_per_year: 10 }), own]);
    expect(groups.map((g) => g.packId)).toEqual(["pack-drafting", "own-drafting"]);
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

const onSkill = vi.fn();

async function render(steps: CoverageStep[], props: { canEdit?: boolean; archived?: boolean; canRegisterAgent?: boolean } = {}) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <AgentGuide
          steps={steps}
          canEdit={props.canEdit ?? true}
          archived={props.archived}
          canRegisterAgent={props.canRegisterAgent ?? true}
          packLabel={(code) => `pack:${code}`}
          onSkill={onSkill}
          onChanged={() => {}}
        />
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => container.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;

describe("AgentGuide", () => {
  it("is absent when no step is an agent's", async () => {
    await render([step(1, null, { verdict: "gap" })]);
    expect(byId("coverage-guide")).toBeNull();
  });

  it("is folded until the reader opens it (HRP-1280)", async () => {
    await render([step(1, "extraction")]);
    const guide = byId("coverage-guide") as HTMLDetailsElement;
    expect(guide.tagName).toBe("DETAILS");
    expect(guide.open).toBe(false);
  });

  it("counts the AI roles and lists them by hours", async () => {
    await render([
      step(1, "extraction", { hours_per_year: 1200 }),
      step(2, "drafting", { hours_per_year: 3000.4 }),
    ]);

    expect(byId("coverage-guide-title")!.textContent).toBe("AI roles in this process (2)");
    const groups = [...container.querySelectorAll('[data-testid^="coverage-guide-group-"]')]
      .map((el) => el.getAttribute("data-testid"))
      .filter((id) => /group-[a-z_]+$/.test(id!));
    expect(groups).toEqual([
      "coverage-guide-group-drafting",
      "coverage-guide-group-extraction",
    ]);
    expect(byId("coverage-guide-group-drafting")!.textContent).toContain("pack:drafting");
    expect(byId("coverage-guide-group-drafting-hours")!.textContent).toBe("takes over 3,000 h a year");
    // HRP-866 REDO: a role is not numbered, a step carries its own number.
    expect(byId("coverage-guide-group-drafting")!.textContent).not.toMatch(/^1/);
    expect(byId("coverage-guide-group-drafting")!.textContent).toContain("2. Step 2");
  });

  it("says hours are not set rather than showing zero", async () => {
    await render([step(1, "extraction")]);
    expect(byId("coverage-guide-group-extraction-hours")!.textContent).toBe(
      enMessages.coverage.rolesGuideHoursUnknown,
    );
  });

  it("counts the ready instructions and carries no download of its own", async () => {
    await render([step(1, "extraction"), step(2, "extraction", { skill_status: "ready" })]);

    expect(byId("coverage-guide-group-extraction-skills")!.textContent).toBe("Instructions: 1 of 2");
    // HRP-1280: the bot kit downloads from To finish.
    expect(byId("coverage-guide-download")).toBeNull();
  });

  it("opens the step's own instruction dialog - the existing generation, not a second one", async () => {
    const target = step(1, "extraction");
    await render([target]);

    expect(byId("coverage-guide-skill-s-1")!.textContent).toBe(enMessages.coverage.createInstruction);
    await act(async () => byId("coverage-guide-skill-s-1")!.click());

    expect(onSkill).toHaveBeenCalledWith(target);
  });

  it("offers the registration only where no bot is connected and the viewer may", async () => {
    const registered = step(2, "drafting", {
      agent: { pack_id: "p-d", pack_code: "drafting", agent_id: "a-1", agent_name: "Claude Code", agent_manual: true },
    });
    await render([step(1, "extraction"), registered]);

    expect(byId("coverage-guide-group-extraction-use-agent")).not.toBeNull();
    expect(byId("coverage-guide-group-drafting-use-agent")).toBeNull();
    // HRP-1325: a bot stands on a step, named under it - the role has no line.
    expect(byId("coverage-guide-group-drafting-agent")).toBeNull();
    expect(byId("coverage-guide-step-bot-s-2")!.textContent).toBe("Bot for this step: Claude Code");
    expect(byId("coverage-guide-group-extraction-agent")!.textContent).toBe(
      enMessages.coverage.rolesGuideNoBot,
    );

    await render([step(1, "extraction"), registered], { canRegisterAgent: false });
    expect(byId("coverage-guide-group-extraction-use-agent")).toBeNull();
  });

  it("lets a reader open a ready instruction but not start one", async () => {
    await render(
      [step(1, "extraction"), step(2, "extraction", { skill_status: "ready" })],
      { canEdit: false },
    );

    expect((byId("coverage-guide-skill-s-1") as HTMLButtonElement).disabled).toBe(true);
    expect(byId("coverage-guide-skill-s-1")!.title).toBe(enMessages.coverage.instructionReadOnlyHint);
    expect((byId("coverage-guide-skill-s-2") as HTMLButtonElement).disabled).toBe(false);
    expect(byId("coverage-guide-skill-s-2")!.textContent).toBe(enMessages.coverage.openInstruction);
  });

  it("says an archived process is why an instruction cannot be started", async () => {
    // HRP-1286: the owner reads the archive as the reason, not a missing role.
    await render([step(1, "extraction")], { canEdit: false, archived: true });

    expect((byId("coverage-guide-skill-s-1") as HTMLButtonElement).disabled).toBe(true);
    expect(byId("coverage-guide-skill-s-1")!.title).toBe(enMessages.coverage.archivedReadOnly);
  });
});
