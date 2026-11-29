// @vitest-environment jsdom
//
// HRP-1150 (b): whoever sees only themselves gets the personal dashboard
// (My development / Your next steps / Strengths / Growth direction), even
// with "Analytics" open for their role. The view follows the read scope
// `/analytics/dev-loop` names - the same `scope` `/analytics/hr-metrics`
// gives the analytics page - not the section level. Which role gets which
// scope is pinned on the backend (test_analytics_dev_loop.py).

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const CLOSED = {
  window_days: 90,
  gaps_closed: 0,
  plans_completed: 0,
  plans_done_on_time: 0,
};
const DYNAMICS = { days: 90, plans_completed: 0, competences_improved: 0 };

let scope: string | undefined;
let myLoopFails = false;

const getMock = vi.fn((path: string) => {
  if (path === "/onboarding/status") return Promise.resolve({ needs_onboarding: false });
  if (path === "/company") return Promise.resolve({ id: "t-1", name: "Acme" });
  if (path.startsWith("/analytics/dev-loop")) {
    return Promise.resolve({
      stages: {
        assessed: { covered: 0, total_active: 1, percent: 0 },
        gaps: { employees: 0, competences: 0, without_plan: 0 },
        developing: { open_pdps: 0, gap_employees_with_plan: 0 },
        closed: CLOSED,
      },
      findings: [],
      dynamics: DYNAMICS,
      data_version: "v",
      ...(scope ? { scope } : {}),
    });
  }
  if (path.startsWith("/analytics/my-loop")) {
    if (myLoopFails) return Promise.reject(new Error("404 employee_profile_not_found"));
    return Promise.resolve({
      stages: {
        assessed: { finished_at: null, avg_percent: null },
        gaps: { competences: 0, items: [] },
        developing: { pdp: null },
        closed: CLOSED,
      },
      findings: [],
      strengths: { top: [], rare_skills: [] },
      growth: null,
      history: [],
      dynamics: DYNAMICS,
      data_version: "v",
    });
  }
  return Promise.reject(new Error(`not mocked: ${path}`));
});

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  api: { get: getMock, post: vi.fn() },
}));

vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({
    user: { id: "u-1", is_platform_admin: false, sections: { analytics: "view" } },
  }),
}));

const { routerMock } = vi.hoisted(() => ({ routerMock: { replace: vi.fn() } }));
vi.mock("next/navigation", () => ({ useRouter: () => routerMock }));

const DashboardPage = (await import("@/app/(dashboard)/dashboard/page")).default;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  getMock.mockClear();
  myLoopFails = false;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function render() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <DashboardPage />
      </NextIntlClientProvider>,
    );
  });
}

const shown = (id: string) => !!container.querySelector(`[data-testid="${id}"]`);
const asked = (prefix: string) => getMock.mock.calls.some(([p]) => String(p).startsWith(prefix));

// Analytics is open in every row: the scope alone decides.
it.each([
  ["an employee whose role was handed Analytics", "own", "personal"],
  ["a manager of no division", "own", "personal"],
  ["a manager with a division", "subtree", "team"],
  ["hr", "workspace", "team"],
  ["an admin", "workspace", "team"],
  ["an older backend that names no scope", undefined, "team"],
])("%s (scope %s) gets the %s view", async (_who, s, view) => {
  scope = s;
  await render();
  expect(asked("/analytics/dev-loop")).toBe(true);
  expect(shown("dashboard-my-stage-assessed")).toBe(view === "personal");
  expect(shown("dashboard-loop-stage-assessed")).toBe(view === "team");
  expect(asked("/analytics/my-loop")).toBe(view === "personal");
});

// Review: no employee profile (404) or a failed read of the personal loop
// must not leave an empty dashboard - the team loop it already has stays.
it("keeps the team view when the personal loop of an own scope does not load", async () => {
  scope = "own";
  myLoopFails = true;
  await render();
  expect(asked("/analytics/my-loop")).toBe(true);
  expect(shown("dashboard-loop-stage-assessed")).toBe(true);
  expect(shown("dashboard-my-stage-assessed")).toBe(false);
  expect(shown("dashboard-load-failed")).toBe(false);
});
