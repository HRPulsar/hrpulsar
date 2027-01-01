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
import { makeAgent, makeStep, realStep } from "./coverage-step-factory";
import type { CoverageStep } from "@/lib/api/work";

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { registerAgent: vi.fn() },
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: { roles: ["employee"], sections: { "bot-skills": "view" } } }) }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { AgentGuide, agentGroups } = await import("@/components/coverage/agent-guide");
const { InProcess } = await import("./coverage-process-harness");

function step(position: number, pack: string | null, patch: Partial<CoverageStep> = {}): CoverageStep {
  return makeStep({
    step_id: `s-${position}`,
    position,
    title: `Step ${position}`,
    codes: [],
    required_codes: [],
    mode: "automatable",
    lane: "ai",
    hours_lane: "ai",
    ai_step: true,
    agent: pack
      ? makeAgent({ pack_id: `pack-${pack}`, pack_code: pack })
      : null,
  }, patch);
}

describe("agentGroups", () => {
  it("counts the hours a group frees, not what its checker keeps", () => {
    // HRP-858: the same figure as the summary's "frees up" - a reviewed
    // step hands over only what its checker does not keep.
    const groups = agentGroups([
      step(1, "drafting", {
        hours_per_year: 100,
        mode: "review_required",
        lane: "review",
        hours_lane: "review",
        ai_step: true,
        review_human_share: 30,
      }),
    ]);
    expect(groups[0].hours).toBe(70);
  });

  it("folds the steps by agent type, largest yearly hours first", () => {
    const groups = agentGroups([
      step(3, "extraction", {
        hours_per_year: 50,
        mode: "review_required",
        lane: "review",
        hours_lane: "review",
        ai_step: true,
        skill_status: "ready",
      }),
      step(1, "extraction", { hours_per_year: 100 }),
      step(2, "drafting", { hours_per_year: 300, mode: "draft_then_review", lane: "review", hours_lane: "review", ai_step: true }),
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
    // Whether AI does a step is the backend's word (`ai_step`): rows it
    // computed, each with hours - all four left out, though a role matches two.
    const rows = [
      // A person the company named outranks the agent that could.
      realStep("ai/role/no-bot/no-code/assigned"),
      // Stays with people: outside the two agent buckets.
      realStep("people/role/no-bot/no-code/free"),
      realStep("people/no-role/no-bot/no-code/free"),
      realStep("out-of-scope/no-role/no-bot/no-code/free"),
    ];
    expect(rows.map((r) => [r.verdict, r.mode, !!r.agent?.pack_code])).toEqual([
      ["human", "automatable", true],
      ["agent", "blocked_judgment", true],
      ["gap", "blocked_judgment", false],
      ["out_of_scope", "blocked_physical", false],
    ]);
    expect(agentGroups(rows)).toEqual([]);
  });

  it("keeps the tenant's own pack apart from the built-in one of the same code", () => {
    // HRP-911: two agent types to set up, as the archive's README lists them.
    const own = step(2, "drafting", {
      agent: makeAgent({ pack_id: "own-drafting", pack_code: "drafting" }),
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
        <InProcess
          canEdit={props.canEdit ?? true}
          archived={props.archived ?? false}
          canRegisterAgent={props.canRegisterAgent ?? true}
        >
          <AgentGuide steps={steps} packLabel={(code) => `pack:${code}`} onSkill={onSkill} />
        </InProcess>
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => container.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;

describe("AgentGuide", () => {
  it("is absent when no step is an agent's", async () => {
    await render([step(1, null, { verdict: "gap", ai_step: false })]);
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

  it("links a step to its skill in the library, whatever the instruction's status (HRP-1363)", async () => {
    await render([
      step(1, "extraction", { skill_status: "ready", bot_skill_id: "sk-1" }),
      // The role changed since: no ready file, the skill is still there.
      step(2, "extraction", { bot_skill_id: "sk-2" }),
      step(3, "extraction", { skill_status: "ready" }),
    ]);

    expect(byId("coverage-guide-link-bot-skill-s-1")!.getAttribute("href")).toBe("/bot-skills/sk-1");
    expect(byId("coverage-guide-link-bot-skill-s-1")!.textContent).toBe(enMessages.coverage.openInBotSkills);
    expect(byId("coverage-guide-link-bot-skill-s-2")!.getAttribute("href")).toBe("/bot-skills/sk-2");
    expect(byId("coverage-guide-link-bot-skill-s-3")).toBeNull();
  });

  it("offers the registration only where no bot is connected and the viewer may", async () => {
    const registered = step(2, "drafting", {
      agent: makeAgent({ pack_id: "p-d", pack_code: "drafting", agent_id: "a-1", agent_name: "Claude Code", agent_manual: true }),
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
