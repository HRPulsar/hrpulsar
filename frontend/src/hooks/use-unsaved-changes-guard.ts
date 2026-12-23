"use client";

import { useEffect } from "react";

/**
 * Unsaved-changes guard (HRP-1357).
 *
 * Contract: a guard is a `beforeunload` listener that calls
 * `preventDefault()` while the page holds unsaved input. The browser then
 * asks on reload, tab close and full navigation, and `hasUnsavedChanges()`
 * sees it before a language change remounts the page (the header switcher
 * and the account-language sync in AuthProvider). A guard that only
 * returns a string or sets `onbeforeunload` is invisible to that check —
 * register guards through this hook.
 */
export function useUnsavedChangesGuard(dirty: boolean): void {
  useEffect(() => {
    if (!dirty) return;
    function guard(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = "";
    }
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty]);
}

/** True while a mounted guard holds unsaved input. */
export function hasUnsavedChanges(): boolean {
  const probe = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(probe);
  return probe.defaultPrevented;
}
