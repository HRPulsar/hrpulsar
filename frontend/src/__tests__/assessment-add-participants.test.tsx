// @vitest-environment jsdom
//
// HRP-1409: "Add participant" on an assessment takes several employees with
// one role. The API adds one per call, so a refusal in the middle must leave
// the others added and the refused ones picked.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const { get, post, toast } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api: { get, post },
}));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({
    user: { id: "u-me", roles: ["admin"], sections: { assessments: "manage" } },
    loading: false,
  }),
}));
vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "a-1" }),
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/assessments/a-1",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/components/ui/select", () => import("./native-select-mock"));

const { ApiError } = await import("@/lib/api");
const DetailPage = (await import("@/app/(dashboard)/assessments/[id]/page")).default;

const person = (k: string) => ({
  id: `e-${k}`,
  user_name: k,
  user_email: `${k}@example.com`,
});
const EVERYONE = ["me", "in", "ann", "bob", "cat"].map(person);
let PEOPLE = EVERYONE;

/** The server's state: who takes part, as {employee: role}. */
let taking: Record<string, string>;
let over: Record<string, unknown>;

const detail = () => ({
  id: "a-1",
  title: "Review",
  employee_id: "e-me",
  employee_name: "Me",
  type_code: "360",
  type_title: "360",
  status_code: "sent",
  status_title: "Sent",
  group_id: null,
  created_at: "2026-01-10T00:00:00Z",
  finished_at: null,
  ended_at: null,
  can_manage: true,
  can_view_results: false,
  can_view_detailed_results: false,
  participants: [
    ...Object.entries(taking).map(([employee_id, role]) => ({
      id: `p-${employee_id}`,
      user_id: employee_id.replace("e-", "u-"),
      user_name: employee_id,
      employee_id,
      can_view_profile: true,
      role,
      is_completed: false,
    })),
    // An external reviewer is no employee and excludes nobody.
    { id: "p-x", user_id: null, user_name: "X", employee_id: null, role: "external", is_completed: false },
  ],
  results: [],
  competence_ids: [],
  competences: [],
  ...over,
});

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.clearAllMocks();
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  taking = { "e-in": "peer" };
  over = {};
  PEOPLE = EVERYONE;
  get.mockImplementation(async (url: string) => {
    if (url === "/assessments/a-1") return detail();
    if (url.startsWith("/employees?")) return { items: PEOPLE, total: PEOPLE.length };
    if (url.startsWith("/employees/")) return PEOPLE[0];
    if (url.startsWith("/positions")) return { items: [], total: 0 };
    return [];
  });
  post.mockImplementation(async (_url: string, body: { employee_id: string; role: string }) => {
    taking[body.employee_id] = body.role;
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const settle = () => act(async () => void (await new Promise((r) => setTimeout(r, 20))));
async function click(el: HTMLElement) {
  await act(async () => el.click());
  await settle();
}
const pick = (who: string) => click(byId(`assessment-participant-row-e-${who}`)!);
async function setRole(value: string) {
  const role = byId("assessment-participant-select-role")!.closest("select")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(role, value);
    role.dispatchEvent(new Event("change", { bubbles: true }));
  });
}
const submit = () => byId("assessment-participant-btn-submit") as HTMLButtonElement;
const offered = () =>
  PEOPLE.map((p) => p.id.slice(2)).filter((k) => byId(`assessment-participant-row-e-${k}`));
const stillPicked = () =>
  offered().filter(
    (k) => byId(`assessment-participant-row-e-${k}`)!.getAttribute("aria-checked") === "true",
  );
const reads = () => get.mock.calls.filter(([url]) => url === "/assessments/a-1").length;
const sent = () => post.mock.calls.map(([, body]) => body.employee_id.slice(2));

async function show() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages} timeZone="UTC">
        <DetailPage />
      </NextIntlClientProvider>,
    );
  });
  await settle();
}
async function open() {
  await show();
  await click(byId("assessment-participants-btn-add")!);
}
const refuse = (who: Record<string, Error>) =>
  post.mockImplementation(async (_url: string, body: { employee_id: string; role: string }) => {
    const err = who[body.employee_id.slice(2)];
    if (err) throw err;
    taking[body.employee_id] = body.role;
  });

