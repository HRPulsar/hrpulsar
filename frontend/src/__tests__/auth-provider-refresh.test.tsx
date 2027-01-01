// @vitest-environment jsdom
//
// HRP-1363 — `refresh()` of the auth context is called by pages that are
// already open: Coverage, the profile, the company, the section access. Any
// failure of it used to sign the person out and drop what was typed; only a
// 401 says the session is over. The first load has no profile to keep, so
// every failure there still leads to the login page.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { ApiError } from "@/lib/api";

const router = { refresh: vi.fn(), replace: vi.fn(), push: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const auth = vi.hoisted(() => ({
  fetchCurrentUser: vi.fn(),
  fetchUserTenants: vi.fn(),
  isAuthenticated: vi.fn(),
  logout: vi.fn(),
  switchTenant: vi.fn(),
}));
vi.mock("@/lib/auth", () => auth);

const { AuthProvider, useAuth } = await import("@/context/auth-context");

const USER = { id: "u-1", first_name: "Ann", language: null, tenant_default_locale: null };

/** What each further `refresh()` answered. */
let answers: boolean[] = [];

function Page() {
  const { user, tenants, refresh } = useAuth();
  return (
    <>
      <input data-testid="draft" />
      <output data-testid="who">{`${user?.first_name}:${tenants.length}`}</output>
      <button data-testid="again" onClick={async () => answers.push(await refresh())} />
    </>
  );
}

let container: HTMLDivElement;
let root: Root;

const byId = <T extends HTMLElement>(id: string) =>
  container.querySelector<T>(`[data-testid="${id}"]`);
const signedInCookie = () => document.cookie.includes("has_token=1");

async function render() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <AuthProvider>
          <Page />
        </AuthProvider>
      </NextIntlClientProvider>,
    );
  });
}

/** A loaded page with something typed in it, then one more `refresh()`. */
async function askAgain() {
  await render();
  byId<HTMLInputElement>("draft")!.value = "typed";
  await act(async () => byId("again")!.click());
}

beforeEach(() => {
  vi.resetAllMocks();
  answers = [];
  auth.fetchCurrentUser.mockResolvedValue(USER);
  auth.fetchUserTenants.mockResolvedValue([{ id: "t-1" }]);
  auth.isAuthenticated.mockReturnValue(true);
  document.cookie = "has_token=1; path=/";
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("refresh() with a loaded profile", () => {
  it.each([
    ["/auth/me", auth.fetchCurrentUser, new ApiError(500, "down")],
    ["/auth/tenants", auth.fetchUserTenants, new ApiError(500, "down")],
    ["a proxy", auth.fetchCurrentUser, new ApiError(502, "")],
    ["a body that is no JSON", auth.fetchCurrentUser, new SyntaxError("Unexpected token")],
    ["a refusal", auth.fetchCurrentUser, new ApiError(403, "no")],
    ["the network in Chromium", auth.fetchCurrentUser, new TypeError("Failed to fetch")],
    ["the network in Safari", auth.fetchCurrentUser, new TypeError("Load failed")],
  ])("keeps the page, the profile and the cookie when %s fails", async (_, call, error) => {
    call.mockResolvedValueOnce(call === auth.fetchCurrentUser ? USER : [{ id: "t-1" }]);
    call.mockRejectedValueOnce(error);
    await askAgain();
    expect(auth.fetchCurrentUser).toHaveBeenCalledTimes(2);
    expect(answers).toEqual([false]);
    expect(byId<HTMLInputElement>("draft")!.value).toBe("typed");
    expect(byId("who")!.textContent).toBe("Ann:1");
    expect(signedInCookie()).toBe(true);
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("answers true once the account is read", async () => {
    await askAgain();
    expect(answers).toEqual([true]);
  });

  it("signs out on a 401, a failure before it notwithstanding", async () => {
    auth.fetchCurrentUser
      .mockResolvedValueOnce(USER)
      .mockRejectedValueOnce(new ApiError(500, "down"))
      .mockRejectedValueOnce(new ApiError(401, "expired"));
    await askAgain();
    expect(router.replace).not.toHaveBeenCalled();
    await act(async () => byId("again")!.click());
    expect(answers).toEqual([false, false]);
    expect(byId("draft")).toBeNull();
    expect(signedInCookie()).toBe(false);
    expect(router.replace).toHaveBeenCalledWith("/login");
  });

  it("signs out when the token is gone", async () => {
    auth.isAuthenticated.mockReturnValueOnce(true).mockReturnValue(false);
    await askAgain();
    expect(byId("draft")).toBeNull();
    expect(signedInCookie()).toBe(false);
    expect(router.replace).toHaveBeenCalledWith("/login");
  });
});

describe("the first load", () => {
  it.each([401, 500])("leads to the login page on a %i", async (status) => {
    auth.fetchCurrentUser.mockRejectedValue(new ApiError(status, "no"));
    await render();
    expect(byId("draft")).toBeNull();
    expect(signedInCookie()).toBe(false);
    expect(router.replace).toHaveBeenCalledWith("/login");
  });
});
