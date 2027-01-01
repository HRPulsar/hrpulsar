// @vitest-environment jsdom
//
// HRP-1361: the list of the team's bot skills - the server searches, filters
// and counts; the page shows what it said - and the upload dialog.

import { NextIntlClientProvider } from "next-intl";
import { act, createContext, useContext } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { BotSkill, BotSkillList, BotSkillUpload } from "@/lib/api/bot-skills";

const { api, push, toast } = vi.hoisted(() => ({
  api: { get: vi.fn(), postForm: vi.fn(), fetchBlob: vi.fn() },
  push: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn() },
}));
let sections: Record<string, string> = {};
let roles: string[] = [];

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user: { id: "u-1", roles, sections }, loading: false }),
}));
// The popup of the real select needs a layout engine; a native one asks the
// page the same thing.
vi.mock("@/components/ui/select", () => {
  type Props = {
    value: string;
    items: { value: string; label: string }[];
    onValueChange: (value: string) => void;
    children: React.ReactNode;
  };
  const Ctx = createContext<Props | null>(null);
  return {
    Select: (props: Props) => <Ctx value={props}>{props.children}</Ctx>,
    SelectTrigger: (props: { "data-testid": string }) => {
      const { value, items, onValueChange } = useContext(Ctx)!;
      return (
        <select
          data-testid={props["data-testid"]}
          value={value}
          onChange={(e) => onValueChange(e.target.value)}
        >
          {items.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      );
    },
    SelectValue: () => null,
    SelectContent: () => null,
    SelectItem: () => null,
  };
});

const { ApiError } = await import("@/lib/api");
const { default: BotSkillsPage } = await import("@/app/(dashboard)/bot-skills/page");

const SKILL: BotSkill = {
  id: "s-1",
  name: "check-counterparty",
  title: "Check the counterparty",
  source: "coverage",
  process_id: "p-1",
  process_title: "Tender",
  step_id: "st-1",
  step_title: "Check the counterparty",
  step_position: 2,
  current_version: 4,
  current_version_at: "2026-01-15T12:00:00Z",
  owner: null,
  visibility: "company",
  my_access: "read",
};

const page = (items: BotSkill[], total = items.length): BotSkillList => ({ items, total });

/** What the page asked `/api/bot-skills` for, call by call. */
const asked = () =>
  api.get.mock.calls
    .map(([path]) => path as string)
    .filter((path) => path.startsWith("/bot-skills?"))
    .map((path) => Object.fromEntries(new URLSearchParams(path.split("?")[1])));

let answers: (params: Record<string, string>) => Promise<BotSkillList>;
let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  // jsdom has none; the dialog's error block scrolls itself into view.
  Element.prototype.scrollIntoView = vi.fn();
  roles = ["admin"];
  sections = { "bot-skills": "manage", coverage: "manage" };
  answers = async () => page([SKILL]);
  api.get.mockImplementation((path: string) =>
    path.startsWith("/work/containers")
      ? Promise.resolve({ items: [{ id: "p-1", title: "Tender" }], total: 1 })
      : answers(Object.fromEntries(new URLSearchParams(path.split("?")[1]))),
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
  vi.resetAllMocks();
});

async function render() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <BotSkillsPage />
      </NextIntlClientProvider>,
    );
  });
}

// The dialog renders into a portal, so the whole document is searched.
const byTestId = <T extends HTMLElement>(id: string) =>
  document.querySelector<T>(`[data-testid="${id}"]`);
const click = (id: string) => act(async () => byTestId(id)!.click());
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

