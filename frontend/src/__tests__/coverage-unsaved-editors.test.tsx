// @vitest-environment jsdom
//
// HRP-1417: every editor of the Coverage section says when it holds input
// that is not saved - the browser asks before a reload or a closed tab, the
// language switcher before it remounts the page (`hasUnsavedChanges`). An
// editor nobody typed in, and one that saved, says nothing.

import { NextIntlClientProvider, useTranslations } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { makeAgent, makeStep, makeWorkStep } from "./coverage-step-factory";
import { hasUnsavedChanges } from "@/hooks/use-unsaved-changes-guard";
import type { Coverage, Primitive, WorkContainer } from "@/lib/api/work";

const api = {
  updateStep: vi.fn(),
  reclassifyStep: vi.fn(),
  setStepPrimitives: vi.fn(),
  listAgents: vi.fn(),
  listPacks: vi.fn(),
  stepPeople: vi.fn(),
  listPeople: vi.fn(),
  getAccess: vi.fn(),
  setAccess: vi.fn(),
  updateContainer: vi.fn(),
  createContainer: vi.fn(),
  createHireNeed: vi.fn(),
  registerAgent: vi.fn(),
};

vi.setConfig({ testTimeout: 15_000 });
vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: api,
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ canViewSection: () => true, canManageSection: () => true, canAdminister: true }),
}));
vi.mock("@/hooks/use-cost-confirmation", () => ({ useCostConfirmation: () => ({ cost: null }) }));
vi.mock("@/components/require-section", () => ({
  RequireSection: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("@/components/subject-area-select", () => ({ SubjectAreaSelect: () => null }));

const { StepsEditor } = await import("@/components/coverage/steps-editor");
const { HoursEditor } = await import("@/components/coverage/hours-editor");
const { AssignPersonDialog } = await import("@/components/coverage/assign-person-dialog");
const { RegisterAgentInline } = await import("@/components/coverage/register-agent-inline");
const { HireFromStepDialog } = await import("@/components/coverage/hire-from-step-dialog");
const { StepPanel } = await import("@/components/coverage/step-panel");
const { AccessDialog } = await import("@/components/coverage/access-dialog");
const { ContainerActions } = await import("@/components/coverage/container-actions");
const { default: NewContainerPage } = await import("@/app/(dashboard)/coverage/new/page");
const { InProcess } = await import("./coverage-process-harness");

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
  api.listPeople.mockResolvedValue([]);
  api.stepPeople.mockResolvedValue([]);
  api.listAgents.mockResolvedValue({ items: [], total: 0 });
  api.listPacks.mockResolvedValue([]);
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  // A closed editor takes its warning with it.
  expect(hasUnsavedChanges()).toBe(false);
});

async function render(node: ReactNode) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <InProcess canEdit canRegisterAgent>
          {node}
        </InProcess>
      </NextIntlClientProvider>,
    );
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
async function click(id: string) {
  expect(byId(id), id).toBeTruthy();
  await act(async () => byId(id)!.click());
}
async function type(id: string, value: string) {
  const el = byId(id) as HTMLInputElement | HTMLTextAreaElement;
  expect(el, id).toBeTruthy();
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
async function leave(id: string) {
  await act(async () => {
    byId(id)!.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  });
}

/** What the browser asks on F5 or on closing the tab. */
function browserAsks(): boolean {
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  return unload.defaultPrevented;
}

/** Typed: a warning; typed back to what is stored: none. */
async function warnsOver(id: string, typed: string, stored: string) {
  expect(hasUnsavedChanges(), `${id} untouched`).toBe(false);
  await type(id, typed);
  expect(hasUnsavedChanges(), `${id} typed`).toBe(true);
  await type(id, stored);
  expect(hasUnsavedChanges(), `${id} typed back`).toBe(false);
}

// --- hours ------------------------------------------------------------------------

const COVERAGE: Coverage = {
  container_id: "c-1",
  status: "active",
  mapping_pending: false,
  candidate_step_ids: ["s-1"],
  shares: { moves: 0, to_review: 100, stays: 0 },
  hours: { total: 10, moves: 0, to_review: 10, stays: 0, unestimated: 0, to_review_after: 5, freed: 5, automated: 0, fact_30d: null },
  quality: { no: 0, draft: 1, strong: 0, better_than_human: 0 },
  hourly_rate: 50,
  hourly_rate_currency: "EUR",
  money: null,
  review_human_share_default: 50,
  bots: [],
  steps: [makeStep({ step_id: "s-1", hours_per_year: 10, review_human_share: 50 })],
};

function Hours() {
  const t = useTranslations("coverage");
  return (
    <HoursEditor
      steps={[makeWorkStep({ hours_per_run: 10, runs_per_year: 1 })]}
      coverage={COVERAGE}
      t={t}
      onClose={() => {}}
    />
  );
}

describe("the hours editor", () => {
  it("does not take the prefilled share and rate for the editor's input", async () => {
    await render(<Hours />);

    expect((byId("coverage-weights-step-s-1-input-review-share") as HTMLInputElement).value).toBe("50");
    expect((byId("coverage-weights-step-s-1-input-rate") as HTMLInputElement).value).toBe("50");
    expect(hasUnsavedChanges()).toBe(false);
    expect(browserAsks()).toBe(false);
  });

  it("is done once saved with a third decimal: the step holds what was sent", async () => {
    api.updateStep.mockImplementation(async (_id: string, patch: object) => makeWorkStep({ runs_per_year: 1, ...patch }));
    await render(<Hours />);
    await type("coverage-weights-step-s-1-input-hours", "0.333");
    await click("coverage-btn-weights-save");
    expect(api.updateStep).toHaveBeenCalledExactlyOnceWith("s-1", { hours_per_run: 0.33 });
  });

  it("warns once the hours are typed, on a reload and a language change alike", async () => {
    await render(<Hours />);
    await warnsOver("coverage-weights-step-s-1-input-hours", "12", "10");
    await type("coverage-weights-step-s-1-input-hours", "12");
    expect(browserAsks()).toBe(true);
  });
});

// --- the Steps tab ------------------------------------------------------------------

describe("the steps editor", () => {
  const PRIMITIVES = [
    { id: "p-1", code: "P1", kind: "cognitive", i18n_key: "work.primitive.P1", sort_index: 1 },
    { id: "p-2", code: "P2", kind: "cognitive", i18n_key: "work.primitive.P2", sort_index: 2 },
  ] satisfies Primitive[];
  const STEP = makeWorkStep({ description: "The first draft", phase: "Intake", hours_per_run: 1, runs_per_year: 10 });
  const editor = (step = STEP) => (
    <StepsEditor
      containerId="c-1"
      steps={[step]}
      primitives={PRIMITIVES}
      canEdit
      canAccept
      onStepsChange={() => {}}
      onAccepted={() => {}}
    />
  );

  it.each([
    ["coverage-step-row-s-1-title", "Draft the contract", "Draft the offer"],
    ["coverage-step-row-s-1-description", "The second draft", "The first draft"],
    ["coverage-step-input-phase-s-1", "Review", "Intake"],
    ["coverage-step-row-s-1-input-hours", "2", "1"],
    ["coverage-step-row-s-1-input-runs", "12", "10"],
    ["coverage-step-input-new", "Sign the offer", " "],
  ])("warns over %s", async (id, typed, stored) => {
    await render(editor());
    await warnsOver(id, typed, stored);
  });

  it("stops warning once the field is saved, and goes on when the save failed", async () => {
    api.updateStep.mockRejectedValueOnce(new Error("offline"));
    await render(editor());
    await type("coverage-step-row-s-1-title", "Draft the contract");
    await leave("coverage-step-row-s-1-title");
    expect((byId("coverage-step-row-s-1-title") as HTMLInputElement).value).toBe("Draft the contract");
    expect(hasUnsavedChanges()).toBe(true);

    await render(editor({ ...STEP, title: "Draft the contract" }));
    expect(hasUnsavedChanges()).toBe(false);
  });

  it("warns over the comment to the classifier", async () => {
    await render(editor());
    await click("coverage-step-row-s-1-btn-reclassify");
    await warnsOver("coverage-reclassify-input", "It is a contract", "");
  });

  it("warns over the capabilities picked", async () => {
    await render(editor());
    await click("coverage-step-row-s-1-btn-capabilities");
    const pick = () => click("coverage-capability-option-P2");
    expect(hasUnsavedChanges()).toBe(false);
    await pick();
    expect(hasUnsavedChanges()).toBe(true);
    await pick();
    expect(hasUnsavedChanges()).toBe(false);
  });
});

// --- the windows and the panel ---------------------------------------------------------

describe("the windows of a step", () => {
  it("warns over the people picked for the step", async () => {
    api.stepPeople.mockResolvedValue([
      { employee_id: "e-olga", user_id: "u-olga", name: "Olga Berg", email: null, position_title: null, assignable: true },
    ]);
    api.listPeople.mockResolvedValue([
      { employee_id: "e-olga", user_id: "u-olga", name: "Olga Berg", email: null, position_title: null, assignable: true },
    ]);
    await render(
      <AssignPersonDialog containerId="c-1" stepId="s-1" field="executor_employee_ids" currentIds={[]} onClose={() => {}} />,
    );
    const option = "coverage-modal-assign-option-e-olga";
    expect(hasUnsavedChanges()).toBe(false);
    await click(option);
    expect(hasUnsavedChanges()).toBe(true);
    await click(option);
    expect(hasUnsavedChanges()).toBe(false);
  });

  it("warns over a new bot's name", async () => {
    await render(<RegisterAgentInline packId="p-drafting" stepIds={["s-1"]} testId="use" onRegistered={() => {}} />);
    await click("use");
    await warnsOver("use-input", "Mistral", " ");
  });

  it("warns over the code's name", async () => {
    await render(
      <StepPanel
        row={makeStep({
          code_does: true,
          code_name: "Python",
          agent: makeAgent({ pack_id: "p-drafting", pack_code: "drafting" }),
        })}
        capabilityLabel={(code) => code}
        packs={null}
        bots={[]}
        steps={[]}
        stored={[]}
        onLoadPacks={() => {}}
        onClose={() => {}}
        onSkill={() => {}}
        onHire={() => {}}
        onAssign={() => {}}
        onGrounds={() => {}}
        onEditHours={() => {}}
      />,
    );
    await warnsOver("coverage-code-name-s1", "Go", "Python");
  });
});

// --- while it is being saved ------------------------------------------------------------

describe("a window whose change is on its way", () => {
  const onClose = vi.fn();
  const OLGA = { employee_id: "e-olga", user_id: "u-olga", name: "Olga Berg", email: null, position_title: null, assignable: true };
  const PROCESS = { id: "p-1", type: "process", title: "Onboarding", description: "Text", goal: null, status: "active", my_access: "manage" } as WorkContainer;
  const STEP = makeWorkStep({ hours_per_run: 1, runs_per_year: 10 });

  function OwnHours() {
    const t = useTranslations("coverage");
    return <HoursEditor steps={[STEP]} coverage={COVERAGE} t={t} onClose={onClose} />;
  }

  /** The window, how it is opened and filled, its request, what sends it. */
  const WINDOWS: [string, () => ReactNode, () => Promise<void>, keyof typeof api, string, string][] = [
    [
      "the hours",
      () => <OwnHours />,
      () => type("coverage-weights-step-s-1-input-hours", "2"),
      "updateStep",
      "coverage-btn-weights-save",
      "coverage-weights-wizard",
    ],
    [
      "who does the step",
      () => (
        <AssignPersonDialog containerId="c-1" stepId="s-1" field="executor_employee_ids" currentIds={[]} onClose={onClose} />
      ),
      () => click("coverage-modal-assign-option-e-olga"),
      "updateStep",
      "coverage-modal-assign-btn-save",
      "coverage-modal-assign",
    ],
    [
      "a new bot",
      () => <RegisterAgentInline packId="p-drafting" stepIds={["s-1"]} testId="use" onRegistered={() => {}} />,
      async () => {
        await click("use");
        await type("use-input", "Mistral");
      },
      "registerAgent",
      "use-save",
      "use-dialog",
    ],
    [
      "the capabilities",
      () => (
        <StepsEditor
          containerId="c-1"
          steps={[STEP]}
          primitives={[{ id: "p-2", code: "P2", kind: "cognitive", i18n_key: "work.primitive.P2", sort_index: 2 }]}
          canEdit
          canAccept
          onStepsChange={() => {}}
          onAccepted={() => {}}
        />
      ),
      async () => {
        await click("coverage-step-row-s-1-btn-capabilities");
        await click("coverage-capability-option-P2");
      },
      "setStepPrimitives",
      "coverage-btn-capabilities-save",
      "coverage-modal-capabilities",
    ],
    [
      "a hire need",
      () => <HireFromStepDialog containerId="c-1" step={{ id: "s-1", title: "Draft" }} onClose={onClose} onCreated={() => {}} />,
      async () => {},
      "createHireNeed",
      "coverage-btn-hire-submit",
      "coverage-modal-hire",
    ],
    [
      "the process's texts",
      () => <ContainerActions container={PROCESS} testIdPrefix="coverage-btn" onChanged={() => {}} onDeleted={() => {}} />,
      async () => {
        await click("coverage-btn-actions");
        await click("coverage-btn-edit");
        await type("coverage-edit-input-title", "Hiring");
      },
      "updateContainer",
      "coverage-btn-edit-save",
      "coverage-modal-edit",
    ],
    [
      "who has access",
      () => <AccessDialog containerId="p-1" canChangeOwner onClose={onClose} onOwnerChanged={() => {}} />,
      () => click("coverage-access-visibility-company"),
      "setAccess",
      "coverage-access-btn-save",
      "coverage-access-dialog",
    ],
  ];

  it.each(WINDOWS)("%s: stays, with nothing to change in it, until the answer", async (_, node, fill, request, save, id) => {
    onClose.mockReset();
    api.stepPeople.mockResolvedValue([OLGA]);
    api.listPeople.mockResolvedValue([OLGA]);
    api.getAccess.mockResolvedValue({ visibility: "restricted", owner: null, rules: [], history: [] });
    let fail!: (err: Error) => void;
    api[request].mockImplementation(() => new Promise((_resolve, reject) => (fail = reject)));
    await render(node());
    await fill();
    await click(save);
    expect(api[request]).toHaveBeenCalledTimes(1);

    const leftOn = () =>
      [...byId(id)!.querySelectorAll<HTMLElement>("input, textarea, button, [role=checkbox], [role=radio]")].filter(
        (el) =>
          !el.matches(":disabled, [aria-disabled=true], [aria-hidden=true]") && el.dataset.slot !== "dialog-close",
      );
    const escape = () =>
      act(async () => {
        byId(id)!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      });
    expect(leftOn()).toEqual([]);
    await escape();
    await act(async () => byId(id)!.querySelector<HTMLElement>("[data-slot=dialog-close]")?.click());
    expect(onClose).not.toHaveBeenCalled();
    expect(byId(id)).not.toBeNull();

    // Refused: everything typed is there, and the window closes again.
    await act(async () => fail(new Error("offline")));
    expect(byId(id)).not.toBeNull();
    expect(leftOn()).not.toEqual([]);
    await escape();
    expect(onClose.mock.calls.length > 0 || byId(id) === null).toBe(true);
  });
});

// --- the process itself -------------------------------------------------------------------

describe("the process", () => {
  const PROCESS = {
    id: "p-1",
    type: "process",
    title: "Client onboarding",
    description: "We onboard a client.",
    goal: null,
    status: "active",
    my_access: "manage",
  } as WorkContainer;

  it.each([
    ["coverage-edit-input-title", "Onboarding", "Client onboarding"],
    ["coverage-edit-textarea-description", "Another text", "We onboard a client."],
    ["coverage-edit-textarea-goal", "Faster", ""],
  ])("warns over %s in the edit window", async (id, typed, stored) => {
    await render(
      <ContainerActions container={PROCESS} testIdPrefix="coverage-btn" onChanged={() => {}} onDeleted={() => {}} />,
    );
    await click("coverage-btn-actions");
    await click("coverage-btn-edit");
    await warnsOver(id, typed, stored);
  });

  it("warns over the access changed, not before it is loaded", async () => {
    let loaded!: (access: unknown) => void;
    api.getAccess.mockImplementation(() => new Promise((resolve) => (loaded = resolve)));
    await render(<AccessDialog containerId="p-1" canChangeOwner onClose={() => {}} onOwnerChanged={() => {}} />);
    expect(hasUnsavedChanges()).toBe(false);
    await act(async () =>
      loaded({
        visibility: "restricted",
        owner: null,
        rules: [{ role_code: null, position_id: null, employee_id: "e-2", label: "Bob" }],
        history: [],
      }),
    );
    expect(hasUnsavedChanges()).toBe(false);

    await click("coverage-access-visibility-company");
    expect(hasUnsavedChanges()).toBe(true);
    await click("coverage-access-visibility-restricted");
    expect(hasUnsavedChanges()).toBe(false);
    await click("coverage-access-rule-remove-employee-e-2");
    expect(hasUnsavedChanges()).toBe(true);
  });

  it.each(["coverage-input-title", "coverage-textarea-description", "coverage-textarea-goal"])(
    "warns over %s of a new one",
    async (id) => {
      await render(<NewContainerPage />);
      await warnsOver(id, "Hiring", " ");
      await type(id, "Hiring");
      expect(browserAsks()).toBe(true);
    },
  );

  it("does not warn once the new one is sent, and warns again when it was refused", async () => {
    api.createContainer.mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "p-2" });
    await render(<NewContainerPage />);
    await type("coverage-input-title", "Hiring");
    await type("coverage-textarea-description", "How we hire");
    await click("coverage-btn-submit");
    expect((byId("coverage-input-title") as HTMLInputElement).value).toBe("Hiring");
    expect(hasUnsavedChanges()).toBe(true);

    await click("coverage-btn-submit");
    expect(api.createContainer).toHaveBeenCalledTimes(2);
    expect(hasUnsavedChanges()).toBe(false);
  });
});
