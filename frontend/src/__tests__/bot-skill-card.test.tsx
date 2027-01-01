// @vitest-environment jsdom
//
// HRP-1361: the page of one bot skill. Every row of the card's table of
// states has a test here; what the server allows is `my_access`.

import { NextIntlClientProvider } from "next-intl";
import { act, createContext, useContext } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type {
  BotSkill,
  BotSkillAccess,
  BotSkillVersion,
  SkillAccessLevel,
} from "@/lib/api/bot-skills";
import { hasUnsavedChanges } from "@/hooks/use-unsaved-changes-guard";

const { api, replace, toast, saved } = vi.hoisted(() => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
    postForm: vi.fn(),
    fetchBlob: vi.fn(),
  },
  replace: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn() },
  saved: vi.fn(),
}));
let roles: string[] = [];

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api,
}));
vi.mock("@/lib/api/bot-skills", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api/bot-skills")>()),
  saveSkillFile: saved,
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "s-1" }),
  useRouter: () => ({ replace }),
}));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({
    user: { id: "u-1", roles, sections: { "bot-skills": "view", coverage: "view" } },
    loading: false,
  }),
}));
// The popup of the real select needs a layout engine: here its options are
// buttons that are always there.
vi.mock("@/components/ui/select", () => {
  type Pick = (value: string) => void;
  type Node = { children: React.ReactNode };
  const Ctx = createContext<Pick>(() => {});
  return {
    Select: ({ onValueChange, children }: Node & { onValueChange: Pick }) => (
      <Ctx value={onValueChange}>{children}</Ctx>
    ),
    SelectTrigger: ({ children }: Node) => <div>{children}</div>,
    SelectValue: () => null,
    SelectContent: ({ children }: Node) => <div>{children}</div>,
    SelectItem: function Item({ value, ...rest }: Node & { value: string }) {
      const pick = useContext(Ctx);
      return <button type="button" {...rest} onClick={() => pick(value)} />;
    },
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { ApiError } = await import("@/lib/api");
const { default: BotSkillPage } = await import("@/app/(dashboard)/bot-skills/[id]/page");

const t = enMessages.botSkills;
const at = (version: number, source: BotSkillVersion["source"], author: string | null = "Ann") => ({
  version,
  created_at: "2026-01-15T12:00:00Z",
  author_name: author,
  source,
});

/** What the server has; a test changes it before the page asks. */
let skill: BotSkill;
let versions: BotSkillVersion[];
let access: BotSkillAccess;
let container: HTMLDivElement;
let root: Root;

const byId = (testId: string) =>
  document.querySelector<HTMLElement>(`[data-testid="${testId}"]`);

function get(testId: string): HTMLElement {
  const el = byId(testId);
  expect(el, testId).not.toBeNull();
  return el!;
}

async function click(testId: string) {
  const el = get(testId);
  await act(async () => el.click());
}

async function type(testId: string, value: string) {
  const el = get(testId) as HTMLTextAreaElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function render(my_access: SkillAccessLevel = "admin") {
  skill = { ...skill, my_access };
  roles = my_access === "admin" ? ["admin", "employee"] : ["employee"];
  await act(async () =>
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <BotSkillPage />
      </NextIntlClientProvider>,
    ),
  );
}

/** The next number, as the server writes it. */
function publish(source: BotSkillVersion["source"]) {
  const next = skill.current_version + 1;
  versions = [at(next, source), ...versions];
  skill = { ...skill, current_version: next };
  return { ...skill };
}

beforeEach(() => {
  vi.clearAllMocks();
  Element.prototype.scrollIntoView = vi.fn();
  skill = {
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
    owner: { user_id: "u-2", name: "Olga Owner" },
    visibility: "company",
    my_access: "admin",
  };
  versions = [at(4, "restore"), at(3, "edit"), at(2, "upload", null), at(1, "coverage")];
  access = { visibility: "restricted", owner: null, rules: [] };
  api.get.mockImplementation(async (path: string) => {
    if (path === "/bot-skills/s-1") return skill;
    if (path === "/bot-skills/s-1/versions") return versions;
    if (path === "/bot-skills/s-1/access") return access;
    const version = Number(/^\/bot-skills\/s-1\/versions\/(\d+)$/.exec(path)?.[1]);
    const row = versions.find((v) => v.version === version);
    if (!row) throw new Error(`unexpected ${path}`);
    // The preview has what the download adds; the editor must not.
    return {
      ...row,
      body: `# Text ${version}`,
      handed_out: `# Text ${version}\n\n<b>Report</b>`,
    };
  });
  api.post.mockImplementation(async (path: string) =>
    publish(path.endsWith("/restore") ? "restore" : "edit"),
  );
  api.fetchBlob.mockResolvedValue(new Blob(["x"]));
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

describe("the card", () => {
  it("shows the skill, and the text it hands out as text", async () => {
    await render();
    expect(get("bot-skill-heading").textContent).toBe("Check the counterparty");
    expect(get("bot-skill-name").textContent).toBe("check-counterparty");
    expect(get("bot-skill-source").textContent).toBe("Coverage");
    expect(get("bot-skill-process").textContent).toBe("Tender · step 2");
    expect(get("bot-skill-owner").textContent).toBe("Olga Owner");
    expect(get("bot-skill-visibility").textContent).toBe("Whole company");
    expect(get("bot-skill-preview").textContent).toBe("# Text 4\n\n<b>Report</b>");
    expect(get("bot-skill-preview").children).toHaveLength(0);
    expect(byId("bot-skill-not-current")).toBeNull();
  });

  const EDIT = ["bot-skill-btn-edit", "bot-skill-btn-upload", "bot-skill-btn-make-current-3"];
  it.each<[SkillAccessLevel, string[]]>([
    ["read", []],
    ["edit", EDIT],
    ["owner", [...EDIT, "bot-skill-btn-access"]],
    ["admin", [...EDIT, "bot-skill-btn-access", "bot-skill-btn-actions"]],
  ])("gives %s its buttons and no others", async (level, buttons) => {
    await render(level);
    for (const id of ["copy", "download"]) expect(byId(`bot-skill-btn-${id}`)).not.toBeNull();
    expect(byId("bot-skill-version-3-btn-open")).not.toBeNull();
    const optional = [...EDIT, "bot-skill-btn-access", "bot-skill-btn-actions"];
    expect(optional.filter((id) => byId(id))).toEqual(buttons);
  });

  it("lists the versions: Current, the author or a dash, where each came from", async () => {
    await render();
    const row = (n: number) => get(`bot-skill-version-${n}`).textContent;
    expect(row(4)).toContain(t.colCurrent);
    expect(row(3)).not.toContain(t.colCurrent);
    expect(row(4)).toContain(`Ann · ${t.versionRestore}`);
    expect(row(3)).toContain(`Ann · ${t.versionEdit}`);
    expect(row(2)).toContain(`— · ${t.versionUpload}`);
    expect(row(1)).toContain(`Ann · ${t.versionCoverage}`);
    // Nothing to make current of the current one.
    expect(byId("bot-skill-btn-make-current-4")).toBeNull();
  });

  it("says the same of a hidden, a deleted and an alien skill, with a way back", async () => {
    api.get.mockRejectedValue(new ApiError(404, "Skill not found"));
    await render();
    expect(get("bot-skill-not-found").textContent).toContain(t.notFound);
    expect(get("bot-skill-not-found-link").getAttribute("href")).toBe("/bot-skills");
  });

  it("offers a retry when the card did not load", async () => {
    const answer = api.get.getMockImplementation()!;
    api.get.mockRejectedValue(new TypeError("Failed to fetch"));
    await render();
    expect(byId("bot-skill-not-found")).toBeNull();
    api.get.mockImplementation(answer);
    await click("bot-skill-load-retry");
    expect(byId("bot-skill-heading")).not.toBeNull();
  });
});

describe("an old version", () => {
  it("is shown as not the current one, and Copy and Download take it", async () => {
    await render("read");
    await click("bot-skill-version-1-btn-open");
    expect(get("bot-skill-preview").textContent).toContain("# Text 1");
    expect(get("bot-skill-not-current").textContent).toContain(
      "This is version 1, the current one is version 4.",
    );
    await click("bot-skill-btn-copy");
    expect(navigator.clipboard.writeText).toHaveBeenCalledExactlyOnceWith(
      "# Text 1\n\n<b>Report</b>",
    );
    expect(toast.success).toHaveBeenCalledWith(t.copied);
    await click("bot-skill-btn-download");
    expect(api.fetchBlob).toHaveBeenLastCalledWith("/bot-skills/s-1/versions/1/skill.md");
    expect(saved).toHaveBeenCalledTimes(1);
  });

  it("downloads from its row without opening", async () => {
    await render("read");
    await click("bot-skill-version-2-btn-download");
    expect(api.fetchBlob).toHaveBeenLastCalledWith("/bot-skills/s-1/versions/2/skill.md");
    expect(get("bot-skill-preview").textContent).toContain("# Text 4");
  });

  it("downloads each file asked for, and holds nothing else up meanwhile", async () => {
    await render("edit");
    let arrive: (file: Blob) => void = () => {};
    api.fetchBlob.mockReturnValueOnce(new Promise<Blob>((done) => (arrive = done)));
    await click("bot-skill-version-1-btn-download");
    await click("bot-skill-version-2-btn-download");
    expect(api.fetchBlob.mock.calls).toEqual([
      ["/bot-skills/s-1/versions/1/skill.md"],
      ["/bot-skills/s-1/versions/2/skill.md"],
    ]);
    await click("bot-skill-btn-make-current-1");
    expect(get("bot-skill-btn-make-current-confirm").hasAttribute("disabled")).toBe(false);
    await act(async () => arrive(new Blob(["x"])));
    expect(saved).toHaveBeenCalledTimes(2);
  });

  it("says why a file did not come, and re-reads a card that is out of date", async () => {
    await render("edit");
    api.fetchBlob.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await click("bot-skill-btn-download");
    expect(toast.error).toHaveBeenLastCalledWith(enMessages.common.loadFailed);
    api.get.mockRejectedValue(new ApiError(404, "Skill not found"));
    api.fetchBlob.mockRejectedValueOnce(new ApiError(404, "Skill not found"));
    await click("bot-skill-btn-download");
    expect(toast.error).toHaveBeenLastCalledWith("Skill not found");
    expect(byId("bot-skill-not-found")).not.toBeNull();
  });

  it("shows the version asked for last, whichever answer comes last", async () => {
    await render("read");
    const answer = api.get.getMockImplementation()!;
    let late = () => {};
    api.get.mockImplementation(async (path: string) => {
      if (path.endsWith("/versions/1")) await new Promise<void>((done) => (late = done));
      return answer(path);
    });
    await click("bot-skill-version-1-btn-open");
    await click("bot-skill-version-2-btn-open");
    await act(async () => late());
    expect(get("bot-skill-opened").textContent).toBe("Version 2");
  });

  it("brings its text to the screen when opened, and only then", async () => {
    await render("edit");
    const heading = get("bot-skill-opened");
    const scrolled = vi.fn();
    heading.scrollIntoView = scrolled;
    expect(document.activeElement).not.toBe(heading);
    await click("bot-skill-version-1-btn-open");
    expect(scrolled).toHaveBeenCalledExactlyOnceWith({ block: "nearest" });
    expect(document.activeElement).toBe(heading);
    // The card is read again by other actions too.
    await click("bot-skill-btn-make-current-1");
    await click("bot-skill-btn-make-current-confirm");
    expect(heading.textContent).toBe("Version 5");
    expect(scrolled).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["bot-skill-btn-edit", "bot-skill-edit-dialog"],
    ["bot-skill-btn-upload", "bot-skills-upload-dialog"],
    ["bot-skill-btn-access", "bot-skill-access-dialog"],
    ["bot-skill-btn-make-current-3", "confirm-dialog"],
    ["bot-skill-btn-actions", "bot-skill-btn-delete"],
  ])("leaves the focus in what %s opened before the text came", async (button, dialog) => {
    await render("admin");
    const answer = api.get.getMockImplementation()!;
    let late = () => {};
    api.get.mockImplementation(async (path: string) => {
      if (path.endsWith("/versions/1")) await new Promise<void>((done) => (late = done));
      return answer(path);
    });
    const heading = get("bot-skill-opened");
    heading.scrollIntoView = vi.fn();
    await click("bot-skill-version-1-btn-open");
    await click(button);
    get(dialog).focus();
    await act(async () => late());
    expect(heading.textContent).toBe("Version 1");
    expect(get(dialog).contains(document.activeElement)).toBe(true);
    expect(heading.scrollIntoView).not.toHaveBeenCalled();
  });

  it("is published once by a double click", async () => {
    await render("edit");
    await click("bot-skill-btn-make-current-1");
    const confirm = get("bot-skill-btn-make-current-confirm");
    await act(async () => {
      confirm.click();
      confirm.click();
    });
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("becomes current after a confirm, under a new number that is then open", async () => {
    await render("edit");
    await click("bot-skill-version-1-btn-open");
    await click("bot-skill-btn-make-current-1");
    expect(get("confirm-dialog").textContent).toContain(
      "The text of version 1 is published under a new number.",
    );
    expect(api.post).not.toHaveBeenCalled();
    await click("bot-skill-btn-make-current-confirm");
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1/versions/1/restore");
    expect(get("bot-skill-opened").textContent).toBe("Version 5");
    expect(byId("bot-skill-not-current")).toBeNull();
    expect(byId("confirm-dialog")).toBeNull();
    expect(toast.success).toHaveBeenCalledWith("Version 5 is now the current one");
  });
});

describe("the editor", () => {
  const input = () => get("bot-skill-edit-input") as HTMLTextAreaElement;

  it("edits the stored text, and holds it until it is saved", async () => {
    await render("edit");
    await click("bot-skill-btn-edit");
    expect(input().value).toBe("# Text 4");
    expect(hasUnsavedChanges()).toBe(false);
    await type("bot-skill-edit-input", "# New");
    expect(hasUnsavedChanges()).toBe(true);
    await click("bot-skill-edit-btn-cancel");
    await click("bot-skill-edit-btn-keep");
    expect(input().value).toBe("# New");
    await click("bot-skill-edit-btn-save");
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1/versions", {
      body: "# New",
    });
    expect(byId("bot-skill-edit-dialog")).toBeNull();
    expect(hasUnsavedChanges()).toBe(false);
    expect(get("bot-skill-opened").textContent).toBe("Version 5");
  });

  it("does not take the line ends of a Windows file for a change", async () => {
    await render("edit");
    const answer = api.get.getMockImplementation()!;
    api.get.mockImplementation(async (path: string) => {
      const got = await answer(path);
      return "body" in got ? { ...got, body: "# One\r\nTwo" } : got;
    });
    await click("bot-skill-version-4-btn-open");
    await click("bot-skill-btn-edit");
    expect(input().value).toBe("# One\nTwo");
    expect(hasUnsavedChanges()).toBe(false);
    await click("bot-skill-edit-btn-cancel");
    expect(byId("bot-skill-edit-dialog")).toBeNull();
  });

  it("drops the changes only after a confirm", async () => {
    await render("edit");
    await click("bot-skill-btn-edit");
    await type("bot-skill-edit-input", "# New");
    await click("bot-skill-edit-btn-cancel");
    await click("bot-skill-edit-btn-discard");
    expect(byId("bot-skill-edit-dialog")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("starts from the old version that is open, and saves it even unchanged", async () => {
    await render("edit");
    await click("bot-skill-version-2-btn-open");
    await click("bot-skill-btn-edit");
    expect(input().value).toBe("# Text 2");
    await click("bot-skill-edit-btn-save");
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1/versions", {
      body: "# Text 2",
    });
    expect(get("bot-skill-opened").textContent).toBe("Version 5");
  });

  it("makes no version of the current text left as it was", async () => {
    await render("edit");
    await click("bot-skill-btn-edit");
    await click("bot-skill-edit-btn-save");
    expect(api.post).not.toHaveBeenCalled();
    expect(byId("bot-skill-edit-dialog")).toBeNull();
  });

  it.each([
    [new ApiError(422, "File has no YAML field name"), "File has no YAML field name", true],
    [new ApiError(413, "The file is too large"), "The file is too large", true],
    [new ApiError(403, "Your access does not allow this"), "Your access does not allow this", false],
    [new ApiError(502, ""), t.actionFailed, false],
    [new TypeError("Failed to fetch"), t.actionFailed, false],
  ])("keeps the text and says why it was not saved: %s", async (err, said, textIsWrong) => {
    await render("edit");
    await click("bot-skill-btn-edit");
    await type("bot-skill-edit-input", "# New");
    api.post.mockRejectedValueOnce(err);
    await click("bot-skill-edit-btn-save");
    expect(get("bot-skill-edit-error").textContent).toBe(said);
    expect(input().getAttribute("aria-invalid")).toBe(String(textIsWrong));
    expect(input().getAttribute("aria-describedby")).toBe(get("bot-skill-edit-error").id);
    expect(input().value).toBe("# New");
    // Corrected, it goes.
    await click("bot-skill-edit-btn-save");
    expect(get("bot-skill-opened").textContent).toBe("Version 5");
  });

  it("keeps the text when the skill is gone meanwhile", async () => {
    await render("edit");
    await click("bot-skill-btn-edit");
    await type("bot-skill-edit-input", "# New");
    const answer = api.get.getMockImplementation()!;
    api.get.mockRejectedValue(new ApiError(404, "Skill not found"));
    api.post.mockRejectedValueOnce(new ApiError(404, "Skill not found"));
    await click("bot-skill-edit-btn-save");
    expect(byId("bot-skill-not-found")).not.toBeNull();
    expect(get("bot-skill-edit-error").textContent).toBe("Skill not found");
    expect(input().value).toBe("# New");
    // The access is back: so is the card.
    api.get.mockImplementation(answer);
    await click("bot-skill-edit-btn-save");
    expect(byId("bot-skill-not-found")).toBeNull();
    expect(get("bot-skill-opened").textContent).toBe("Version 5");
  });
});

it("uploads a file as the next version of this skill", async () => {
  api.postForm.mockImplementation(async () => ({
    ...publish("upload"),
    created: false,
    version: 5,
    ignored_files: 0,
  }));
  await render("edit");
  await click("bot-skill-btn-upload");
  expect(get("bot-skills-upload-dialog").textContent).toContain("“check-counterparty”");
  const input = get("bot-skills-upload-input") as HTMLInputElement;
  await act(async () => {
    Object.defineProperty(input, "files", { value: [new File(["x"], "SKILL.md")] });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await click("bot-skills-upload-btn-submit");
  const [path, form] = api.postForm.mock.calls[0];
  expect(path).toBe("/bot-skills/upload");
  expect((form as FormData).get("skill_id")).toBe("s-1");
  expect(byId("bot-skills-upload-dialog")).toBeNull();
  expect(get("bot-skill-opened").textContent).toBe("Version 5");
});

describe("a right lost while the card is open", () => {
  it("says what the server said and re-reads the card", async () => {
    await render("edit");
    await click("bot-skill-btn-make-current-3");
    skill = { ...skill, my_access: "read" };
    api.post.mockRejectedValueOnce(new ApiError(403, "Your access does not allow this"));
    await click("bot-skill-btn-make-current-confirm");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith("Your access does not allow this");
    expect(byId("bot-skill-btn-edit")).toBeNull();
    expect(byId("confirm-dialog")).toBeNull();
    expect(byId("bot-skill-preview")).not.toBeNull();
  });

  it("becomes not found when the skill was hidden", async () => {
    await render("read");
    api.get.mockRejectedValue(new ApiError(404, "Skill not found"));
    await click("bot-skill-version-1-btn-open");
    expect(byId("bot-skill-not-found")).not.toBeNull();
  });

  it("closes the access dialog of an owner who is one no more", async () => {
    await render("owner");
    await click("bot-skill-btn-access");
    skill = { ...skill, my_access: "read" };
    api.put.mockRejectedValueOnce(new ApiError(403, "Your access does not allow this"));
    await click("bot-skill-access-btn-save");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith("Your access does not allow this");
    expect(byId("bot-skill-access-dialog")).toBeNull();
    expect(byId("bot-skill-btn-access")).toBeNull();
    // An owner again, who did not ask for the dialog.
    skill = { ...skill, my_access: "owner" };
    await click("bot-skill-version-1-btn-open");
    expect(byId("bot-skill-btn-access")).not.toBeNull();
    expect(byId("bot-skill-access-dialog")).toBeNull();
  });

  it("forgets the Actions menu that went with the admin's right (HRP-1364)", async () => {
    await render("admin");
    // The version is on its way when the menu opens.
    const answer = api.get.getMockImplementation()!;
    let land!: () => void;
    const landed = new Promise<void>((resolve) => (land = resolve));
    api.get.mockImplementation(async (path: string) => {
      if (path.endsWith("/versions/1")) await landed;
      return answer(path);
    });
    skill = { ...skill, my_access: "edit" };
    await click("bot-skill-version-1-btn-open");
    await click("bot-skill-btn-actions");
    expect(byId("bot-skill-btn-delete")).not.toBeNull();
    await act(async () => land());
    expect(byId("bot-skill-btn-actions")).toBeNull();
    // An admin again, who did not ask for the menu.
    skill = { ...skill, my_access: "admin" };
    await click("bot-skill-version-2-btn-open");
    expect(byId("bot-skill-btn-actions")).not.toBeNull();
    expect(byId("bot-skill-btn-delete")).toBeNull();
  });

  it("says why the access dialog went before it opened", async () => {
    await render("owner");
    const answer = api.get.getMockImplementation()!;
    skill = { ...skill, my_access: "read" };
    api.get.mockImplementation((path: string) =>
      path.endsWith("/access")
        ? Promise.reject(new ApiError(403, "Your access does not allow this"))
        : answer(path),
    );
    await click("bot-skill-btn-access");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith("Your access does not allow this");
    expect(byId("bot-skill-access-dialog")).toBeNull();
  });

  it("keeps the card when the connection is what failed", async () => {
    await render("edit");
    api.get.mockRejectedValue(new TypeError("Failed to fetch"));
    await click("bot-skill-version-1-btn-open");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(enMessages.common.loadFailed);
    expect(get("bot-skill-opened").textContent).toBe("Version 4");
  });
});

// The browser's own words are English whatever the interface speaks.
describe("a connection that failed", () => {
  const failed = new TypeError("Failed to fetch");

  it("is told in the interface's words on Access, which stays open", async () => {
    await render("owner");
    await click("bot-skill-btn-access");
    api.put.mockRejectedValueOnce(failed);
    await click("bot-skill-access-btn-save");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(enMessages.coverage.saveFailed);
    expect(byId("bot-skill-access-dialog")).not.toBeNull();
  });

  it("is told in the interface's words on Make current and on Delete", async () => {
    await render("admin");
    await click("bot-skill-btn-make-current-1");
    api.post.mockRejectedValueOnce(failed);
    await click("bot-skill-btn-make-current-confirm");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(t.actionFailed);
    await click("confirm-dialog-btn-cancel");

    await click("bot-skill-btn-actions");
    await click("bot-skill-btn-delete");
    api.delete.mockRejectedValueOnce(failed);
    await click("bot-skill-btn-delete-confirm");
    expect(toast.error.mock.calls).toEqual([[t.actionFailed], [t.actionFailed]]);
  });
});

describe("the access dialog", () => {
  it("tells who reads and who edits, for the whole company and for the Employee role", async () => {
    await render("owner");
    await click("bot-skill-btn-access");
    expect(get("bot-skill-access-dialog").textContent).toContain(t.accessTitle);
    expect(byId("bot-skill-access-note-company")).toBeNull();
    expect(byId("bot-skill-access-note-everyone")).toBeNull();
    // The process's window speaks of the skills made from it, not the skill's.
    expect(byId("bot-skill-access-note-bot-skills")).toBeNull();

    await click("bot-skill-access-add-role-manager");
    expect(byId("bot-skill-access-note-everyone")).toBeNull();
    await click("bot-skill-access-add-role-employee");
    expect(get("bot-skill-access-note-everyone").textContent).toBe(t.accessEveryoneNote);

    await click("bot-skill-access-visibility-company");
    expect(get("bot-skill-access-note-company").textContent).toBe(t.accessCompanyNote);
    // The rules decide nothing now.
    expect(byId("bot-skill-access-note-everyone")).toBeNull();
  });

  it("sends the rules with the visibility, HR among the roles, and has no history", async () => {
    access = { ...access, visibility: "company" };
    skill = { ...skill, visibility: "company" };
    await render("owner");
    await click("bot-skill-btn-access");
    expect(byId("bot-skill-access-history")).toBeNull();
    await click("bot-skill-access-add-role-hr");
    await click("bot-skill-access-visibility-restricted");
    api.put.mockImplementation(async () => {
      skill = { ...skill, visibility: "restricted" };
      return access;
    });
    await click("bot-skill-access-btn-save");
    expect(api.put).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1/access", {
      visibility: "restricted",
      rules: [{ role_code: "hr", position_id: null, employee_id: null }],
    });
    // The owner who narrowed it is still inside, with the same buttons.
    expect(byId("bot-skill-access-dialog")).toBeNull();
    expect(get("bot-skill-visibility").textContent).toBe(t.visibilityRestricted);
    expect(byId("bot-skill-btn-access")).not.toBeNull();
  });

  it("warns over rules that are not saved, until they are back as they were (HRP-1417)", async () => {
    await render("owner");
    await click("bot-skill-btn-access");
    expect(hasUnsavedChanges()).toBe(false);
    await click("bot-skill-access-add-role-manager");
    expect(hasUnsavedChanges()).toBe(true);
    await click("bot-skill-access-rule-remove-role-manager");
    expect(hasUnsavedChanges()).toBe(false);
  });

  // An owner with no right to the process gets no step either, and cannot
  // tell that from a deleted one. An admin sees every process.
  it.each([
    ["coverage", "st-1", "owner", true],
    ["coverage", null, "owner", true],
    ["coverage", "st-1", "admin", true],
    ["coverage", null, "admin", false],
    ["upload", null, "owner", false],
  ] as const)("on a skill from %s with step %s tells %s about the step - %s", async (source, step_id, level, there) => {
    skill = { ...skill, source, step_id };
    await render(level);
    await click("bot-skill-btn-access");
    expect(byId("bot-skill-access-note") !== null).toBe(there);
    if (there) expect(get("bot-skill-access-note").textContent).toBe(t.accessCoverageNote);
  });

  it("changes the owner for an admin only", async () => {
    await render("owner");
    await click("bot-skill-btn-access");
    expect(byId("bot-skill-access-btn-owner")).toBeNull();
    await act(async () => root.render(null));

    await render("admin");
    const answer = api.get.getMockImplementation()!;
    api.get.mockImplementation((path: string) =>
      path.endsWith("/people")
        ? Promise.resolve([
            {
              employee_id: "e-3",
              user_id: "u-3",
              name: "Nina New",
              email: null,
              position_title: null,
              assignable: true,
            },
          ])
        : answer(path),
    );
    api.post.mockImplementation(async () => {
      skill = { ...skill, owner: { user_id: "u-3", name: "Nina New" } };
      return skill;
    });
    await click("bot-skill-btn-access");
    await click("bot-skill-access-btn-owner");
    await click("bot-skill-access-owner-option-e-3");
    expect(api.post).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1/owner", {
      owner_id: "u-3",
    });
    expect(get("bot-skill-owner").textContent).toBe("Nina New");
  });
});

describe("Use in your system", () => {
  it.each<[SkillAccessLevel, boolean]>([
    ["admin", true],
    ["owner", true],
    ["edit", false],
    ["read", false],
  ])("of a restricted skill tells %s what a key opens; Access beside - %s", async (level, button) => {
    skill = { ...skill, visibility: "restricted" };
    await render(level);
    expect(get("bot-skill-use").textContent).toContain(t.useApi);
    expect(get("bot-skill-use-restricted").textContent).toContain(t.useRestricted);
    expect(byId("bot-skill-use-btn-access") !== null).toBe(button);
    if (button) {
      await click("bot-skill-use-btn-access");
      expect(byId("bot-skill-access-dialog")).not.toBeNull();
    }
  });

  it("has nothing to explain on a skill of the whole company", async () => {
    await render("owner");
    expect(byId("bot-skill-use-restricted")).toBeNull();
  });

  it("sends an admin to the keys, and everyone else to an administrator", async () => {
    await render("admin");
    expect(get("bot-skill-use-link-keys").getAttribute("href")).toBe("/settings/api-keys");
    expect(get("bot-skill-use").textContent).not.toContain(t.useKeyAsk);
    await act(async () => root.render(null));
    await render("owner");
    expect(byId("bot-skill-use-link-keys")).toBeNull();
    expect(get("bot-skill-use").textContent).toContain(t.useKeyAsk);
  });
});

describe("Delete", () => {
  it.each([
    ["coverage", "st-1", true],
    ["coverage", null, false],
    ["upload", null, false],
  ] as const)("of a skill from %s with step %s: what stays on it is said - %s", async (source, step_id, said) => {
    skill = { ...skill, source, step_id };
    await render();
    await click("bot-skill-btn-actions");
    await click("bot-skill-btn-delete");
    const text = get("confirm-dialog").textContent!;
    expect(text).toContain(t.deleteText);
    expect(text.includes(t.deleteStepText)).toBe(said);
    expect(api.delete).not.toHaveBeenCalled();
    await click("bot-skill-btn-delete-confirm");
    expect(api.delete).toHaveBeenCalledExactlyOnceWith("/bot-skills/s-1");
    expect(replace).toHaveBeenCalledExactlyOnceWith("/bot-skills");
    // The list is still on its way: there is nothing left to delete.
    expect(get("bot-skill-btn-delete-confirm").hasAttribute("disabled")).toBe(true);
    await click("bot-skill-btn-delete-confirm");
    expect(api.delete).toHaveBeenCalledTimes(1);
  });

  it("can be asked for again after a refusal", async () => {
    await render();
    await click("bot-skill-btn-actions");
    await click("bot-skill-btn-delete");
    api.delete.mockRejectedValueOnce(new ApiError(502, "Bad gateway"));
    await click("bot-skill-btn-delete-confirm");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith("Bad gateway");
    await click("bot-skill-btn-delete-confirm");
    expect(api.delete).toHaveBeenCalledTimes(2);
    expect(replace).toHaveBeenCalledExactlyOnceWith("/bot-skills");
  });
});

describe("without the Clipboard API", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
  });
  afterEach(() => {
    Reflect.deleteProperty(document, "execCommand");
  });

  it.each([
    [true, "success", t.copied],
    [false, "error", t.copyFailed],
  ] as const)("copies the old way (%s) and leaves the text selected", async (copied, kind, said) => {
    Object.defineProperty(document, "execCommand", { configurable: true, value: () => copied });
    await render("read");
    await click("bot-skill-btn-copy");
    expect(toast[kind]).toHaveBeenCalledExactlyOnceWith(said);
    expect(window.getSelection()!.toString()).toBe("# Text 4\n\n<b>Report</b>");
  });
});
