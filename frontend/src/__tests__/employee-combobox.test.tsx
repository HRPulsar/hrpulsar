// @vitest-environment jsdom
//
// HRP-1409: the employee of a new assessment and of a new development plan is
// searched for on the server, and the two dialogs prefill from the pick.

import { NextIntlClientProvider } from "next-intl";
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Employee } from "@/lib/types";

const { get, post, user, router, nav, toast } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  user: {
    id: "u-1",
    roles: ["admin"],
    sections: { development: "manage", assessments: "manage" } as Record<string, string>,
  },
  router: { replace: vi.fn(), push: vi.fn() },
  nav: { params: new URLSearchParams() },
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));
vi.mock("sonner", () => ({ toast }));
vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(public status: number) {
      super("refused");
    }
  },
  api: { get, post },
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user, loading: false }) }));
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/",
  useSearchParams: () => nav.params,
}));
vi.mock("@/components/ui/select", () => import("./native-select-mock"));

const { ApiError } = (await import("@/lib/api")) as unknown as {
  ApiError: new (status: number) => Error;
};
const { EmployeeCombobox } = await import("@/components/employee-combobox");
const AssessmentsPage = (await import("@/app/(dashboard)/assessments/page")).default;
const DevelopmentPage = (await import("@/app/(dashboard)/development/page")).default;

// jsdom has no layout; cmdk observes and scrolls its list.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
};
Element.prototype.scrollIntoView = vi.fn();

const person = (id: string, over: object = {}) =>
  ({
    id,
    user_name: `Name ${id}`,
    user_email: `${id}@example.com`,
    position_title: "Welder",
    position_id: `p-${id}`,
    division_id: `d-${id}`,
    ...over,
  }) as unknown as Employee;
const ANN = person("ann");
const BOB = person("bob");
/** On nobody's first page: only `/employees/zed` knows them. */
const ZED = person("zed", { status: "terminated" });

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
};

/** Answers `/employees?` by its `q`. */
let search: (q: string, params: URLSearchParams) => unknown;
/** Overrides for any other url. */
let answers: Record<string, unknown>;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.clearAllMocks();
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  nav.params = new URLSearchParams();
  user.roles = ["admin"];
  user.sections = { development: "manage", assessments: "manage" };
  search = () => ({ items: [ANN, BOB], total: 2 });
  answers = {
    "/employees/zed": ZED,
    "/divisions": [
      { id: "d-ann", manager_id: "boss", parent_id: null, children: [] },
      { id: "d-bob", manager_id: null, parent_id: null, children: [] },
    ],
    "/positions/p-ann": { specialization_id: "s-ann", grade_id: "g-ann" },
    "/positions/p-bob": { specialization_id: "s-bob", grade_id: "g-bob" },
  };
  get.mockImplementation(async (url: string) => {
    if (url.startsWith("/employees?")) {
      const params = new URLSearchParams(url.split("?")[1]);
      return search(params.get("q") ?? "", params);
    }
    if (url in answers) return answers[url];
    if (url.startsWith("/assessments-grouped")) return { items: [], total: 0 };
    if (url.startsWith("/grade-system")) return [{ id: "g-ann" }, { id: "g-bob" }];
    return [];
  });
  post.mockResolvedValue({ id: "new", criteria_type: "competences" });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  vi.useRealTimers();
  act(() => root.unmount());
  container.remove();
});

const wait = (ms = 20) => act(async () => void (await new Promise((r) => setTimeout(r, ms))));
const DEBOUNCE = 250;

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
const click = async (id: string) => {
  await act(async () => byId(id)!.click());
  await wait();
};
async function type(id: string, value: string) {
  const el = byId(id) as HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
const queries = () =>
  get.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.startsWith("/employees?"))
    .map((url) => new URLSearchParams(url.split("?")[1]));
const options = (field: string) =>
  [...document.querySelectorAll<HTMLElement>(`[data-testid^="${field}-option-"]`)].map(
    (el) => el.querySelector(".truncate")!.textContent,
  );
