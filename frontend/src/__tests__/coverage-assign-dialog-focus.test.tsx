// @vitest-environment jsdom
//
// HRP-1255 (7): "Who does this step?" and "Who checks and signs this step?"
// open with the window focused, not the search box - a focused field dropped
// the browser's list of saved emails over the people. The focus stays inside
// the dialog, and Tab reaches the field first; the field itself asks the
// browser for no saved values, so a click into it does not bring the list back.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: {
    stepPeople: vi.fn().mockResolvedValue([]),
    listPeople: vi.fn().mockResolvedValue([]),
    updateStep: vi.fn(),
  },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const { AssignPersonDialog } = await import("@/components/coverage/assign-person-dialog");
const { InProcess } = await import("./coverage-process-harness");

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

it.each(["executor_employee_ids", "accountable_employee_id"] as const)(
  "opens %s with the window focused, the search box next in line",
  async (field) => {
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale="en" messages={enMessages}>
          <InProcess canEdit>
            <AssignPersonDialog containerId="c-1" stepId="s-1" field={field} currentIds={[]} onClose={() => {}} />
          </InProcess>
        </NextIntlClientProvider>,
      );
    });
    const dialog = document.querySelector<HTMLElement>('[data-testid="coverage-modal-assign"]')!;
    const search = document.querySelector<HTMLElement>('[data-testid="coverage-modal-assign-search"]')!;

    await vi.waitFor(() => expect(document.activeElement).toBe(dialog));
    expect(document.activeElement).not.toBe(search);
    // The first thing Tab reaches inside the window is the search box.
    expect(dialog.querySelector("input, button, [tabindex]:not([tabindex='-1'])")).toBe(search);
    expect(search.getAttribute("autocomplete")).toBe("off");
  },
);