async function set(id: string, value: string) {
  const el = byTestId<HTMLInputElement | HTMLSelectElement>(id)!;
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement : HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("bot skills list (HRP-1361)", () => {
  it("offers both doors while there is no skill at all", async () => {
    answers = async () => page([]);
    await render();
    expect(byTestId("bot-skills-empty")!.textContent).toContain("No skills yet");
    expect(byTestId("bot-skills-empty-link-coverage")!.getAttribute("href")).toBe("/coverage");
    expect(byTestId("bot-skills-input-search"), "nothing to search in").toBeNull();
    await click("bot-skills-empty-btn-upload");
    expect(byTestId("bot-skills-upload-dialog")).not.toBeNull();
  });

  it("shows the same empty view, Upload included, to who lost the last skill after sign-in", async () => {
    roles = ["employee"];
    sections = { "bot-skills": "view", coverage: "view" };
    answers = async () => page([]);
    await render();
    expect(byTestId("bot-skills-empty")).not.toBeNull();
    expect(byTestId("bot-skills-empty-link-coverage")).not.toBeNull();
    expect(byTestId("bot-skills-empty-btn-upload")).not.toBeNull();
    expect(byTestId("bot-skills-btn-upload")).not.toBeNull();
  });

  it("has no door, no filter and no link into a closed Coverage", async () => {
    sections = { "bot-skills": "view" };
    await render();
    const cell = byTestId("bot-skills-row-s-1-process")!;
    expect(cell.textContent).toBe("Tender · step 2");
    expect(cell.querySelector("a")).toBeNull();
    expect(byTestId("bot-skills-select-process")).toBeNull();
    expect(byTestId("bot-skills-select-source")).not.toBeNull();
    expect(api.get.mock.calls.some(([path]) => path.startsWith("/work/"))).toBe(false);

    answers = async (p) => page(p.source ? [SKILL] : []);
    await set("bot-skills-select-source", "upload");
    await click("bot-skills-btn-clear-filters");
    expect(byTestId("bot-skills-empty")).not.toBeNull();
    expect(byTestId("bot-skills-empty-link-coverage")).toBeNull();
  });

  it("shows a row with its process, step, version and date", async () => {
    await render();
    const headers = [...document.querySelectorAll("th")].map((th) => th.textContent);
    expect(headers).toEqual(["Skill", "Source", "Process / step", "Version", "Updated", "Actions"]);
    const row = byTestId("bot-skills-row-s-1")!;
    for (const text of ["Check the counterparty", "check-counterparty", "Coverage", "4", "2026-01-15"]) {
      expect(row.textContent).toContain(text);
    }
    const cell = byTestId("bot-skills-row-s-1-process")!;
    expect(cell.textContent).toBe("Tender · step 2");
    expect(cell.querySelector("a")!.getAttribute("href")).toBe("/coverage/p-1");
    expect(byTestId("bot-skills-count")!.textContent).toBe("1 skill");
  });

  it("shows a dash without a process and the process alone without a step", async () => {
    const none = { process_id: null, process_title: null, step_id: null, step_title: null, step_position: null };
    answers = async () =>
      page([
        { ...SKILL, ...none, source: "upload" },
        { ...SKILL, id: "s-2", step_id: null, step_title: null, step_position: null },
      ]);
    await render();
    expect(byTestId("bot-skills-row-s-1-process")!.textContent).toBe("—");
    expect(byTestId("bot-skills-row-s-1")!.textContent).toContain("Upload");
    expect(byTestId("bot-skills-row-s-2-process")!.textContent).toBe("Tender");
  });

  it("opens the card by a click on the row, by the title's link and by Open", async () => {
    await render();
    const row = byTestId("bot-skills-row-s-1")!;
    expect(row.querySelector("a")!.getAttribute("href")).toBe("/bot-skills/s-1");
    expect(byTestId("bot-skills-row-s-1-btn-open")!.getAttribute("href")).toBe("/bot-skills/s-1");
    await act(async () => row.querySelectorAll("td")[3].click());
    expect(push).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1");
  });

  it("downloads from the row without opening the card", async () => {
    api.fetchBlob.mockResolvedValue(new Blob(["x"]));
    URL.createObjectURL = vi.fn(() => "blob:skill");
    URL.revokeObjectURL = vi.fn();
    let name = "";
    const save = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        name = this.download;
      });
    await render();
    await click("bot-skills-row-s-1-btn-download");
    save.mockRestore();
    expect(api.fetchBlob).toHaveBeenCalledWith("/bot-skills/s-1/skill.md");
    expect(name).toBe("SKILL.md");
    expect(push).not.toHaveBeenCalled();
  });

  it("asks the server for the filters, says nothing matched and clears them", async () => {
    answers = async (p) => page(p.source ? [] : [SKILL]);
    await render();
    await set("bot-skills-select-process", "p-1");
    await set("bot-skills-select-source", "upload");
    expect(asked().at(-1)).toEqual({ skip: "0", limit: "50", source: "upload", process_id: "p-1" });
    expect(byTestId("bot-skills-empty-filtered")).not.toBeNull();
    expect(byTestId("bot-skills-empty"), "not the first-skill view").toBeNull();
    expect(byTestId("bot-skills-count")!.textContent).toBe("0 skills");

    await click("bot-skills-btn-clear-filters");
    expect(asked().at(-1)).toEqual({ skip: "0", limit: "50" });
    expect(byTestId("bot-skills-table")).not.toBeNull();
    expect(byTestId("bot-skills-btn-clear-filters")).toBeNull();
  });

  it("keeps what the server found, however little it looks like the search", async () => {
    await render();
    await set("bot-skills-input-search", "nothing like the row");
    await wait(300);
    expect(asked().at(-1)!.q).toBe("nothing like the row");
    expect(byTestId("bot-skills-row-s-1")).not.toBeNull();
  });

  it("waits for a pause in the typing", async () => {
    await render();
    for (const text of ["t", "te", "ten "]) {
      await set("bot-skills-input-search", text);
      await wait(200);
    }
    expect(asked()).toHaveLength(1);
    await wait(100);
    expect(asked()).toHaveLength(2);
    expect(asked()[1].q).toBe("ten");
  });

  it("does not let a late answer replace a newer one", async () => {
    const slow = deferred<BotSkillList>();
    answers = (p) =>
      p.q === "old"
        ? slow.promise
        : Promise.resolve(page([{ ...SKILL, id: p.q === "new" ? "s-new" : "s-1" }]));
    await render();
    await set("bot-skills-input-search", "old");
    await wait(300);
    await set("bot-skills-input-search", "new");
    await wait(300);
    expect(byTestId("bot-skills-row-s-new")).not.toBeNull();
    await act(async () => slow.resolve(page([{ ...SKILL, id: "s-old" }])));
    expect(byTestId("bot-skills-row-s-old")).toBeNull();
    expect(byTestId("bot-skills-row-s-new")).not.toBeNull();
  });

  it("offers a retry when the list did not load", async () => {
    answers = () => Promise.reject(new Error("boom"));
    await render();
    expect(byTestId("bot-skills-load-failed")).not.toBeNull();
    expect(byTestId("bot-skills-empty")).toBeNull();
    answers = async () => page([SKILL]);
    await click("bot-skills-load-retry");
    expect(byTestId("bot-skills-load-failed")).toBeNull();
    expect(byTestId("bot-skills-table")).not.toBeNull();
  });

  it("shows more past the first page, and the count is the server's total", async () => {
    const first = Array.from({ length: 50 }, (_, i) => ({ ...SKILL, id: `s-${i}` }));
    // The last row of the first page was pushed down by a skill changed
    // meanwhile: it comes again and is shown once.
    answers = async (p) =>
      p.skip === "0" ? page(first, 52) : page([first[49], { ...SKILL, id: "s-50" }], 52);
    await render();
    expect(byTestId("bot-skills-count")!.textContent).toBe("52 skills");
    await click("bot-skills-btn-more");
    expect(asked().at(-1)!.skip).toBe("50");
    expect(document.querySelectorAll('tr[data-testid^="bot-skills-row-"]')).toHaveLength(51);
    expect(byTestId("bot-skills-btn-more"), "the server has no more rows").toBeNull();
  });

  it("keeps the rows when the next page did not load", async () => {
    answers = (p) =>
      p.skip === "0" ? Promise.resolve(page([SKILL], 60)) : Promise.reject(new ApiError(500, "boom"));
    await render();
    await click("bot-skills-btn-more");
    expect(toast.error).toHaveBeenCalledWith("boom");
    expect(byTestId("bot-skills-table")).not.toBeNull();
    expect(byTestId<HTMLButtonElement>("bot-skills-btn-more")!.disabled).toBe(false);
  });

  it("drops a further page that comes after the filter changed", async () => {
    const slow = deferred<BotSkillList>();
    answers = (p) =>
      p.skip !== "0" ? slow.promise : Promise.resolve(page([SKILL], p.source ? 1 : 60));
    await render();
    await click("bot-skills-btn-more");
    await set("bot-skills-select-source", "coverage");
    await act(async () => slow.resolve(page([{ ...SKILL, id: "s-late" }], 60)));
    expect(byTestId("bot-skills-row-s-late")).toBeNull();
    expect(byTestId("bot-skills-count")!.textContent).toBe("1 skill");
  });

  it("offers no further page of the old rows while a new filter waits for its answer", async () => {
    const slow = deferred<BotSkillList>();
    answers = (p) =>
      p.source && p.skip === "0"
        ? slow.promise
        : Promise.resolve(page([{ ...SKILL, id: `s-${p.source ?? "all"}-${p.skip}` }], 120));
    await render();
    await set("bot-skills-select-source", "upload");
    expect(byTestId("bot-skills-row-s-all-0"), "the old rows stay till the answer").not.toBeNull();
    expect(byTestId<HTMLButtonElement>("bot-skills-btn-more")!.disabled).toBe(true);
    await click("bot-skills-btn-more");
    expect(asked().at(-1)!.skip).toBe("0");
    await act(async () => slow.resolve(page([{ ...SKILL, id: "s-upload-0" }], 60)));
    const rows = [...document.querySelectorAll("tr[data-testid]")].map((r) => r.getAttribute("data-testid"));
    expect(rows).toEqual(["bot-skills-row-s-upload-0"]);
    expect(byTestId<HTMLButtonElement>("bot-skills-btn-more")!.disabled).toBe(false);
  });

  it("does not show the browser's own text when the connection fails", async () => {
    const offline = new TypeError("Failed to fetch");
    answers = (p) => (p.skip === "0" ? Promise.resolve(page([SKILL], 60)) : Promise.reject(offline));
    api.fetchBlob.mockRejectedValue(offline);
    await render();
    await click("bot-skills-btn-more");
    await click("bot-skills-row-s-1-btn-download");
    expect(toast.error.mock.calls).toEqual([["Could not load data."], ["Could not load data."]]);
  });

  it("says that nothing loaded when a proxy answers with no reason", async () => {
    const bare = new ApiError(502, "");
    answers = (p) => (p.skip === "0" ? Promise.resolve(page([SKILL], 60)) : Promise.reject(bare));
    api.fetchBlob.mockRejectedValue(bare);
    await render();
    await click("bot-skills-btn-more");
    await click("bot-skills-row-s-1-btn-download");
    expect(toast.error.mock.calls).toEqual([["Could not load data."], ["Could not load data."]]);
  });

  it("has no process filter while there is no process to choose", async () => {
    api.get.mockImplementation((path: string) =>
      Promise.resolve(path.startsWith("/work/containers") ? { items: [], total: 0 } : page([SKILL])),
    );
    await render();
    expect(byTestId("bot-skills-select-source")).not.toBeNull();
    expect(byTestId("bot-skills-select-process")).toBeNull();
  });

  it("keeps the retry inactive until its answer", async () => {
    answers = () => Promise.reject(new Error("boom"));
    await render();
    const slow = deferred<BotSkillList>();
    answers = () => slow.promise;
    await click("bot-skills-load-retry");
    const retry = byTestId<HTMLButtonElement>("bot-skills-load-retry")!;
    expect(retry.disabled).toBe(true);
    await act(async () => slow.reject(new Error("boom")));
    expect(retry.disabled).toBe(false);
  });
});