const status = (field: string) => byId(`${field}-status`)!.textContent;
const failing = (status = 500) => {
  const down = Promise.reject(new ApiError(status));
  down.catch(() => {});
  return down;
};

describe("employee combobox", () => {
  const onPick = vi.fn();
  function Field({ start = null, disabled }: { start?: Employee | null; disabled?: boolean }) {
    const [value, setValue] = useState(start);
    return (
      <EmployeeCombobox
        value={value}
        onValueChange={(e) => {
          onPick(e);
          setValue(e);
        }}
        placeholder="Select employee"
        disabled={disabled}
        data-testid="who"
      />
    );
  }

  it("asks for nobody until opened, then for the first 50 active or on leave", async () => {
    await render(<Field />);
    expect(queries()).toHaveLength(0);
    expect(byId("who")!.textContent).toBe("Select employee");
    await click("who");
    expect(queries()).toHaveLength(1);
    expect(queries()[0].getAll("status")).toEqual(["active", "on_leave"]);
    expect(queries()[0].get("limit")).toBe("50");
    expect(queries()[0].has("q")).toBe(false);
    expect(options("who")).toEqual(["Name ann", "Name bob"]);
  });

  it("searches on the server once the typing stops", async () => {
    search = (q) => ({ items: q === "zed" ? [ZED] : [ANN, BOB] });
    await render(<Field />);
    await click("who");
    vi.useFakeTimers();
    const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await type("who-search", "ze");
    await pass(199);
    await type("who-search", " zed ");
    await pass(199);
    expect(queries()).toHaveLength(1);
    // The previous answer is off the screen, so Enter cannot pick from it.
    expect(options("who")).toEqual([]);
    expect(status("who")).toBe("Loading...");
    await pass(1);
    vi.useRealTimers();
    await wait();
    expect(queries().map((q) => q.get("q"))).toEqual([null, "zed"]);
    expect(options("who")).toEqual(["Name zed"]);
    await act(async () => {
      byId("who-search")!.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    });
    await wait();
    expect(onPick).toHaveBeenCalledExactlyOnceWith(ZED);
    expect(byId("who")!.textContent).toBe("Name zed");
  });

  it("drops an answer that comes after a later one", async () => {
    const slow = deferred<unknown>();
    search = (q) => (q === "a" ? slow.promise : { items: q ? [BOB] : [] });
    await render(<Field />);
    await click("who");
    await type("who-search", "a");
    await wait(DEBOUNCE);
    await type("who-search", "bob");
    await wait(DEBOUNCE);
    expect(options("who")).toEqual(["Name bob"]);
    await act(async () => slow.resolve({ items: [ANN] }));
    await wait();
    expect(options("who")).toEqual(["Name bob"]);
  });

  it.each([
    ["finds nobody", () => ({ items: [], total: 0 }), "No results"],
    ["fails", failing, "Could not load data."],
  ])("says so when the search %s, and goes on working", async (_, answer, text) => {
    search = (q) => (q === "x" ? answer() : { items: [ANN], total: 1 });
    await render(<Field />);
    await click("who");
    expect(status("who")).toBe("");
    // One live region throughout: a mounted-with-its-text one is not read out.
    const region = byId("who-status");
    expect(region!.getAttribute("role")).toBe("status");
    await type("who-search", "x");
    await wait(DEBOUNCE);
    expect(byId("who-status")).toBe(region);
    expect(status("who")).toBe(text);
    await type("who-search", "ann");
    await wait(DEBOUNCE);
    expect(status("who")).toBe("");
    expect(options("who")).toEqual(["Name ann"]);
  });

  it("says how many more there are than it shows", async () => {
    search = () => ({ items: [ANN, BOB], total: 700 });
    await render(<Field />);
    await click("who");
    expect(status("who")).toBe("Showing 2 of 700, refine the search");
  });

  it("tells namesakes apart by position", async () => {
    search = () => ({
      items: [
        person("a", { user_name: "Ann Lee" }),
        person("b", { user_name: "Ann Lee", position_title: "Cook" }),
        person("c", { user_name: "Ann Lee", position_title: null }),
      ],
      total: 3,
    });
    await render(<Field />);
    await click("who");
    expect(["a", "b", "c"].map((id) => byId(`who-option-${id}`)!.textContent)).toEqual([
      "Ann LeeWelder",
      "Ann LeeCook",
      "Ann Lee",
    ]);
  });

  it("points a screen reader at the list and names it", async () => {
    await render(<Field />);
    await click("who");
    const controls = byId("who")!.getAttribute("aria-controls");
    expect(controls && document.getElementById(controls)).toBeTruthy();
    expect(document.querySelector("[role=listbox]")!.getAttribute("aria-label")).toBe("Employee");
  });

  it("names a person by email, then by position, when the name is blank", async () => {
    search = () => ({
      items: [person("a", { user_name: " " }), person("b", { user_name: null, user_email: null })],
    });
    await render(<Field />);
    await click("who");
    expect(options("who")).toEqual(["a@example.com", "Welder"]);
    expect(byId("who-option-b")!.textContent).toBe("Welder");
    await click("who-option-b");
    expect(byId("who")!.textContent).toBe("Welder");
  });

  it("shows the chosen one though the list does not have them", async () => {
    await render(<Field start={ZED} />);
    expect(byId("who")!.textContent).toBe("Name zed");
    await click("who");
    expect(byId("who")!.textContent).toBe("Name zed");
  });

  it("choosing the same person again changes nothing", async () => {
    await render(<Field start={ANN} />);
    await click("who");
    await click("who-option-ann");
    expect(onPick).not.toHaveBeenCalled();
    expect(byId("who")!.getAttribute("aria-expanded")).toBe("false");
  });

  it("disabled, it shows the name and does not open", async () => {
    await render(<Field start={ANN} disabled />);
    await click("who");
    expect(byId("who")!.textContent).toBe("Name ann");
    expect(byId("who-search")).toBeNull();
    expect(queries()).toHaveLength(0);
  });

  it("opens with an empty search again", async () => {
    await render(<Field />);
    await click("who");
    await type("who-search", "ann");
    await wait(DEBOUNCE);
    await click("who-option-ann");
    await click("who");
    expect((byId("who-search") as HTMLInputElement).value).toBe("");
    expect(queries().at(-1)!.has("q")).toBe(false);
  });
});

