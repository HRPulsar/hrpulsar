// @vitest-environment jsdom
//
// HRP-1257: a plan opened by a deep link is named after the employee,
// whichever screen sent the link - an assessment's growth zones, the
// coverage drawer (same link) or the employee card.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const { get, post, user, router, nav } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  user: { id: "u-1", roles: ["admin"], sections: { development: "manage" } },
  router: { replace: vi.fn(), push: vi.fn() },
  nav: { params: new URLSearchParams() },
}));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: { get, post },
}));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user, loading: false }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/development",
  useSearchParams: () => nav.params,
}));

const Page = (await import("@/app/(dashboard)/development/page")).default;

const CARD = "create=1&employee_id=e-1";
const ASSESSMENT = `${CARD}&assessment_id=a-1&competence_ids=c-1`;
const LONG = "N".repeat(200);

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.clearAllMocks();
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

async function openWith(
  query: string,
  { name = "Ann Lee", assessmentFails = false } = {},
) {
  nav.params = new URLSearchParams(query);
  post.mockResolvedValue({ id: "p-1" });
  get.mockImplementation((url: string) => {
    if (url === "/employees/e-1")
      return Promise.resolve({ id: "e-1", user_name: name, user_email: "ann@example.com" });
    if (url === "/assessments/a-1")
      return assessmentFails
        ? Promise.reject(new Error("down"))
        : Promise.resolve({
            title: "Q3 review",
            competences: [{ competence_id: "c-1", skill_level_id: "sl-2" }],
          });
    return Promise.resolve([]);
  });
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages} timeZone="UTC">
        <Page />
      </NextIntlClientProvider>,
    );
  });
  await settle();
  await settle();
}

const title = () =>
  document.querySelector<HTMLInputElement>('[data-testid="development-create-title"]')!
    .value;

async function submitted() {
  const button = document.querySelector<HTMLButtonElement>(
    '[data-testid="development-create-submit"]',
  )!;
  await act(async () => button.click());
  return post.mock.calls[0][1];
}

describe("the title a deep link fills in (HRP-1257)", () => {
  it("names the employee, not the assessment, and keeps the assessed levels", async () => {
    await openWith(ASSESSMENT);
    expect(title()).toBe("Development plan — Ann Lee");
    expect(await submitted()).toMatchObject({
      title: "Development plan — Ann Lee",
      assessment_id: "a-1",
      competences: [{ competence_id: "c-1", skill_level_id: "sl-2" }],
    });
  });

  it("falls back to the email when the name is blank", async () => {
    await openWith(ASSESSMENT, { name: " " });
    expect(title()).toBe("Development plan — ann@example.com");
  });

  it("keeps the name and drops the levels when the assessment does not load", async () => {
    await openWith(ASSESSMENT, { assessmentFails: true });
    expect(title()).toBe("Development plan — Ann Lee");
    expect((await submitted()).competences).toEqual([
      { competence_id: "c-1", skill_level_id: null },
    ]);
  });

  it.each([
    ["an assessment", ASSESSMENT],
    ["the employee card", CARD],
  ])("cuts the title from %s to the 100 characters the API takes", async (_, query) => {
    await openWith(query, { name: LONG });
    expect(title()).toBe(`Development plan — ${LONG}`.slice(0, 100));
  });

  it("names a plan from the employee card the same way", async () => {
    await openWith(CARD);
    expect(title()).toBe("Development plan — Ann Lee");
  });
});
