// @vitest-environment jsdom
//
// HRP-1357 — the profile page guards a typed new password (a language
// change remounts the page), but not the current-password field: password
// managers autofill it without the user typing anything.

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ api: { put: vi.fn(), post: vi.fn(), upload: vi.fn(), delete: vi.fn() } }));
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
    refresh: vi.fn(),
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
});
