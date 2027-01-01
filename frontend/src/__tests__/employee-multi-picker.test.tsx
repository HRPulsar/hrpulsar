// @vitest-environment jsdom
//
// HRP-1409: one employee picker - filters, search, select-all - for the mass
// assessment, a test's assignment and the 360 participants.

import { NextIntlClientProvider } from "next-intl";
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const { get, post, toast } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("@/lib/api", () => ({ api: { get, post } }));
let user: { roles: string[]; sections: Record<string, string> };
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user }) }));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/components/ui/select", () => import("./native-select-mock"));

const { EmployeeMultiPicker } = await import("@/components/employee-multi-picker");
const { PeopleSelectList } = await import("@/components/people-select-list");
const { MassCreateDialog } = await import("@/app/(dashboard)/assessments/mass-create-dialog");

const person = (id: string, over: object = {}) => ({
  id,
  user_name: `Name ${id}`,
  user_email: `${id}@example.com`,
  position_title: null,
  division_name: null,
  ...over,
});
const ANN = person("ann", { division_name: "Research" });
const BOB = person("bob", { position_title: "Welder" });
const CAT = person("cat");
const page = (items: object[], total = items.length) => ({ items, total });

/** Answers `/employees` per query; everything else is a filter's options. */
let employees: (query: URLSearchParams) => unknown;
const queries = () =>
  get.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.startsWith("/employees?"))
    .map((url) => new URLSearchParams(url.split("?")[1]));

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.clearAllMocks();
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  employees = () => page([ANN, BOB, CAT]);
  user = { roles: ["admin"], sections: { employees: "manage" } };
  get.mockImplementation(async (url: string) => {
    if (url.startsWith("/employees?")) return employees(new URLSearchParams(url.split("?")[1]));
    if (url === "/divisions/scope") return [{ id: "d-2", name: "Lab" }];
    if (url === "/divisions")
      return [{ id: "d-1", name: "Research", children: [{ id: "d-2", name: "Lab", children: [] }] }];
    if (url.startsWith("/positions")) return { items: [{ id: "p-1", title: "Welder" }], total: 1 };
    return [{ id: "s-1", code: "eng", title: "Engineering" }];
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const wait = (ms = 0) => act(async () => void (await new Promise((r) => setTimeout(r, ms))));
const DEBOUNCE = 350;

async function render(node: React.ReactNode) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages} timeZone="UTC">
        {node}
      </NextIntlClientProvider>,
    );
  });
  await wait();
}

const byId = (id: string) => document.querySelector<HTMLElement>(`[data-testid="${id}"]`);
const rows = () =>
  [...document.querySelectorAll<HTMLElement>('[data-testid^="pick-row-"]')].map((el) =>
    el.dataset.testid!.replace("pick-row-", ""),
  );
const list = () => byId("pick-select-employee")!.textContent;
const click = (id: string) => act(async () => byId(id)!.click());

async function setValue(el: HTMLInputElement | HTMLSelectElement, value: string) {
  const proto = Object.getPrototypeOf(el);
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}
const filter = async (name: string, value: string) => {
  await setValue(byId(`pick-select-${name}`)!.closest("select")!, value);
};
const type = (text: string, prefix = "pick") =>
  setValue(byId(`${prefix}-input-search`) as HTMLInputElement, text);

let picked: ReadonlySet<string> = new Set();
function Host(props: Partial<React.ComponentProps<typeof EmployeeMultiPicker>>) {
  const [value, setPicked] = useState<ReadonlySet<string>>(new Set());
  const onChange = (next: Set<string>) => {
    picked = next;
    setPicked(next);
  };
  return <EmployeeMultiPicker testIdPrefix="pick" {...props} value={value} onChange={onChange} />;
}

