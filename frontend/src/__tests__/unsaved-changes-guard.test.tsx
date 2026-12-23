// @vitest-environment jsdom
//
// HRP-1357 — the unsaved-changes guard: a beforeunload listener calling
// preventDefault() while dirty, visible to hasUnsavedChanges() (asked by
// the language switcher and the account-language sync before a remount).

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  hasUnsavedChanges,
  useUnsavedChangesGuard,
} from "@/hooks/use-unsaved-changes-guard";

function Editor({ dirty }: { dirty: boolean }) {
  useUnsavedChangesGuard(dirty);
  return null;
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  container.remove();
});

describe("useUnsavedChangesGuard", () => {
  it("guards only while dirty and mounted", () => {
    act(() => root.render(<Editor dirty={false} />));
    expect(hasUnsavedChanges()).toBe(false);

    act(() => root.render(<Editor dirty />));
    expect(hasUnsavedChanges()).toBe(true);

    act(() => root.render(<Editor dirty={false} />));
    expect(hasUnsavedChanges()).toBe(false);

    act(() => root.render(<Editor dirty />));
    act(() => root.unmount());
    expect(hasUnsavedChanges()).toBe(false);
  });

  it("makes the browser ask on unload while dirty", () => {
    act(() => root.render(<Editor dirty />));
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(true);
    act(() => root.unmount());
  });
});
