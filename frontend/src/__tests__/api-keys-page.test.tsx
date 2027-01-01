// @vitest-environment jsdom
//
// HRP-1364: Admin → API keys. Every row of the card's table of states has a
// test here; the sidebar entry is in sidebar-role-gating.test.tsx.

import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { ApiKey, ApiKeyList } from "@/lib/api/api-keys";

const { api, replace, toast } = vi.hoisted(() => ({
  api: { get: vi.fn(), post: vi.fn() },
  replace: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn() },
}));
let roles: string[] = [];

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user: { id: "u-1", roles, sections: {} }, loading: false }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { ApiError } = await import("@/lib/api");
const { hasUnsavedChanges } = await import("@/hooks/use-unsaved-changes-guard");
const { default: ApiKeysPage } = await import("@/app/(dashboard)/settings/api-keys/page");

const t = enMessages.apiKeys;
const SECRET = "hrps_the-whole-value";
const URL = "https://hr.example.com/api/mcp";
const row = (id: string, over: Partial<ApiKey> = {}): ApiKey => ({
  id,
  name: `Key ${id}`,
  prefix: "hrps_abcde",
  scope: "skills:read",
  is_active: true,
  created_at: "2026-01-15T12:00:00Z",
  last_used_at: null,
  ...over,
});

let list: ApiKeyList;
let container: HTMLDivElement;
let root: Root;

const byId = (testId: string) =>
  document.querySelector<HTMLElement>(`[data-testid="${testId}"]`);

function get(testId: string): HTMLElement {
  const el = byId(testId);
  expect(el, testId).not.toBeNull();
  return el!;
}

/** What a screen reader says of a dialog once it opens. */
const describes = (dialog: HTMLElement) =>
  document.getElementById(dialog.getAttribute("aria-describedby") ?? "")?.textContent;

async function click(testId: string) {
  const el = get(testId);
  await act(async () => el.click());
}

async function type(value: string) {
  const el = get("api-keys-input-name") as HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function render(as = ["admin"]) {
  roles = as;
  await act(async () =>
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ApiKeysPage />
      </NextIntlClientProvider>,
    ),
  );
}

async function createKey(name = "Sales") {
  await click("api-keys-btn-create");
  await type(name);
  await click("api-keys-btn-submit");
}

