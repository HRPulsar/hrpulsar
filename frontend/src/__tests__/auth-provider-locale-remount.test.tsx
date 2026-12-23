// @vitest-environment jsdom
//
// HRP-1357 — the backend names untouched default funnel stages in the
// request's language, and the pages fetch them on the client by id. A
// language change only ran router.refresh(), so the strings switched while
// the fetched data kept the old language until the next navigation. The
// signed-in subtree is keyed by locale: a change remounts it (its effects
// fetch again), and the AuthProvider itself stays - no second /auth/me.

import { NextIntlClientProvider } from "next-intl";
import { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

// One router object, as Next gives: AuthProvider's effects depend on it.
const router = { refresh: vi.fn(), replace: vi.fn(), push: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

let accountLanguage: string | null = null;
const fetchCurrentUser = vi.fn(() =>
  Promise.resolve({ id: "u-1", language: accountLanguage, tenant_default_locale: null }),
);
vi.mock("@/lib/auth", () => ({
  fetchCurrentUser: () => fetchCurrentUser(),
  fetchUserTenants: () => Promise.resolve([]),
  isAuthenticated: () => true,
  logout: vi.fn(),
  switchTenant: vi.fn(),
}));

const { AuthProvider } = await import("@/context/auth-context");
const { useUnsavedChangesGuard } = await import("@/hooks/use-unsaved-changes-guard");

let mounts = 0;
function Page() {
  useEffect(() => {
    mounts += 1;
  }, []);
  return <div data-testid="page" />;
}

let container: HTMLDivElement;
let root: Root;

function EditingPage() {
  useUnsavedChangesGuard(true);
  return <div data-testid="page" />;
}

async function render(locale: string, page = <Page />) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale={locale} messages={enMessages}>
        <AuthProvider>{page}</AuthProvider>
      </NextIntlClientProvider>,
    );
  });
}

const localeCookie = () => document.cookie.match(/NEXT_LOCALE=(\w+)/)?.[1];

beforeEach(() => {
  mounts = 0;
  accountLanguage = null;
  window.__ENV__ = { NEXT_PUBLIC_AVAILABLE_LOCALES: "de,en" };
  document.cookie = "NEXT_LOCALE=en; path=/";
  fetchCurrentUser.mockClear();
  router.refresh.mockClear();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  delete window.__ENV__;
});

describe("AuthProvider on a language change", () => {
  it("remounts the page so it fetches again, without reloading the user", async () => {
    await render("en");
    expect(container.querySelector('[data-testid="page"]')).not.toBeNull();
    expect(mounts).toBe(1);

    await render("en");
    expect(mounts).toBe(1);

    await render("de");
    expect(mounts).toBe(2);
    expect(fetchCurrentUser).toHaveBeenCalledTimes(1);
  });
});

describe("AuthProvider account-language sync and unsaved input", () => {
  it("switches to the account language at once when nothing is unsaved", async () => {
    accountLanguage = "de";
    const confirm = vi.spyOn(window, "confirm");
    await render("en");
    expect(confirm).not.toHaveBeenCalled();
    expect(localeCookie()).toBe("de");
    expect(router.refresh).toHaveBeenCalledTimes(1);
  });

  it("asks first with unsaved input; staying keeps the page and the cookie", async () => {
    accountLanguage = "de";
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await render("en", <EditingPage />);
    expect(confirm).toHaveBeenCalledWith(
      enMessages.common.changeLanguageUnsavedConfirm,
    );
    expect(localeCookie()).toBe("en");
    expect(router.refresh).not.toHaveBeenCalled();
  });

  it("does not undo a header switch on the locale change", async () => {
    // The header switch writes the cookie (and the account) without
    // reloading the user, so the loaded user still says "en". The new
    // locale must not re-run the sync with that stale value.
    accountLanguage = "en";
    await render("en");
    document.cookie = "NEXT_LOCALE=de; path=/";
    await render("de");
    expect(localeCookie()).toBe("de");
    expect(router.refresh).not.toHaveBeenCalled();
  });
});
