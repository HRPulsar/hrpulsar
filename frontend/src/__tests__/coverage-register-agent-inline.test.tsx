// @vitest-environment jsdom
//
// HRP-1199: "I already use this" asked for the agent's name on every step,
// and typing the same name again was refused - the registry keeps names
// unique. The agents named before are offered now; picking one puts it on
// the step (HRP-1325: with its role when the step's is another), never
// registering a twin and never rewriting its capabilities.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { RegisteredAgent } from "@/lib/api/work";

const listAgents = vi.fn();
const listPacks = vi.fn();
const updateStep = vi.fn();
const registerAgent = vi.fn();
const toastSuccess = vi.fn();
const toastError = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { listAgents, listPacks, updateStep, registerAgent },
}));
vi.mock("sonner", () => ({ toast: { success: toastSuccess, error: toastError } }));
vi.mock("@/hooks/use-cost-confirmation", () => ({ useCostConfirmation: () => ({ cost: null }) }));

const { RegisterAgentInline } = await import("@/components/coverage/register-agent-inline");
const { InProcess } = await import("./coverage-process-harness");

const CHATGPT: RegisteredAgent = {
  id: "a-1",
  name: "ChatGPT",
  pack_id: "pack-extraction",
  pack_code: "extraction",
  primitive_overrides: [
    { code: "P3", mode: "add" },
    { code: "P5", mode: "remove" },
  ],
  effective_primitive_codes: ["P1", "P3"],
};
const CURSOR: RegisteredAgent = {
  id: "a-2",
  name: "Cursor",
  pack_id: "pack-drafting",
  primitive_overrides: [],
  effective_primitive_codes: ["P1", "P5"],
  pack_code: null,
};

let container: HTMLDivElement;
let root: Root;
const onRegistered = vi.fn();
const stepsSaved = vi.fn();

beforeEach(() => {
  for (const fn of [
    listAgents,
    listPacks,
    updateStep,
    registerAgent,
    toastSuccess,
    toastError,
    onRegistered,
    stepsSaved,
  ]) {
    fn.mockReset();
  }
  listAgents.mockResolvedValue({ items: [CHATGPT, CURSOR], total: 2 });
  listPacks.mockResolvedValue([{ id: "pack-extraction" }, { id: "pack-drafting" }]);
  updateStep.mockResolvedValue({ id: "s1" });
  registerAgent.mockResolvedValue({ id: "a-new" });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function open(packManual = false) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <InProcess canEdit canRegisterAgent stepsSaved={stepsSaved}>
          <RegisterAgentInline
            packId="pack-drafting"
            stepIds={["s1"]}
            packManual={packManual}
            testId="use"
            onRegistered={onRegistered}
          />
        </InProcess>
      </NextIntlClientProvider>,
    );
  });
  await act(async () => {
    byId("use")!.click();
  });
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

async function type(value: string) {
  const input = byId("use-input") as HTMLInputElement;
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    setter.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => {
    byId("use-save")!.click();
  });
}

it("opens the form in a window, not inline", async () => {
  await open();

  const dialog = byId("use-dialog")!;
  expect(dialog.textContent).toContain(enMessages.coverage.botUseTitle);
  expect(dialog.contains(byId("use-input"))).toBe(true);
  expect(container.contains(byId("use-input"))).toBe(false);
});

it("asks for the name alone while no bot is named yet", async () => {
  listAgents.mockResolvedValue({ items: [], total: 0 });
  await open();

  expect(byId("use-dialog")!.textContent).toContain(enMessages.coverage.botUseTitle);
  expect(byId("use-dialog")!.textContent).not.toContain(enMessages.coverage.botPickExisting);
  expect(byId("use-known")).toBeNull();
  expect(byId("use-input")).not.toBeNull();
});

it("offers the agents named before and puts the picked one on the step", async () => {
  await open();

  expect(byId("use-known")!.textContent).toContain(enMessages.coverage.botPickExisting);
  expect(byId("use-agent-a-2")!.textContent).toBe("Cursor");
  // A bot of another role says so: it brings that role to the step.
  expect(byId("use-agent-a-1")!.textContent).toBe(`ChatGPT · ${enMessages.reference.agentPack.extraction.label}`);
  await act(async () => {
    byId("use-agent-a-1")!.click();
  });
  // HRP-1331: a role change is asked first.
  // The second press of a double click lands on the question: not an answer.
  await act(async () => {
    byId("use-role-change-confirm")!.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: 2 }));
  });
  expect(updateStep).not.toHaveBeenCalled();
  await act(async () => {
    byId("use-role-change-confirm")!.click();
  });

  // Of another role: it comes with its role, its capabilities stay its own.
  expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-1", manual_pack_id: "pack-extraction" });
  expect(registerAgent).not.toHaveBeenCalled();
  expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.botLinked);
  // The page takes the step as saved, and reads itself again for that alone.
  expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
  expect(onRegistered).not.toHaveBeenCalled();
  expect(byId("use-dialog")).toBeNull();
});

it("puts an agent typed again by name on the step instead of registering a twin", async () => {
  await open();
  await type("  cursor ");

  expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-2" });
  expect(registerAgent).not.toHaveBeenCalled();
  // The page takes the step as saved, and reads itself again for that alone.
  expect(stepsSaved).toHaveBeenCalledExactlyOnceWith([{ id: "s1" }]);
  expect(onRegistered).not.toHaveBeenCalled();
});

it("registers a new name and puts the bot on the step", async () => {
  await open();
  await type("Claude");

  expect(registerAgent).toHaveBeenCalledWith({ name: "Claude", pack_id: "pack-drafting" });
  expect(updateStep).toHaveBeenCalledWith("s1", { manual_agent_id: "a-new" });
  expect(toastSuccess).toHaveBeenCalledWith(enMessages.coverage.botRegistered);
});

it("offers only the named pack's agents where the company named the pack", async () => {
  await open(true);

  expect(byId("use-agent-a-2")).not.toBeNull();
  expect(byId("use-agent-a-1")).toBeNull();
});

it("still takes a new name when the registry cannot be read", async () => {
  listAgents.mockRejectedValue(new Error("403"));
  await open();

  expect(byId("use-known")).toBeNull();
  expect(byId("use-input")).not.toBeNull();
});

it("drops an agent list that comes back after Cancel and a reopen", async () => {
  let first!: (value: { items: RegisteredAgent[]; total: number }) => void;
  listAgents
    .mockImplementationOnce(() => new Promise((resolve) => (first = resolve)))
    .mockResolvedValueOnce({ items: [CURSOR], total: 1 });

  await open();
  const cancel = [...document.querySelectorAll("button")].find(
    (b) => b.textContent === enMessages.coverage.cancel,
  )!;
  await act(async () => {
    cancel.click();
  });
  await act(async () => {
    byId("use")!.click();
  });
  await act(async () => {
    first({ items: [CHATGPT], total: 1 });
  });

  expect(byId("use-agent-a-2")).not.toBeNull();
  expect(byId("use-agent-a-1")).toBeNull();
});