async function pick(field: string, id: string) {
  await click(field);
  await click(`${field}-option-${id}`);
}
const value = (id: string) => (byId(id) as HTMLInputElement).value;
const selected = (id: string) => byId(id)!.closest("select")!.value;
const closeDialog = async () => {
  await act(async () => {
    document.activeElement!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
  });
  await wait();
};

/** A manager with the employees section closed: no card, but the directory. */
function directoryOnly() {
  user.roles = ["manager"];
  user.sections.employees = "none";
  answers["/employees/zed"] = failing(404);
  const crowd = Array.from({ length: 500 }, (_, i) => person(`x-${i}`));
  search = (_, params) =>
    params.get("skip") === "500" ? { items: [ZED], total: 1200 } : { items: crowd, total: 1200 };
}

describe("a new assessment", () => {
  const WHO = "assessments-modal-create-select-employee";
  const TITLE = "assessments-modal-create-input-title";
  const TYPE = "assessments-modal-create-select-type";
  const SUBMIT = "assessments-modal-create-btn-submit";
  const open = async () => {
    await click("assessments-btn-create");
    await click("assessments-modal-mode-btn-single");
  };

  it("takes its title and type from each employee picked, a typed title aside", async () => {
    await render(<AssessmentsPage />);
    expect(queries()).toHaveLength(0);
    await open();
    await pick(WHO, "ann");
    expect(value(TITLE)).toBe("Competence assessment — Name ann");
    expect(selected(TYPE)).toBe("180");
    await pick(WHO, "bob");
    expect(value(TITLE)).toBe("Competence assessment — Name bob");
    expect(selected(TYPE)).toBe("self");
    await type(TITLE, "Mine");
    await pick(WHO, "ann");
    expect(value(TITLE)).toBe("Mine");
    await click(SUBMIT);
    expect(post.mock.calls[0][1]).toMatchObject({ employee_id: "ann", title: "Mine", type_code: "180" });
  });

  it("a slow prefill of the previous employee does not land on the next one", async () => {
    const first = deferred<unknown>();
    const second = deferred<unknown>();
    const tree = answers["/divisions"];
    const queue = [first.promise, second.promise];
    Object.defineProperty(answers, "/divisions", { get: () => queue.shift(), enumerable: true });
    await render(<AssessmentsPage />);
    await open();
    await pick(WHO, "ann");
    await pick(WHO, "bob");
    await act(async () => second.resolve(tree));
    await act(async () => first.resolve(tree));
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name bob");
    expect(value(TITLE)).toBe("Competence assessment — Name bob");
    expect(selected(TYPE)).toBe("self");
  });

  it("cannot be created for the next employee until their type is known", async () => {
    // The first read of the tree fails, so the second pick asks again.
    const divisions = answers["/divisions"];
    answers["/divisions"] = failing();
    await render(<AssessmentsPage />);
    await open();
    await type(TITLE, "Mine");
    await pick(WHO, "bob");
    expect((byId(SUBMIT) as HTMLButtonElement).disabled).toBe(false);
    const tree = deferred<unknown>();
    answers["/divisions"] = tree.promise;
    await pick(WHO, "ann");
    expect((byId(SUBMIT) as HTMLButtonElement).disabled).toBe(true);
    // Not "choose an employee": one is chosen.
    expect(byId(SUBMIT)!.textContent).toBe("Loading...");
    expect(byId(SUBMIT)!.title).toBe("");
    await act(async () => tree.resolve(divisions));
    await wait();
    expect((byId(SUBMIT) as HTMLButtonElement).disabled).toBe(false);
    expect(selected(TYPE)).toBe("180");
  });

  it("asks for no title while the one from the first pick is on its way", async () => {
    answers["/divisions"] = new Promise(() => {});
    await render(<AssessmentsPage />);
    await open();
    await pick(WHO, "ann");
    expect(value(TITLE)).toBe("");
    expect(byId(SUBMIT)!.textContent).toBe("Loading...");
    expect(byId(SUBMIT)!.title).toBe("");
  });

  it("warns about an employee with no position", async () => {
    search = () => ({ items: [ANN, person("new", { position_title: null })] });
    await render(<AssessmentsPage />);
    await open();
    await pick(WHO, "ann");
    expect(byId("assessments-modal-create-no-position")).toBeNull();
    await pick(WHO, "new");
    expect(byId("assessments-modal-create-no-position")).not.toBeNull();
  });

  it("a deep link shows an employee who is on no list, dismissed included", async () => {
    nav.params = new URLSearchParams("create=1&employee_id=zed");
    await render(<AssessmentsPage />);
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name zed");
    expect(value(TITLE)).toBe("Competence assessment — Name zed");
    await click(SUBMIT);
    expect(post.mock.calls[0][1]).toMatchObject({ employee_id: "zed" });
  });

  it("a deep link opens for a manager who has the directory only", async () => {
    nav.params = new URLSearchParams("create=1&employee_id=zed");
    directoryOnly();
    await render(<AssessmentsPage />);
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name zed");
    // Found on the second of three pages: the third is not asked for.
    expect(queries()).toHaveLength(2);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("a deep link to somebody on neither says so and stops", async () => {
    nav.params = new URLSearchParams("create=1&employee_id=zed");
    answers["/employees/zed"] = failing(404);
    await render(<AssessmentsPage />);
    await wait();
    expect(queries()).toHaveLength(1);
    expect(toast.error).toHaveBeenCalledOnce();
    expect(byId(WHO)).toBeNull();
  });

  it.each([
    ["arrives", () => ZED],
    ["fails", () => Promise.reject(new Error("down"))],
  ])("a deep link that %s late leaves the dialog opened meanwhile alone", async (_, answer) => {
    nav.params = new URLSearchParams("create=1&employee_id=zed");
    const slow = deferred<unknown>();
    answers["/employees/zed"] = slow.promise;
    await render(<AssessmentsPage />);
    await open();
    await pick(WHO, "ann");
    await act(async () => slow.resolve(answer()));
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name ann");
    expect(value(TITLE)).toBe("Competence assessment — Name ann");
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("opens blank the second time", async () => {
    await render(<AssessmentsPage />);
    await open();
    await pick(WHO, "ann");
    await closeDialog();
    await open();
    expect(byId(WHO)!.textContent).toBe("Select employee");
    expect(value(TITLE)).toBe("");
  });
});

describe("a new development plan", () => {
  const WHO = "development-create-employee";
  const SPEC = "development-create-specialization";
  const SUBMIT = "development-create-submit";
  const LINK = "create=1&employee_id=zed";
  beforeEach(() => {
    answers["/dictionaries/specialization"] = ["ann", "bob"].map((id) => ({
      id: `s-${id}`,
      title: id,
      is_active: true,
    }));
  });

  it("takes specialization and grade from each employee picked", async () => {
    await render(<DevelopmentPage />);
    expect(queries()).toHaveLength(0);
    await click("development-btn-create");
    await pick(WHO, "ann");
    expect(selected(SPEC)).toBe("s-ann");
    await pick(WHO, "bob");
    expect(selected(SPEC)).toBe("s-bob");
    await type("development-create-title", "Plan");
    await click(SUBMIT);
    expect(post.mock.calls[0][1]).toMatchObject({
      employee_id: "bob",
      specialization_id: "s-bob",
      grade_id: "g-bob",
    });
  });

  it("a slow prefill of the previous employee does not land on the next one", async () => {
    const slow = deferred<unknown>();
    const position = answers["/positions/p-ann"];
    answers["/positions/p-ann"] = slow.promise;
    await render(<DevelopmentPage />);
    await click("development-btn-create");
    await pick(WHO, "ann");
    await pick(WHO, "bob");
    await act(async () => slow.resolve(position));
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name bob");
    expect(selected(SPEC)).toBe("s-bob");
    await type("development-create-title", "Plan");
    await click(SUBMIT);
    expect(post.mock.calls[0][1]).toMatchObject({ employee_id: "bob", grade_id: "g-bob" });
  });

  it("a deep link shows an employee who is on no list, free to change", async () => {
    nav.params = new URLSearchParams(LINK);
    await render(<DevelopmentPage />);
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name zed");
    expect((byId(WHO) as HTMLButtonElement).disabled).toBe(false);
  });

  it("from an assessment the employee is locked; a plain Create after it is blank and free", async () => {
    nav.params = new URLSearchParams(`${LINK}&assessment_id=a-1&competence_ids=c-1`);
    answers["/assessments/a-1"] = { competences: [] };
    await render(<DevelopmentPage />);
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name zed");
    expect((byId(WHO) as HTMLButtonElement).disabled).toBe(true);
    await closeDialog();
    await click("development-btn-create");
    expect(byId(WHO)!.textContent).toBe("Select employee");
    await pick(WHO, "ann");
    await type("development-create-title", "Plan");
    await click(SUBMIT);
    expect(post.mock.calls[0][1]).toMatchObject({ employee_id: "ann", specialization_id: "s-ann" });
    expect(post.mock.calls[0][1]).not.toHaveProperty("assessment_id");
  });

  it("from an assessment it opens for a manager who has the directory only", async () => {
    nav.params = new URLSearchParams(`${LINK}&assessment_id=a-1&competence_ids=c-1`);
    answers["/assessments/a-1"] = { competences: [] };
    directoryOnly();
    await render(<DevelopmentPage />);
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name zed");
    expect(toast.error).not.toHaveBeenCalled();
    await click(SUBMIT);
    expect(post.mock.calls[0][1]).toMatchObject({ employee_id: "zed", assessment_id: "a-1" });
  });

  it.each([
    ["the employee arrives", "/employees/zed", () => ZED],
    ["the employee fails", "/employees/zed", () => Promise.reject(new Error("down"))],
    ["the assessment arrives", "/assessments/a-1", () => ({ competences: [] })],
  ])("a deep link where %s late leaves the dialog opened meanwhile alone", async (_, url, answer) => {
    nav.params = new URLSearchParams(`${LINK}&assessment_id=a-1&competence_ids=c-1`);
    answers["/assessments/a-1"] = { competences: [] };
    const slow = deferred<unknown>();
    answers[url] = slow.promise;
    await render(<DevelopmentPage />);
    // Not open half filled either: the late answer would wipe what was typed.
    expect(byId(WHO)).toBeNull();
    await click("development-btn-create");
    await pick(WHO, "ann");
    await type("development-create-title", "Mine");
    await act(async () => slow.resolve(answer()));
    await wait();
    expect(byId(WHO)!.textContent).toBe("Name ann");
    expect((byId(WHO) as HTMLButtonElement).disabled).toBe(false);
    expect(value("development-create-title")).toBe("Mine");
    expect(toast.error).not.toHaveBeenCalled();
  });

  it.each([
    ["the position", "/positions/p-ann"],
    ["its grades", "/grade-system/specializations/s-ann/grades?include_id=g-ann"],
  ])("cannot be created until %s is known", async (_, url) => {
    const position = { specialization_id: "s-ann", grade_id: "g-ann" };
    const slow = deferred<unknown>();
    answers[url] = slow.promise;
    await render(<DevelopmentPage />);
    await click("development-btn-create");
    await pick(WHO, "ann");
    const submit = byId(SUBMIT) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(submit.textContent).toBe("Loading...");
    await act(async () => slow.resolve(url.startsWith("/positions") ? position : [{ id: "g-ann" }]));
    await wait();
    expect(submit.disabled).toBe(false);
  });

  it("can be created once the position fails to load or a specialization is chosen by hand", async () => {
    answers["/positions/p-ann"] = failing();
    answers["/positions/p-bob"] = new Promise(() => {});
    await render(<DevelopmentPage />);
    await click("development-btn-create");
    const submit = byId(SUBMIT) as HTMLButtonElement;
    await pick(WHO, "ann");
    expect(submit.disabled).toBe(false);
    await pick(WHO, "bob");
    expect(submit.disabled).toBe(true);
    const spec = byId(SPEC)!.closest("select")!;
    await act(async () => {
      spec.value = "s-ann";
      spec.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await wait();
    expect(submit.disabled).toBe(false);
  });

  it("Cancel drops the deep link too: the next plan leaves the user on the list", async () => {
    nav.params = new URLSearchParams(LINK);
    await render(<DevelopmentPage />);
    await wait();
    const cancel = [...document.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!;
    await act(async () => cancel.click());
    await wait();
    await click("development-btn-create");
    await pick(WHO, "ann");
    await type("development-create-title", "Plan");
    await click(SUBMIT);
    expect(post).toHaveBeenCalledOnce();
    expect(router.push).not.toHaveBeenCalled();
  });

  it("opens blank the second time", async () => {
    await render(<DevelopmentPage />);
    await click("development-btn-create");
    await pick(WHO, "ann");
    await closeDialog();
    await click("development-btn-create");
    expect(byId(WHO)!.textContent).toBe("Select employee");
    expect(selected(SPEC)).toBe("");
  });
});

describe.each([
  ["assessment", AssessmentsPage],
  ["development plan", DevelopmentPage],
])("a deep link to a new %s", (_, Page) => {
  beforeEach(() => {
    nav.params = new URLSearchParams("create=1&employee_id=zed");
  });

  it("reads no directory when the card fails for another reason than 404", async () => {
    answers["/employees/zed"] = failing(500);
    await render(<Page />);
    await wait();
    expect(queries()).toEqual([]);
    expect(toast.error).toHaveBeenCalledOnce();
  });

  it("stops reading the directory, silently, once the user has left", async () => {
    directoryOnly();
    const first = deferred<unknown>();
    search = () => first.promise;
    await render(<Page />);
    await wait();
    expect(queries()).toHaveLength(1);
    await render(null);
    await act(async () => first.resolve({ items: [ANN], total: 700 }));
    await wait();
    expect(queries()).toHaveLength(1);
    expect(toast.error).not.toHaveBeenCalled();
  });
});
