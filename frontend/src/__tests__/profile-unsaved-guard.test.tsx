// @vitest-environment jsdom
//
// HRP-1357 — the profile page guards a typed new password (a language
// change remounts the page), but not the current-password field: password
// managers autofill it without the user typing anything.

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { put } = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock("@/lib/api", () => ({ api: { put, post: vi.fn(), upload: vi.fn(), delete: vi.fn() } }));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({
    user: {
      id: "u-1",
      tenant_id: "t-1",
      email: "ada@example.com",
      first_name: "Ada",
      last_name: "Lovelace",
      language: null,
      tenant_default_locale: null,
      avatar_url: null,
      created_at: "2026-01-01T00:00:00Z",
      roles: ["admin"],
    },
    // Could not read the account: `user` stays the one before the save.
    refresh: async () => false,
  }),
}));
vi.mock("next-intl", () => ({
  useTranslations: () => (key: string) => key,
  useLocale: () => "en",
}));

const { default: ProfilePage } = await import("@/app/(dashboard)/settings/profile/page");
const { hasUnsavedChanges } = await import("@/hooks/use-unsaved-changes-guard");

let container: HTMLDivElement;
let root: Root;

function type(testId: string, value: string) {
  const input = container.querySelector<HTMLInputElement>(`[data-testid="${testId}"]`)!;
  const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  act(() => {
    setValue.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root.render(<ProfilePage />));
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("profile page unsaved-changes guard", () => {
  it("stays off on a clean page and with only the current password filled", () => {
    expect(hasUnsavedChanges()).toBe(false);
    type("settings-password-input-current", "autofilled-secret");
    expect(hasUnsavedChanges()).toBe(false);
  });

  it("turns on once a new password is typed", () => {
    type("settings-password-input-new", "new-secret-1");
    expect(hasUnsavedChanges()).toBe(true);
  });

  // HRP-1363
  it.each([
    ["off once the profile is saved, the account read again or not", () => put.mockResolvedValue({}), false],
    ["on when the save failed", () => put.mockRejectedValue(new Error("down")), true],
  ])("is %s", async (_name, answer, unsaved) => {
    answer();
    type("settings-profile-input-firstname", "Augusta");
    expect(hasUnsavedChanges()).toBe(true);
    await act(async () =>
      container.querySelector<HTMLElement>('[data-testid="settings-profile-btn-save"]')!.click(),
    );
    expect(put).toHaveBeenCalled();
    expect(hasUnsavedChanges()).toBe(unsaved);
    type("settings-profile-input-firstname", "Ada B");
    expect(hasUnsavedChanges()).toBe(true);
  });
});