const partial = (title: string, description: string) =>
  expect(toast.error).toHaveBeenCalledExactlyOnceWith(
    title,
    expect.objectContaining({ description, duration: 15_000 }),
  );

describe("add participants (HRP-1409)", () => {
  it("offers active and on-leave employees, minus the assessee and the participants", async () => {
    await open();
    expect(offered()).toEqual(["ann", "bob", "cat"]);
    const url = get.mock.calls.map(([u]) => String(u)).find((u) => u.startsWith("/employees?"))!;
    expect(new URLSearchParams(url.split("?")[1]).getAll("status")).toEqual(["active", "on_leave"]);
    expect(submit().disabled).toBe(true);
  });

  it("says so when there is nobody left to add", async () => {
    for (const p of PEOPLE) taking[p.id] = "peer";
    await open();
    // Not "everyone takes part": a division head is only offered their own branch.
    expect(byId("assessment-participant-select-empty")!.textContent).toBe("No one else to add");
  });

  it("adds everyone picked with the one role, says it once, closes and rereads", async () => {
    await open();
    await pick("ann");
    await pick("cat");
    await setRole("subordinate");
    const before = reads();
    await click(submit());
    expect(post.mock.calls).toEqual([
      ["/assessments/a-1/participants", { employee_id: "e-ann", role: "subordinate" }],
      ["/assessments/a-1/participants", { employee_id: "e-cat", role: "subordinate" }],
    ]);
    expect(toast.success).toHaveBeenCalledExactlyOnceWith("Added 2 of 2");
    expect(toast.error).not.toHaveBeenCalled();
    expect(submit()).toBeNull();
    expect(reads()).toBe(before + 1);
  });

  it("a single one keeps the plain message, and reopening starts clean", async () => {
    await open();
    await pick("ann");
    await click(submit());
    expect(toast.success).toHaveBeenCalledExactlyOnceWith("Participant added");
    await click(byId("assessment-participants-btn-add")!);
    expect(offered()).toEqual(["bob", "cat"]);
    expect(stillPicked()).toEqual([]);
  });

  it.each([
    ["no account", new ApiError(404, "No user account", undefined, "employee_has_no_user_account"), "No user account"],
    ["network", new TypeError("Failed to fetch"), "Failed to add participant"],
  ])("a refusal in the middle (%s): the rest are added, the refused stays picked", async (_n, err, reason) => {
    refuse({ bob: err });
    await open();
    for (const who of ["ann", "bob", "cat"]) await pick(who);
    const before = reads();
    await click(submit());
    expect(sent()).toEqual(["ann", "bob", "cat"]);
    expect(toast.success).not.toHaveBeenCalled();
    partial("Added 2 of 3", `bob: ${reason}`);
    expect(reads()).toBe(before + 1);
    expect(offered()).toEqual(["bob"]);
    expect(stillPicked()).toEqual(["bob"]);
    expect(submit().disabled).toBe(false);
  });

  it("an answer lost after the server added the person counts as added", async () => {
    post.mockImplementation(async (_url: string, body: { employee_id: string; role: string }) => {
      taking[body.employee_id] = body.role;
      if (body.employee_id === "e-bob") throw new TypeError("Failed to fetch");
    });
    await open();
    await pick("ann");
    await pick("bob");
    await click(submit());
    expect(toast.success).toHaveBeenCalledExactlyOnceWith("Added 2 of 2");
    expect(toast.error).not.toHaveBeenCalled();
    expect(submit()).toBeNull();
  });

  it("names the first five refused, though the search hides them by then", async () => {
    PEOPLE = ["me", "k1", "k2", "k3", "k4", "k5", "k6", "k7"].map(person);
    const err = new ApiError(404, "No user account", undefined, "employee_has_no_user_account");
    refuse(Object.fromEntries(PEOPLE.map((p) => [p.user_name, err])));
    await open();
    await click(byId("assessment-participant-checkbox-select-all")!);
    const search = byId("assessment-participant-input-search")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, "zzz");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(offered()).toEqual([]);
    await click(submit());
    partial("Added 0 of 7", "k1, k2, k3, k4, k5 and 2 more: No user account");
    expect(byId("assessment-participant-selected-count")!.textContent).toBe("7 selected");
  });

  it("whoever turned out to be a participant or deleted leaves the pick", async () => {
    refuse({
      ann: new ApiError(409, "Already a participant", undefined, "assessment_employee_already_participant"),
      bob: new ApiError(404, "Employee not found", undefined, "employee_not_found"),
    });
    await open();
    await pick("ann");
    await pick("bob");
    taking["e-ann"] = "manager";
    await click(submit());
    partial("Added 0 of 2", "ann: Already a participant\nbob: Employee not found");
    expect(offered()).toEqual(["cat"]);
    expect(submit().disabled).toBe(true);
  });

  it.each([
    ["402", new ApiError(402, "Out of credits", undefined, "credits_limit_reached")],
    ["the demo quota", new ApiError(429, "Out of credits", undefined, "credits_demo_quota_exhausted")],
  ])("%s stops the loop; the untried count as not added", async (_n, err) => {
    refuse({ bob: err });
    await open();
    for (const who of ["ann", "bob", "cat"]) await pick(who);
    await click(submit());
    expect(sent()).toEqual(["ann", "bob"]);
    partial("Added 1 of 3", "bob, cat: Out of credits");
    expect(stillPicked()).toEqual(["bob", "cat"]);
  });

  it("the button names how many, then which one is being added", async () => {
    const answers: (() => void)[] = [];
    post.mockImplementation(() => new Promise<void>((resolve) => answers.push(resolve)));
    await open();
    expect(submit().textContent).toBe("Add");
    await pick("ann");
    await pick("bob");
    expect(submit().textContent).toBe("Add (2)");
    await click(submit());
    expect(submit().textContent).toBe("Adding 1 of 2...");
    await act(async () => answers[0]());
    expect(submit().textContent).toBe("Adding 2 of 2...");
    await act(async () => answers[1]());
    await settle();
    await click(byId("assessment-participants-btn-add")!);
    expect(submit().textContent).toBe("Add");
  });

  it("while sending: no second send, no way to close or change the pick", async () => {
    let answer!: () => void;
    post.mockImplementation(() => new Promise<void>((r) => (answer = r)));
    await open();
    await pick("ann");
    await click(submit());
    expect(submit().disabled).toBe(true);
    await click(submit());
    expect(post).toHaveBeenCalledTimes(1);
    const cancel = [...document.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!;
    expect(cancel.disabled).toBe(true);
    expect(document.querySelector('[data-slot="dialog-close"]')).toBeNull();
    expect(byId("assessment-participant-select-employee")!.closest("[inert]")).not.toBeNull();
    await act(async () => {
      document.activeElement!.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
      );
    });
    await settle();
    expect(submit()).not.toBeNull();
    await act(async () => answer());
    await settle();
    expect(submit()).toBeNull();
  });

  it("180 without a manager: one can be added, and then the button is gone", async () => {
    over = { type_code: "180" };
    await open();
    await setRole("manager");
    await pick("ann");
    await click(submit());
    expect(byId("assessment-participants-btn-add")).toBeNull();
  });

  it("180: a refusal next to the manager just added does not leave the window open", async () => {
    over = { type_code: "180" };
    refuse({ bob: new ApiError(404, "No user account", undefined, "employee_has_no_user_account") });
    await open();
    await setRole("manager");
    await pick("ann");
    await pick("bob");
    await click(submit());
    partial("Added 1 of 2", "bob: No user account");
    expect(submit()).toBeNull();
  });

  it("the assessment finished meanwhile: the window closes", async () => {
    refuse({ ann: new ApiError(400, "Assessment is finished") });
    await open();
    await pick("ann");
    over = { status_code: "done" };
    await click(submit());
    expect(submit()).toBeNull();
  });

  it.each([
    ["self", { type_code: "self" }],
    ["done", { status_code: "done" }],
    ["cancelled", { status_code: "cancelled" }],
    ["can_manage: false", { can_manage: false }],
  ])("no button: %s", async (_n, state) => {
    over = state;
    await show();
    expect(byId("assessment-scale-card")).not.toBeNull();
    expect(byId("assessment-participants-btn-add")).toBeNull();
  });
});
