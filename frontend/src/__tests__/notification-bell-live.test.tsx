// @vitest-environment jsdom
//
// HRP-1422: the unread count follows the `notification.new` socket event
// instead of waiting for the half-minute poll; a burst is one request.

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();

vi.mock("@/lib/api", () => ({ api: { get, post } }));
vi.mock("next-intl", () => ({ useTranslations: () => (key: string) => key }));

const { dispatchWs } = await import("@/lib/ws-bus");
const { NotificationBell } = await import("@/components/notification-bell");

let root: Root;
let container: HTMLDivElement;
let count: number;

const badge = () =>
  container.querySelector('[data-testid="header-btn-notifications"]')!.textContent;
const advance = (ms: number) => act(async () => vi.advanceTimersByTime(ms));
const notify = () => act(async () => dispatchWs({ type: "notification.new", payload: {} }));

beforeEach(async () => {
  vi.useFakeTimers();
  count = 0;
  get.mockReset();
  get.mockImplementation(async (path: string) =>
    path === "/notifications/unread-count" ? { count } : [],
  );
  post.mockReset();
  post.mockResolvedValue(undefined);
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<NotificationBell />));
  await advance(0);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
});

it("re-reads the count once after a burst of events", async () => {
  expect(badge()).toBe("");
  expect(get).toHaveBeenCalledTimes(1);

  for (count = 1; count < 20; count++) {
    await notify();
    await advance(100);
  }
  expect(get).toHaveBeenCalledTimes(1);

  await advance(500);
  expect(get).toHaveBeenCalledTimes(2);
  expect(badge()).toBe("20");
});

it("still polls every half minute without a socket", async () => {
  count = 3;
  await advance(30_000);
  expect(get).toHaveBeenCalledTimes(2);
  expect(badge()).toBe("3");
});

it("lets only the latest read answer", async () => {
  const answers: Array<(v: { count: number }) => void> = [];
  get.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
  await notify();
  await advance(500);
  await notify();
  await advance(500);
  await act(async () => answers[1]({ count: 2 }));
  await act(async () => answers[0]({ count: 1 }));
  expect(badge()).toBe("2");
});

it("after everything is marked read shows only what came meanwhile", async () => {
  count = 4;
  await advance(30_000);
  await act(async () =>
    container
      .querySelector<HTMLElement>('[data-testid="header-btn-notifications"]')!
      .click(),
  );
  const answers: Array<(v: { count: number }) => void> = [];
  get.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
  await notify();
  await advance(500);
  const markAll = [...document.querySelectorAll("button")].find(
    (b) => b.textContent === "markAllRead",
  )!;
  await act(async () => markAll.click());
  await act(async () => answers[0]({ count: 4 }));
  expect(post).toHaveBeenCalledWith("/notifications/mark-read", {});
  expect(badge()).toBe("");
  await act(async () => answers[1]({ count: 1 }));
  expect(badge()).toBe("1");
});

it("reads nothing after the bell is gone", async () => {
  await notify();
  act(() => root.unmount());
  await advance(60_000);
  expect(get).toHaveBeenCalledTimes(1);
  root = createRoot(container);
});
