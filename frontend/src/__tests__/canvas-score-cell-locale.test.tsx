// @vitest-environment jsdom
// HRP-1331: the canvas cell shows "2,5" in ru and opens for editing the same
// way, not as "2.5"; a bare Enter keeps the score as it was.

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ScoreCell } from "@/components/recruitment/canvas/score-cell";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const MESSAGES = resolve(__dirname, "../../messages");
const catalogs = Object.fromEntries(
  readdirSync(MESSAGES)
    .filter((f) => f.endsWith(".json"))
    .map((f) => [basename(f, ".json"), JSON.parse(readFileSync(resolve(MESSAGES, f), "utf8"))]),
);

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

function open(locale: string, value: number, step = 0.5) {
  const onCommit = vi.fn();
  act(() => {
    root.render(
      <NextIntlClientProvider locale={locale} messages={catalogs[locale]}>
        <ScoreCell value={value} step={step} onCommit={onCommit} data-testid="cell" />
      </NextIntlClientProvider>,
    );
  });
  const cell = container.querySelector<HTMLElement>('[data-testid="cell"]')!;
  const shown = cell.textContent;
  act(() => {
    cell.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
  });
  const input = cell.querySelector("input")!;
  return { shown, input, onCommit };
}

describe("the canvas score cell (HRP-1331)", () => {
  it("opens for editing in the reader's numbers and keeps the score on Enter", () => {
    for (const locale of Object.keys(catalogs)) {
      const comma = locale !== "en";
      const { shown, input, onCommit } = open(locale, 2.5);
      expect(shown).toBe(comma ? "2,5" : "2.5");
      expect(input.value).toBe(comma ? "2,5" : "2.5");
      act(() => {
        input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
      });
      expect(onCommit).toHaveBeenLastCalledWith(2.5);
    }
  });

  it("opens with every decimal of the value, not the rounded display", () => {
    expect(open("ru", 2.25, 0.25).input.value).toBe("2,25");
    expect(open("en", 4).input.value).toBe("4");
  });
});
