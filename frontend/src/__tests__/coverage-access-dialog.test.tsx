// @vitest-environment jsdom
//
// 2.0.0 review §3 — the access dialog of a process: the owner picker and
// the rule picker shared one search box and one unfiltered list, and a
// person with no name on record produced a chip with nothing in it.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { ContainerAccess, ProcessPerson } from "@/lib/api/work";

const getAccess = vi.fn();
const listPeople = vi.fn();
const setAccess = vi.fn();
const onClose = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { getAccess, listPeople, setAccess, updateContainer: vi.fn() },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { AccessDialog } = await import("@/components/coverage/access-dialog");
const { toast } = await import("sonner");

const ACCESS: ContainerAccess = {
  visibility: "restricted",
  owner: { user_id: "u-1", name: "Alice Adams", position_title: "Head of Finance", status: "active", active: true, employee_id: null },
  // A person the directory has no name for: the chip must still say who.
  rules: [{ role_code: null, position_id: null, employee_id: "e-2", label: "" }],
  history: [],
};

const PEOPLE: ProcessPerson[] = [
  {
    employee_id: "e-1",
    user_id: "u-1",
    name: "Alice Adams",
    email: "alice@example.com",
    position_title: "Head of Finance",
    assignable: true,
  },
  {
    employee_id: "e-2",
    user_id: "u-2",
    name: "",
    email: "bob@example.com",
    position_title: null,
    // Gone from the company: cannot be handed a process.
    assignable: false,
  },
];

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  getAccess.mockReset().mockResolvedValue(ACCESS);
  listPeople.mockReset().mockResolvedValue(PEOPLE);
  setAccess.mockReset().mockResolvedValue(ACCESS);
  onClose.mockReset();
  vi.mocked(toast.success).mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <AccessDialog
          containerId="c-1"
          canChangeOwner
          onClose={onClose}
          onOwnerChanged={() => {}}
        />
      </NextIntlClientProvider>,
    );
  });
}

function byTestId(testId: string): HTMLElement {
  const el = document.querySelector(`[data-testid="${testId}"]`) as HTMLElement;
  expect(el, testId).toBeTruthy();
  return el;
}

async function click(testId: string) {
  const el = byTestId(testId);
  await act(async () => {
    el.click();
  });
}

async function type(el: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

it("offers only people at work as the next owner", async () => {
  await render();
  await click("coverage-access-btn-owner");

  // Bob has left the company: he is in the directory, not in this list.
  const list = byTestId("coverage-access-owner-list").textContent ?? "";
  expect(list).toContain("Alice Adams");
  expect(list).not.toContain("bob@example.com");
});

it("shows the owner like any employee - name, position, status chip (HRP-810 REDO)", async () => {
  getAccess.mockResolvedValue({ ...ACCESS, owner: { ...ACCESS.owner!, status: "on_leave" } });
  await render();

  expect(byTestId("coverage-access-owner-summary-name").textContent).toBe("Alice Adams");
  expect(byTestId("coverage-access-owner-summary-position").textContent).toBe("Head of Finance");
  expect(byTestId("coverage-access-owner-summary-status").textContent).toBe(
    enMessages.employees.statusOnLeave,
  );
});

it("names a rule with no name by the person behind it", async () => {
  await render();

  expect(byTestId("coverage-access-rule-employee-e-2").textContent).toContain("e-2");
});

it("filters the owner list by its own search box", async () => {
  await render();
  await click("coverage-access-btn-owner");
  await type(byTestId("coverage-access-owner-search") as HTMLInputElement, "nobody");

  expect(byTestId("coverage-access-owner-list").textContent).not.toContain("Alice Adams");

  await type(byTestId("coverage-access-owner-search") as HTMLInputElement, "alice");

  expect(byTestId("coverage-access-owner-list").textContent).toContain("Alice Adams");
  // The rule picker's own box is a second state (`ruleSearch`); its list
  // sits behind a base-ui select that jsdom cannot open, so the separation
  // is not asserted here.
});

it("closes after saving the access, with the success toast (HRP-810 REDO)", async () => {
  await render();
  await click("coverage-access-visibility-company");
  await click("coverage-access-btn-save");

  expect(setAccess).toHaveBeenCalledWith("c-1", expect.objectContaining({ visibility: "company" }));
  expect(toast.success).toHaveBeenCalledWith(enMessages.coverage.accessSaved);
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("stays open when saving fails", async () => {
  setAccess.mockRejectedValue(new Error("nope"));
  await render();
  await click("coverage-access-btn-save");

  expect(toast.success).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
  expect((byTestId("coverage-access-btn-save") as HTMLButtonElement).disabled).toBe(false);
});

it("tells that the bot skills made here keep their own access, unless the whole company is let in (HRP-1363)", async () => {
  const note = () => document.querySelector('[data-testid="coverage-access-note-bot-skills"]')?.textContent;
  await render();
  expect(note()).toBe(enMessages.coverage.accessBotSkillsNote);

  await click("coverage-access-visibility-company");
  expect(note()).toBeUndefined();
  await click("coverage-access-visibility-restricted");
  expect(note()).toBe(enMessages.coverage.accessBotSkillsNote);
});
