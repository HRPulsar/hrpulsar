// @vitest-environment jsdom
//
// HRP-1228: Edit, Access, Archive and Delete of a process or a project sit
// behind one kebab, the same on its page and on its row of the list. What
// each item does is the button's old job; who sees which is in the list
// page's test. HRP-1286: an archived one is restored from the same kebab.

import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { toast } from "sonner";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { WorkContainer } from "@/lib/api/work";

const updateContainer = vi.fn();
const deleteContainer = vi.fn();

vi.mock("@/lib/api/work", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/work")>()),
  workApi: { updateContainer, deleteContainer },
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
// The access dialog reads the server by itself; here it only has to open.
vi.mock("@/components/coverage/access-dialog", () => ({
  AccessDialog: () => <div data-testid="access-dialog-stub" />,
}));

const { ContainerActions } = await import("@/components/coverage/container-actions");

const CONTAINER = {
  id: "p-1",
  type: "process",
  title: "Client onboarding",
  description: "We onboard a client.",
  goal: null,
  status: "active",
  my_access: "manage",
} as WorkContainer;

const onChanged = vi.fn();
const onDeleted = vi.fn();

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  updateContainer.mockReset();
  deleteContainer.mockReset().mockResolvedValue(undefined);
  onChanged.mockReset();
  onDeleted.mockReset();
  vi.mocked(toast.success).mockReset();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

async function render(disabled = false, shown: WorkContainer = CONTAINER) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ContainerActions
          container={shown}
          testIdPrefix="coverage-btn"
          disabled={disabled}
          onChanged={onChanged}
          onDeleted={onDeleted}
        />
      </NextIntlClientProvider>,
    );
  });
}

/** Open the kebab and press one of its items. */
async function pick(item: string) {
  await act(async () => byId("coverage-btn-actions")!.click());
  await act(async () => byId(`coverage-btn-${item}`)!.click());
}

it("saves an edit and hands the saved container on", async () => {
  const saved = { ...CONTAINER, title: "Client onboarding" };
  updateContainer.mockResolvedValue(saved);
  await render();

  await pick("edit");
  expect(byId("coverage-modal-edit")).not.toBeNull();
  await act(async () => byId("coverage-btn-edit-save")!.click());

  expect(updateContainer).toHaveBeenCalledExactlyOnceWith("p-1", {
    title: "Client onboarding",
    description: "We onboard a client.",
    goal: null,
  });
  expect(onChanged).toHaveBeenCalledExactlyOnceWith(saved);
  expect(byId("coverage-modal-edit")).toBeNull();
});

it("archives at once and hands the archived container on", async () => {
  const archived = { ...CONTAINER, status: "archived" };
  updateContainer.mockResolvedValue(archived);
  await render();

  await pick("archive");

  expect(updateContainer).toHaveBeenCalledExactlyOnceWith("p-1", { status: "archived" });
  expect(onChanged).toHaveBeenCalledExactlyOnceWith(archived);
});

it("deletes only after the confirm", async () => {
  await render();

  await pick("delete");
  expect(deleteContainer).not.toHaveBeenCalled();
  await act(async () => byId("coverage-btn-delete-confirm")!.click());

  expect(deleteContainer).toHaveBeenCalledExactlyOnceWith("p-1");
  expect(onDeleted).toHaveBeenCalledOnce();
});

// The keys of `bot_skills` are SET NULL: a text a person counts as deleted
// would still be read in the library, over the API and MCP.
it("says before the delete that the instructions stay in Bot skills, in every language", () => {
  const dir = join(__dirname, "../../messages");
  for (const file of readdirSync(dir)) {
    const { coverage, botSkills } = JSON.parse(readFileSync(join(dir, file), "utf8"));
    expect(coverage.deleteContainerConfirm, file).toContain(botSkills.title);
  }
});

it("opens the access dialog", async () => {
  await render();
  await pick("access");
  expect(byId("access-dialog-stub")).not.toBeNull();
});

it("keeps Archive and Delete off while the page is busy with the process", async () => {
  await render(true);
  await act(async () => byId("coverage-btn-actions")!.click());

  expect(byId("coverage-btn-archive")!.hasAttribute("data-disabled")).toBe(true);
  expect(byId("coverage-btn-delete")!.hasAttribute("data-disabled")).toBe(true);
  expect(byId("coverage-btn-edit")!.hasAttribute("data-disabled")).toBe(false);
});

// HRP-1286: the archive is read-only, and its kebab says so - Access, Restore
// and Delete, nothing that edits.
const ARCHIVED = { ...CONTAINER, status: "archived" } as WorkContainer;

it("offers an archived process Access, Restore and Delete only", async () => {
  await render(false, ARCHIVED);
  await act(async () => byId("coverage-btn-actions")!.click());

  const shown = ["regenerate", "edit", "access", "archive", "restore", "delete"].filter((name) =>
    byId(`coverage-btn-${name}`),
  );
  expect(shown).toEqual(["access", "restore", "delete"]);
  expect(byId("coverage-btn-restore")!.textContent).toBe(enMessages.coverage.restoreContainer);
});

it("keeps Restore with those who archive: an owner without the section's role has none", async () => {
  await render(false, { ...ARCHIVED, my_access: "edit" });
  await act(async () => byId("coverage-btn-actions")!.click());

  expect(byId("coverage-btn-access")).not.toBeNull();
  expect(byId("coverage-btn-restore")).toBeNull();
});

it.each([
  ["process", enMessages.coverage.restoredProcess],
  ["initiative", enMessages.coverage.restoredProject],
] as const)("restores a %s, says so and hands on the status it came back to", async (type, said) => {
  // The server answers with the status before the archive, not with the
  // `draft` that asked for it.
  const restored = { ...ARCHIVED, type, status: "active" } as WorkContainer;
  updateContainer.mockResolvedValue(restored);
  await render(false, { ...ARCHIVED, type });

  await pick("restore");

  expect(updateContainer).toHaveBeenCalledExactlyOnceWith("p-1", { status: "draft" });
  expect(toast.success).toHaveBeenCalledExactlyOnceWith(said);
  expect(onChanged).toHaveBeenCalledExactlyOnceWith(restored);
});

it("says nothing was restored when the server refuses", async () => {
  updateContainer.mockRejectedValue(new Error("Only the owner of this process, an admin or HR can change it"));
  await render(false, ARCHIVED);

  await pick("restore");

  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith("Only the owner of this process, an admin or HR can change it");
  expect(onChanged).not.toHaveBeenCalled();
});
