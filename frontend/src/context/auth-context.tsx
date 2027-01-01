"use client";

import {
  createContext,
  Fragment,
  useCallback,
  useContext,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
} from "react";
import { useRouter } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { hasUnsavedChanges } from "@/hooks/use-unsaved-changes-guard";
import { ApiError } from "@/lib/api";
import type { TenantInfo, User } from "@/lib/types";
import {
  fetchCurrentUser,
  fetchUserTenants,
  isAuthenticated,
  logout,
  switchTenant as doSwitchTenant,
} from "@/lib/auth";
import {
  normalizeLocale,
  readLocaleCookie,
  setLocaleCookie,
} from "@/i18n/config";

interface AuthContextValue {
  user: User | null;
  tenants: TenantInfo[];
  loading: boolean;
  /** Reads the account again; false when it could not be read. */
  refresh: () => Promise<boolean>;
  switchTenant: (tenantId: string) => Promise<void>;
  signOut: () => void;
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  tenants: [],
  loading: true,
  refresh: async () => false,
  switchTenant: async () => {},
  signOut: () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [tenants, setTenants] = useState<TenantInfo[]>([]);
  const [loading, setLoading] = useState(true);
  // Whether `user` is set, for `refresh`: it must not change with the user.
  const signedIn = useRef(false);
  const router = useRouter();
  const t = useTranslations("common");
  const locale = useLocale();

  const refresh = useCallback(async () => {
    if (!isAuthenticated()) {
      signedIn.current = false;
      setUser(null);
      setTenants([]);
      setLoading(false);
      document.cookie =
        "has_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
      router.replace("/login");
      return false;
    }
    try {
      const [u, tenantList] = await Promise.all([
        fetchCurrentUser(),
        fetchUserTenants(),
      ]);
      signedIn.current = true;
      setUser(u);
      setTenants(tenantList);
      return true;
    } catch (err) {
      // Don't clear auth state on aborted fetches — when a client-side
      // navigation (router.push) tears down the current page mid-fetch,
      // Chromium rejects the in-flight request as a plain TypeError
      // "Failed to fetch" rather than the canonical AbortError. Either
      // shape just means "this caller went away", not "the user is
      // logged out", so we leave the auth state alone.
      const isAbort =
        (err instanceof DOMException && err.name === "AbortError") ||
        (err instanceof TypeError && /fetch/i.test(err.message));
      if (isAbort) return false;
      // HRP-1363: a page that asks again (Coverage, the profile) keeps what is
      // typed in it when the server fails: only a 401 ends a loaded session.
      const expired = err instanceof ApiError && err.status === 401;
      if (signedIn.current && !expired) return false;
      signedIn.current = false;
      setUser(null);
      setTenants([]);
      document.cookie =
        "has_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
      router.replace("/login");
      return false;
    } finally {
      setLoading(false);
    }
  }, [router]);

  const switchTenant = useCallback(
    async (tenantId: string) => {
      await doSwitchTenant(tenantId);
      // Full page reload to reset all cached data for the new tenant
      window.location.href = "/dashboard";
    },
    [],
  );

  useEffect(() => {
    refresh();
  }, [refresh]);

  // HRP-1357: the switch remounts the page (key={locale} below). With
  // unsaved input (e.g. a password typed before saving the profile's
  // language) ask first; "stay" leaves the cookie alone, and the account
  // language applies on the next load or account refresh. An effect event,
  // so a locale change (new `t`) does not re-run the sync with a stale user.
  const mayRemount = useEffectEvent(
    () => !hasUnsavedChanges() || window.confirm(t("changeLanguageUnsavedConfirm")),
  );

  // i18n (F1): reconcile the account's language into the device cookie.
  // SSR resolves the locale from the NEXT_LOCALE cookie only (Bearer
  // auth — the server never sees the user), so once the user is known,
  // an account-level preference (User.language, else Tenant.default_locale)
  // that differs from the cookie wins: the choice follows the account
  // across devices. Users without an account preference keep the
  // cookie's Accept-Language-derived value. No loop: after the refresh
  // the cookie equals the preference, so the effect no-ops.
  useEffect(() => {
    if (!user) return;
    const desired = normalizeLocale(
      user.language || user.tenant_default_locale,
    );
    if (!desired) return;
    if (readLocaleCookie() === desired) return;
    if (!mayRemount()) return;
    setLocaleCookie(desired);
    router.refresh();
  }, [user, router]);

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center">
        <div className="text-muted-foreground">{t("loading")}</div>
      </div>
    );
  }

  if (!user) {
    return null;
  }

  return (
    <AuthContext.Provider
      value={{ user, tenants, loading, refresh, switchTenant, signOut: logout }}
    >
      {/* HRP-1357: a language change (the switcher or the reconcile effect
          above) remounts the page, so data fetched on the client - default
          stage names among it - is read again in the new language;
          router.refresh() alone re-renders the strings but keeps that data. */}
      <Fragment key={locale}>{children}</Fragment>
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