describe("employee multi picker (HRP-1409)", () => {
  it("says it is loading, then lists active employees", async () => {
    let answer!: (v: unknown) => void;
    employees = () => new Promise((r) => (answer = r));
    await render(<Host />);
    expect(list()).toContain("Loading");
    expect(byId("pick-checkbox-select-all")!.getAttribute("aria-disabled")).toBe("true");
    await act(async () => answer(page([ANN])));
    expect(rows()).toEqual(["ann"]);
    expect(queries()[0].getAll("status")).toEqual(["active"]);
    expect(queries()[0].get("limit")).toBe("500");
  });

  it.each([
    ["an admin: every division", ["admin"], "manage", ["d-1", "d-2"], false],
    ["a division head: their own branch, as the list", ["manager"], "manage", ["d-2"], true],
    // Theirs is the company directory, and their scope would be empty.
    ["below manage on employees: every division", ["manager"], "view", ["d-1", "d-2"], false],
  ])("the division filter of %s", async (_who, roles, employeesSection, offered, asksScope) => {
    user = { roles, sections: { employees: employeesSection } };
    await render(<Host />);
    const options = byId("pick-select-division")!.closest("select")!.options;
    expect([...options].map((o) => o.value).filter(Boolean)).toEqual(offered);
    expect(get.mock.calls.some(([url]) => url === "/divisions/scope")).toBe(asksScope);
  });

  it("asks for the statuses it is given", async () => {
    await render(<Host statuses={["active", "on_leave"]} />);
    expect(queries()[0].getAll("status")).toEqual(["active", "on_leave"]);
  });

  it.each([
    ["name", "NAME ANN", ["ann"]],
    ["last name first", "ann  name", ["ann"]],
    ["name and division", "ann research", ["ann"]],
    ["words of two people", "ann bob", []],
    ["email", "cat@", ["cat"]],
    ["position", "weld", ["bob"]],
    ["division", "resea", ["ann"]],
    ["nothing", "zzz", []],
  ])("searches by %s without another request", async (_field, text, found) => {
    await render(<Host />);
    await type(text);
    expect(rows()).toEqual(found);
    if (!found.length) expect(list()).toContain("No employees match filters");
    await wait(DEBOUNCE);
    expect(queries()).toHaveLength(1);
    expect((byId("pick-input-search") as HTMLInputElement).placeholder).toBe(
      "Search by name, email, position, division...",
    );
  });

  it("sends each filter to the server and keeps what was picked", async () => {
    employees = (q) => page(q.get("division_id") ? [BOB] : [ANN, BOB, CAT]);
    await render(<Host />);
    await click("pick-row-ann");
    await filter("division", "d-2");
    expect(rows()).toEqual(["bob"]);
    await filter("position", "p-1");
    await filter("specialization", "s-1");
    const last = queries().at(-1)!;
    expect([last.get("division_id"), last.get("position_id"), last.get("specialization_id")]).toEqual(
      ["d-2", "p-1", "s-1"],
    );
    await click("pick-row-bob");
    await type("zzz");
    expect([...picked]).toEqual(["ann", "bob"]);
    expect(byId("pick-selected-count")!.textContent).toBe("2 selected");
  });

  it("select all takes what is on screen, minus the disabled, and lets it go again", async () => {
    await render(
      <Host excludeIds={new Set(["ann"])} disabledIds={new Set(["bob"])} disabledNote="taken" />,
    );
    expect(rows()).toEqual(["bob", "cat"]);
    expect(list()).toContain("taken");
    expect(list()).toContain("Select all (1)");
    await click("pick-checkbox-select-all");
    expect([...picked]).toEqual(["cat"]);
    await click("pick-checkbox-select-all");
    expect([...picked]).toEqual([]);
  });

  it("a click on the name picks, on the checkbox picks once, on a disabled row does nothing", async () => {
    await render(<Host disabledIds={new Set(["bob"])} />);
    const name = (text: string) =>
      [...document.querySelectorAll("p")].find((p) => p.textContent === text)!;
    await act(async () => name("Name ann").click());
    expect([...picked]).toEqual(["ann"]);
    await act(async () => name("Name bob").click());
    expect([...picked]).toEqual(["ann"]);
    await click("pick-row-cat");
    expect([...picked]).toEqual(["ann", "cat"]);
    await act(async () => name("Name cat").click());
    expect([...picked]).toEqual(["ann"]);
  });

  it("the text of select-all works too, unless select-all is off", async () => {
    await render(<Host />);
    const text = () =>
      [...document.querySelectorAll("span")].find((el) => el.textContent?.startsWith("Select all"))!;
    await act(async () => text().click());
    expect([...picked]).toEqual(["ann", "bob", "cat"]);
    await type("zzz");
    await act(async () => text().click());
    expect([...picked]).toEqual(["ann", "bob", "cat"]);
  });

  it("a row is read out with its position and division", async () => {
    await render(<Host />);
    const labelId = byId("pick-row-ann")!.getAttribute("aria-labelledby")!;
    expect(document.getElementById(labelId)!.textContent).toBe("Name annResearch");
  });

  it("the rows are one Tab stop, with arrows, Home and End between them", async () => {
    await render(<Host disabledIds={new Set(["bob"])} />);
    const stops = () => rows().filter((id) => byId(`pick-row-${id}`)!.tabIndex === 0);
    const press = async (key: string) => {
      await act(async () => {
        document.activeElement!.dispatchEvent(
          new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
        );
      });
      return (document.activeElement as HTMLElement).dataset.testid;
    };
    expect(stops()).toEqual(["ann"]);
    await act(async () => byId("pick-row-ann")!.focus());
    // Bob is greyed out: skipped.
    expect(await press("ArrowDown")).toBe("pick-row-cat");
    expect(stops()).toEqual(["cat"]);
    expect(await press("ArrowDown")).toBe("pick-row-cat");
    expect(await press("ArrowUp")).toBe("pick-row-ann");
    expect(await press("ArrowUp")).toBe("pick-row-ann");
    expect(await press("End")).toBe("pick-row-cat");
    // The row that held the stop is filtered out: the first one takes it.
    await type("ann");
    expect(stops()).toEqual(["ann"]);
    await type("");
    await act(async () => byId("pick-row-cat")!.focus());
    expect(await press("Home")).toBe("pick-row-ann");
  });

  it("without wholeRow only the checkbox picks: Coverage saves on a pick", async () => {
    const onToggle = vi.fn();
    await render(
      <PeopleSelectList
        rows={[
          { id: "ann", name: "Name ann" },
          { id: "bob", name: "Name bob" },
        ]}
        onToggle={onToggle}
        loadingLabel=""
        emptyLabel=""
        rowTestId={(id) => `pick-row-${id}`}
      />,
    );
    expect(rows().map((id) => byId(`pick-row-${id}`)!.tabIndex)).toEqual([0, 0]);
    await act(async () => document.querySelector("p")!.click());
    expect(onToggle).not.toHaveBeenCalled();
    await click("pick-row-ann");
    expect(onToggle).toHaveBeenCalledExactlyOnceWith("ann");
  });

  it("select all leaves the picks hidden by the search alone", async () => {
    await render(<Host />);
    await click("pick-row-ann");
    await type("bob");
    await click("pick-checkbox-select-all");
    expect([...picked]).toEqual(["ann", "bob"]);
    await click("pick-checkbox-select-all");
    expect([...picked]).toEqual(["ann"]);
  });

  it("drops the answer to a filter that has been changed since", async () => {
    const answers = new Map<string | null, (v: unknown) => void>();
    await render(<Host />);
    employees = (q) => new Promise((r) => answers.set(q.get("division_id"), r));
    await filter("division", "d-1");
    await filter("division", "d-2");
    await act(async () => answers.get("d-2")!(page([BOB])));
    await act(async () => answers.get("d-1")!(page([ANN])));
    expect(rows()).toEqual(["bob"]);
  });

  const selectAllOff = () =>
    byId("pick-checkbox-select-all")!.getAttribute("aria-disabled") === "true";

  it("keeps the list it had when loading fails, with select-all off until it loads", async () => {
    await render(<Host />);
    const works = employees;
    employees = () => Promise.reject(new Error("Server is down"));
    await filter("division", "d-1");
    expect(toast.error).toHaveBeenCalledExactlyOnceWith("Server is down");
    expect(rows()).toEqual(["ann", "bob", "cat"]);
    expect(selectAllOff()).toBe(true);
    employees = works;
    await filter("division", "d-2");
    expect(selectAllOff()).toBe(false);
  });

  it("a first load that fails is no empty company", async () => {
    employees = () => Promise.reject(new Error("Server is down"));
    await render(<Host excludeIds={new Set(["ann"])} nobodyLeftLabel="All in" />);
    expect(byId("pick-select-empty")).toBeNull();
    expect(list()).toContain("Could not load data.");
    expect(list()).not.toContain("No employees match filters");
  });

  it("a failed load says neither that nobody is left", async () => {
    employees = (q) => (q.has("division_id") ? page([ANN]) : page([ANN, BOB]));
    await render(<Host excludeIds={new Set(["ann"])} nobodyLeftLabel="All in" />);
    await filter("division", "d-1");
    employees = () => Promise.reject(new Error("Server is down"));
    await filter("division", "");
    expect(byId("pick-select-empty")).toBeNull();
    expect(list()).toContain("Could not load data.");
  });

  it("past 500 people a failed search does not show the previous one's people", async () => {
    employees = (q) => (q.get("q") ? page([BOB]) : page([ANN], 700));
    await render(<Host />);
    await type("bob");
    await wait(DEBOUNCE);
    expect(rows()).toEqual(["bob"]);
    employees = () => Promise.reject(new Error("Server is down"));
    await type("anna");
    await wait(DEBOUNCE);
    expect(rows()).toEqual([]);
    expect(list()).toContain("Could not load data.");
  });

  it("past 500 people the text goes to the server, and its match stands", async () => {
    employees = (q) => (q.get("q") ? page([CAT]) : page([ANN, BOB], 700));
    await render(<Host />);
    await type("Surname First");
    // Not the first 500 filtered by a text they were not asked for.
    expect(list()).toContain("Loading");
    await wait(DEBOUNCE);
    expect(queries().at(-1)!.get("q")).toBe("Surname First");
    expect(rows()).toEqual(["cat"]);
    await type("");
    await wait(DEBOUNCE);
    expect(queries().at(-1)!.has("q")).toBe(false);
    expect(rows()).toEqual(["ann", "bob"]);
  });

  it("past 500 people it says how many are not shown", async () => {
    const shown = () => byId("pick-shown-count")?.textContent;
    employees = (q) =>
      q.has("position_id")
        ? page([ANN, BOB])
        : q.get("q") === "welding shop"
          ? page([])
          : q.has("q")
            ? page([CAT])
            : page([ANN, BOB, CAT], 700);
    await render(<Host excludeIds={new Set(["ann"])} />);
    expect(shown()).toBe("Showing 2 of 699, refine the filters");
    // The whole answer to a search: nothing is hidden.
    await type("cat");
    expect(shown()).toBeUndefined();
    await wait(DEBOUNCE);
    expect(rows()).toEqual(["cat"]);
    expect(shown()).toBeUndefined();
    // Nobody by that name, but the server did not look at divisions.
    await type("welding shop");
    await wait(DEBOUNCE);
    expect(list()).toContain("No employees match filters");
    expect(shown()).toBe("Showing 0 of 700, refine the filters");
    await type("");
    await filter("position", "p-1");
    await wait(DEBOUNCE);
    expect(rows()).toEqual(["bob"]);
    expect(shown()).toBeUndefined();
  });

  it("a filter that brings the list under 500 searches by division again", async () => {
    employees = (q) => (q.get("position_id") ? page([ANN, BOB]) : page([CAT], 700));
    await render(<Host />);
    await type("research");
    await wait(DEBOUNCE);
    await filter("position", "p-1");
    await wait(DEBOUNCE);
    expect(rows()).toEqual(["ann"]);
    expect(queries().at(-1)!.has("q")).toBe(false);
  });

  it("tells nobody left from nobody matching", async () => {
    await render(<Host excludeIds={new Set(["ann", "bob", "cat"])} nobodyLeftLabel="All in" />);
    expect(byId("pick-select-empty")!.textContent).toBe("All in");
    await type("x");
    expect(byId("pick-select-empty")).toBeNull();
    expect(list()).toContain("No employees match filters");
    await type("");
    await filter("division", "d-1");
    expect(byId("pick-select-empty")).toBeNull();
  });
});