beforeEach(() => {
  vi.clearAllMocks();
  Element.prototype.scrollIntoView = vi.fn();
  list = { items: [], api_url: "https://hr.example.com/api/v1", mcp_url: URL, visible_skills: 3 };
  api.get.mockImplementation(async () => list);
  api.post.mockImplementation(async (path: string, body?: { name: string }) =>
    path.endsWith("/revoke") ? undefined : { ...row("new", { name: body!.name }), key: SECRET },
  );
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("the table", () => {
  it("is an empty view with Create key while there are no keys", async () => {
    await render();
    expect(api.get).toHaveBeenCalledExactlyOnceWith("/settings/api-keys");
    expect(get("api-keys-empty").textContent).toBe(t.empty);
    expect(byId("api-keys-table")).toBeNull();
    expect(byId("api-keys-btn-create")).not.toBeNull();
    expect(byId("api-keys-nothing-to-read")).toBeNull();
  });

  it("shows a key's name, its beginning, what it opens and its last call", async () => {
    list.items = [row("a", { last_used_at: "2026-01-20T12:00:00Z" }), row("b")];
    await render();
    const text = get("api-keys-row-a").textContent;
    expect(text).toContain("Key a");
    expect(text).toContain("hrps_abcde…");
    expect(text).toContain(t.scopeSkills);
    expect(text).toContain("2026-01-15");
    expect(text).toContain("2026-01-20 ");
    expect(get("api-keys-row-b").textContent).toContain(t.neverUsed);
  });

  it("keeps a revoked key, with the word and without the button", async () => {
    list.items = [row("a", { is_active: false })];
    await render();
    expect(get("api-keys-row-a").textContent).toContain(t.revoked);
    expect(byId("api-keys-btn-revoke-a")).toBeNull();
  });

  it("names an old key's full access and lets revoke it", async () => {
    list.items = [row("a", { scope: "full", prefix: "hrp_abcd" })];
    await render();
    expect(get("api-keys-row-a").textContent).toContain("Full access to the API");
    expect(byId("api-keys-btn-revoke-a")).not.toBeNull();
  });

  it("offers a retry when the keys did not load", async () => {
    api.get.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await render();
    expect(byId("api-keys-empty")).toBeNull();
    await click("api-keys-load-retry");
    expect(byId("api-keys-empty")).not.toBeNull();
  });

  it("says what a key reads, and that a bot's run key is another one", async () => {
    await render();
    expect(get("api-keys-reads").textContent).toContain("only the skills whose access is the whole company");
    expect(get("api-keys-reads").textContent).toContain("on a Coverage step, is a separate one");
  });
});

describe("no skill open to the whole company", () => {
  it.each<[string, ApiKey[], number, boolean]>([
    ["a library key", [row("a")], 0, true],
    ["a library key and a skill to read", [row("a")], 1, false],
    ["a revoked key alone", [row("a", { is_active: false })], 0, false],
    ["a full key alone", [row("a", { scope: "full" })], 0, false],
  ])("with %s", async (_, items, visible_skills, told) => {
    list = { ...list, items, visible_skills };
    await render();
    expect(byId("api-keys-nothing-to-read") !== null).toBe(told);
    if (told) expect(get("api-keys-link-skills").getAttribute("href")).toBe("/bot-skills");
  });

  it("is told right after the first key is made", async () => {
    list.visible_skills = 0;
    await render();
    await createKey();
    await click("api-keys-btn-done");
    expect(get("api-keys-nothing-to-read").textContent).toContain(t.nothingToRead);
  });
});

it("turns away whoever is not an admin, and asks the server nothing", async () => {
  await render(["hr", "manager", "employee"]);
  expect(container.textContent).toBe("");
  expect(api.get).not.toHaveBeenCalled();
  expect(replace).toHaveBeenCalledWith("/dashboard");
  expect(toast.error).toHaveBeenCalledWith(enMessages.common.noPermissionPage, expect.anything());
});

describe("Create key", () => {
  it("is off without a name, and the field is marked as required", async () => {
    await render();
    await click("api-keys-btn-create");
    for (const name of ["", "   "]) {
      await type(name);
      expect(get("api-keys-btn-submit").hasAttribute("disabled")).toBe(true);
    }
    await type("Sales");
    expect(get("api-keys-btn-submit").hasAttribute("disabled")).toBe(false);
    expect(get("api-keys-input-name").hasAttribute("required")).toBe(true);
    // The limit is why a team wants a key of its own.
    expect(get("api-keys-limit").textContent).toBe(t.limit);
  });

  it("makes one key of a double click", async () => {
    await render();
    await click("api-keys-btn-create");
    await type("  Sales ");
    const submit = get("api-keys-btn-submit");
    await act(async () => {
      submit.click();
      submit.click();
    });
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/settings/api-keys", { name: "Sales" });
    expect(document.querySelectorAll('[data-testid^="api-keys-row-"]')).toHaveLength(1);
  });

  it("shows the key once: only Done closes the window, and the key is nowhere then", async () => {
    await render();
    expect(hasUnsavedChanges()).toBe(false);
    await createKey();
    // The browser asks before a reload takes the key.
    expect(hasUnsavedChanges()).toBe(true);
    const dialog = get("api-keys-create-dialog");
    expect(get("api-keys-secret").textContent).toBe(SECRET);
    expect(describes(dialog)).toBe(t.once);
    expect(dialog.querySelector('[data-slot="dialog-close"]')).toBeNull();
    await act(async () => {
      dialog.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      const overlay = document.querySelector<HTMLElement>('[data-slot="dialog-overlay"]')!;
      overlay.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      overlay.click();
    });
    expect(get("api-keys-secret").textContent).toBe(SECRET);

    await click("api-keys-secret-btn-copy");
    expect(navigator.clipboard.writeText).toHaveBeenCalledExactlyOnceWith(SECRET);
    await click("api-keys-btn-done");
    expect(byId("api-keys-create-dialog")).toBeNull();
    expect(hasUnsavedChanges()).toBe(false);
    expect(document.documentElement.outerHTML).not.toContain(SECRET);
    expect(get("api-keys-row-new").textContent).toContain("Sales");
    // Asked for again, the window starts anew.
    await click("api-keys-btn-create");
    expect((get("api-keys-input-name") as HTMLInputElement).value).toBe("");
  });

  it("can still be closed by Esc before there is a key", async () => {
    await render();
    await click("api-keys-btn-create");
    await act(async () => {
      get("api-keys-create-dialog").dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    expect(byId("api-keys-create-dialog")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  it.each([
    [new ApiError(403, "Not enough rights"), "Not enough rights"],
    [new TypeError("Failed to fetch"), t.actionFailed],
  ])("keeps the name when it failed (%s), and can be asked again", async (err, said) => {
    await render();
    api.post.mockRejectedValueOnce(err);
    await createKey();
    expect(get("api-keys-create-error").textContent).toBe(said);
    expect((get("api-keys-input-name") as HTMLInputElement).value).toBe("Sales");
    await click("api-keys-btn-submit");
    expect(get("api-keys-secret").textContent).toBe(SECRET);
  });

  it("leaves the key selected for a copy by hand without the Clipboard API", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    await render();
    await createKey();
    // jsdom has no execCommand: the old way fails too.
    await click("api-keys-secret-btn-copy");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(t.copyFailed);
    expect(window.getSelection()!.toString()).toBe(SECRET);
  });
});

describe("Revoke", () => {
  beforeEach(() => {
    list.items = [row("a"), row("b")];
  });

  it("warns first, then leaves the row without its button", async () => {
    await render();
    await click("api-keys-btn-revoke-a");
    expect(get("confirm-dialog").textContent).toContain("Integrations with this key stop working at once");
    // Names may repeat, the beginning of the value does not.
    expect(get("confirm-dialog-title").textContent).toBe("Revoke the key “Key a” (hrps_abcde…)?");
    expect(api.post).not.toHaveBeenCalled();
    await click("api-keys-btn-revoke-confirm");
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/settings/api-keys/a/revoke");
    expect(byId("confirm-dialog")).toBeNull();
    expect(get("api-keys-row-a").textContent).toContain(t.revoked);
    expect(byId("api-keys-btn-revoke-a")).toBeNull();
    // Its button is gone: a keyboard goes on from the row.
    expect(document.activeElement).toBe(get("api-keys-row-a"));
    expect(byId("api-keys-btn-revoke-b")).not.toBeNull();
  });

  it("gives the focus back to its button when cancelled", async () => {
    await render();
    await click("api-keys-btn-revoke-a");
    await click("confirm-dialog-btn-cancel");
    expect(document.activeElement).toBe(get("api-keys-btn-revoke-a"));
  });

  it("leaves the key as it was when it failed", async () => {
    await render();
    api.post.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await click("api-keys-btn-revoke-a");
    await click("api-keys-btn-revoke-confirm");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(t.actionFailed);
    expect(byId("confirm-dialog")).not.toBeNull();
    expect(byId("api-keys-btn-revoke-a")).not.toBeNull();
  });
});

describe("the MCP block", () => {
  it("has the server's own address and the two snippets, never a real key", async () => {
    await render();
    await createKey();
    await click("api-keys-btn-done");
    expect(get("api-keys-mcp-url").textContent).toBe(URL);
    expect(get("api-keys-mcp-claude").textContent).toBe(
      `claude mcp add --transport http --scope user bot-skills ${URL} --header "Authorization: Bearer YOUR_KEY"`,
    );
    expect(JSON.parse(get("api-keys-mcp-cursor").textContent!)).toEqual({
      mcpServers: { "bot-skills": { url: URL, headers: { Authorization: "Bearer YOUR_KEY" } } },
    });
    // The project's own mcp.json would take the key to git.
    expect(get("api-keys-mcp-cursor-warning").textContent).toBe(t.mcpCursorWarning);
    await click("api-keys-mcp-claude-btn-copy");
    expect(navigator.clipboard.writeText).toHaveBeenCalledExactlyOnceWith(
      get("api-keys-mcp-claude").textContent,
    );
  });

  it("has beside it the address and the header for a system of one's own", async () => {
    await render();
    expect(get("api-keys-rest-url").textContent).toBe("https://hr.example.com/api/v1/skills");
    expect(get("api-keys-rest-header").textContent).toBe("X-API-Key: YOUR_KEY");
    await click("api-keys-rest-url-btn-copy");
    expect(navigator.clipboard.writeText).toHaveBeenCalledExactlyOnceWith(
      "https://hr.example.com/api/v1/skills",
    );
  });

  it("names the placeholder as the snippets do, in every language", () => {
    const dir = join(__dirname, "../../messages");
    for (const file of readdirSync(dir)) {
      const { apiKeys } = JSON.parse(readFileSync(join(dir, file), "utf8"));
      expect(apiKeys.mcpText, file).toContain("YOUR_KEY");
      expect(apiKeys.restText, file).toContain("YOUR_KEY");
      expect(apiKeys.mcpCursor, file).toContain("~/.cursor/mcp.json");
      expect(apiKeys.mcpCursorWarning, file).toMatch(/\bgit\b/i);
      // The number is a setting of the server (`public_api_rate_limit`).
      expect(apiKeys.limit, file).not.toMatch(/\d/);
    }
  });
});
