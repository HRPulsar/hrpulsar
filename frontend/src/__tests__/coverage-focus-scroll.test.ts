// @vitest-environment jsdom
//
// HRP-1288: a To finish item brings its first lit step into view - smoothly,
// or at once for a reader who asked for less motion - and leaves the page
// alone when that step is already on screen.

import { afterEach, describe, expect, it, vi } from "vitest";

import { scrollToFirstLit } from "@/components/coverage/coverage-tab";

function cards(...rects: { top: number; bottom: number }[]) {
  const root = document.createElement("div");
  const scroll = vi.fn();
  rects.forEach((rect, i) => {
    const el = document.createElement("button");
    el.dataset.todo = i === 0 ? "people" : "checkers bots";
    el.getBoundingClientRect = () => ({ ...rect, left: 0, right: 100, width: 100, height: rect.bottom - rect.top, x: 0, y: rect.top, toJSON: () => ({}) });
    el.scrollIntoView = scroll;
    root.appendChild(el);
  });
  document.body.appendChild(root);
  return { root, scroll };
}

afterEach(() => {
  document.body.replaceChildren();
});

describe("scrollToFirstLit", () => {
  const below = { top: window.innerHeight + 200, bottom: window.innerHeight + 260 };

  it("scrolls the first lit step below the screen into the middle, smoothly", () => {
    const { root, scroll } = cards({ top: 10, bottom: 70 }, below, { top: 5, bottom: 50 });

    expect(scrollToFirstLit(root, "checkers", false)).toBe(true);
    expect(scroll).toHaveBeenCalledTimes(1);
    expect(scroll).toHaveBeenCalledWith({ block: "center", behavior: "smooth" });
  });

  it("jumps without the animation for a reader who asked for less motion", () => {
    const { root, scroll } = cards({ top: -300, bottom: -240 });

    expect(scrollToFirstLit(root, "people", true)).toBe(true);
    expect(scroll).toHaveBeenCalledWith({ block: "center", behavior: "auto" });
  });

  it("leaves the page alone when the first lit step is on screen", () => {
    const { root, scroll } = cards({ top: 10, bottom: 70 }, { top: 100, bottom: 160 });

    expect(scrollToFirstLit(root, "bots", false)).toBe(false);
    expect(scroll).not.toHaveBeenCalled();
  });

  it("does nothing when no step is lit", () => {
    const { root, scroll } = cards(below);

    expect(scrollToFirstLit(root, "instructions", false)).toBe(false);
    expect(scroll).not.toHaveBeenCalled();
  });
});

describe("scrollToFirstLit in the app", () => {
  // The page scrolls inside <main>, under the app's header: a step behind
  // the header is not on screen though it is inside the window.
  function inMain(rect: { top: number; bottom: number }) {
    const main = document.createElement("main");
    main.getBoundingClientRect = () => ({ top: 52, bottom: 700, left: 0, right: 1000, width: 1000, height: 648, x: 0, y: 52, toJSON: () => ({}) });
    const { root, scroll } = cards(rect);
    main.appendChild(root);
    document.body.appendChild(main);
    return { root, scroll };
  }

  it("scrolls a step hidden under the header into the middle", () => {
    const { root, scroll } = inMain({ top: 10, bottom: 45 });

    expect(scrollToFirstLit(root, "people", false)).toBe(true);
    expect(scroll).toHaveBeenCalledWith({ block: "center", behavior: "smooth" });
  });

  it("scrolls a step below the page's visible part, though inside the window", () => {
    const { root, scroll } = inMain({ top: 690, bottom: 740 });

    expect(scrollToFirstLit(root, "people", false)).toBe(true);
    expect(scroll).toHaveBeenCalledTimes(1);
  });

  it("leaves a step inside the page's visible part alone", () => {
    const { root, scroll } = inMain({ top: 60, bottom: 120 });

    expect(scrollToFirstLit(root, "people", false)).toBe(false);
    expect(scroll).not.toHaveBeenCalled();
  });
});