describe("mass assessment, step 2 (HRP-1409)", () => {
  const dialog = (open: boolean) => (
    <MassCreateDialog open={open} onOpenChange={() => {}} onCreated={() => {}} />
  );
  const search = () => byId("assessments-mass-input-search") as HTMLInputElement;

  it("finds by text, keeps it through Back, forgets it once closed", async () => {
    await render(dialog(true));
    await setValue(byId("assessments-mass-input-title") as HTMLInputElement, "Q1");
    await click("assessments-mass-btn-next-1");
    await type("weld", "assessments-mass");
    expect(byId("assessments-mass-row-ann")).toBeNull();
    await click("assessments-mass-checkbox-select-all");
    await click("assessments-mass-btn-next-2");
    await act(async () =>
      [...document.querySelectorAll("button")].find((b) => b.textContent === "Back")!.click(),
    );
    expect(search().value).toBe("weld");
    await click("assessments-mass-btn-next-2");
    post.mockResolvedValue({ created_count: 1, requested_count: 1 });
    await click("assessments-mass-btn-submit");
    expect(post.mock.calls[0][1].employee_ids).toEqual(["bob"]);
    await render(dialog(false));
    await wait(50);
    await render(dialog(true));
    expect(search().value).toBe("");
    expect(byId("assessments-mass-selected-count")!.textContent).toBe("0 selected");
  });
});