describe("upload skill (HRP-1361)", () => {
  const FILE = new File(["---\nname: x\n---"], "SKILL.md");
  const UPLOADED: BotSkillUpload = { ...SKILL, id: "s-9", created: true, version: 1, ignored_files: 0 };

  async function choose() {
    await render();
    await click("bot-skills-btn-upload");
    const input = byTestId<HTMLInputElement>("bot-skills-upload-input")!;
    expect(input.accept).toBe(".md,.zip");
    expect(input.multiple).toBe(false);
    Object.defineProperty(input, "files", { value: [FILE], configurable: true });
    await act(async () => input.dispatchEvent(new Event("change", { bubbles: true })));
  }

  it("sends the file and opens the skill", async () => {
    api.postForm.mockResolvedValue(UPLOADED);
    await choose();
    expect(byTestId("bot-skills-upload-file")!.textContent).toBe("SKILL.md");
    await click("bot-skills-upload-btn-submit");
    const [path, form] = api.postForm.mock.calls[0] as [string, FormData];
    expect(path).toBe("/bot-skills/upload");
    expect((form.get("file") as File).name).toBe("SKILL.md");
    expect(form.has("skill_id")).toBe(false);
    expect(toast.success).toHaveBeenCalledWith("Skill “Check the counterparty” added", undefined);
    expect(push).toHaveBeenCalledWith("/bot-skills/s-9");
  });

  it("names the version when the skill was there already", async () => {
    api.postForm.mockResolvedValue({ ...UPLOADED, created: false, version: 5 });
    await choose();
    await click("bot-skills-upload-btn-submit");
    expect(toast.success).toHaveBeenCalledWith(
      "Version 5 of “Check the counterparty” uploaded",
      undefined,
    );
  });

  it("says how many files of the archive were left out", async () => {
    api.postForm.mockResolvedValue({ ...UPLOADED, ignored_files: 3 });
    await choose();
    await click("bot-skills-upload-btn-submit");
    expect(toast.success).toHaveBeenCalledWith(expect.any(String), {
      description: "Only SKILL.md was taken from the archive. 3 other files were not saved.",
    });
  });

  it("keeps the dialog open with the server's reason, and takes another try", async () => {
    api.postForm.mockRejectedValueOnce(new ApiError(422, "File has no YAML field name"));
    await choose();
    await click("bot-skills-upload-btn-submit");
    expect(byTestId("bot-skills-upload-error")!.textContent).toBe("File has no YAML field name");
    expect(push).not.toHaveBeenCalled();
    api.postForm.mockResolvedValueOnce(UPLOADED);
    await click("bot-skills-upload-btn-submit");
    expect(push).toHaveBeenCalledWith("/bot-skills/s-9");
  });

  it.each([
    ["it did not leave the browser", new TypeError("Failed to fetch")],
    ["a proxy answered with no reason", new ApiError(502, "")],
  ])("asks to choose the file again when %s", async (_, err) => {
    api.postForm.mockRejectedValueOnce(err);
    await choose();
    await click("bot-skills-upload-btn-submit");
    expect(byTestId("bot-skills-upload-error")!.textContent).toBe(
      "Could not upload the file. Check the connection or choose the file again.",
    );
  });

  it("sends one request however often the button is clicked", async () => {
    const slow = deferred<BotSkillUpload>();
    api.postForm.mockReturnValue(slow.promise);
    await choose();
    const button = byTestId<HTMLButtonElement>("bot-skills-upload-btn-submit")!;
    await act(async () => {
      button.click();
      button.click();
    });
    expect(button.disabled).toBe(true);
    expect(button.textContent).toBe("Uploading...");
    expect(api.postForm).toHaveBeenCalledTimes(1);
    await act(async () => slow.resolve(UPLOADED));
  });
});
