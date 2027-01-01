// @vitest-environment jsdom
//
// HRP-1226: the assessment page and the list draw exactly what the API's
// flags allow. The caller below is an admin at `manage` and the assessee, so
// a control that still asked the role, the status or the participants would
// show up here.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Assessment, AssessmentDetail } from "@/lib/types";

const { get, post, toast, user, router, params } = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  }),
  user: {
    id: "u-me",
    roles: ["admin"],
    sections: { assessments: "manage", development: "manage", employees: "manage" },
  },
  router: { replace: vi.fn(), push: vi.fn() },
  params: new URLSearchParams(),
}));

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: { get, post },
}));
vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user, loading: false }),
}));
vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "a-1" }),
  useRouter: () => router,
  usePathname: () => "/assessments",
  useSearchParams: () => params,
}));
vi.mock("sonner", () => ({ toast }));
// The menu's own behaviour is the library's; a flat one lets the bulk
// dialog open without pointer events jsdom has no layout for.
vi.mock("@/components/ui/dropdown-menu", () => ({
  DropdownMenu: (p: { children: React.ReactNode }) => <div>{p.children}</div>,
  DropdownMenuTrigger: (p: { "data-testid"?: string }) => (
    <button data-testid={p["data-testid"]} />
  ),
  DropdownMenuContent: (p: { children: React.ReactNode }) => <div>{p.children}</div>,
  DropdownMenuItem: (p: { children: React.ReactNode; onClick?: () => void }) => (
    <button data-menu-item onClick={p.onClick}>
      {p.children}
    </button>
  ),
}));
vi.mock("@/components/multi-select-filter", () => ({ MultiSelectFilter: () => null }));
vi.mock("@/components/ui/select", () => ({
  Select: (p: {
    children: React.ReactNode;
    value?: string;
    onValueChange?: (v: string) => void;
  }) => (
    <select value={p.value} onChange={(e) => p.onValueChange?.(e.target.value)}>
      {p.children}
    </select>
  ),
  // Keeps the trigger's testid; doubles as the native select's blank row.
  SelectTrigger: (p: { "data-testid"?: string }) => (
    <option value="" data-testid={p["data-testid"]} />
  ),
  SelectValue: () => null,
  SelectContent: (p: { children: React.ReactNode }) => <>{p.children}</>,
  SelectItem: (p: { value: string; children: React.ReactNode }) => (
    <option value={p.value}>{p.value}</option>
  ),
}));

vi.mock("@/components/assessment/analytics/group-analytics", () => ({
  GroupAnalytics: () => null,
}));

const GroupPage = (await import("@/app/(dashboard)/assessment-groups/[id]/page")).default;
const DetailPage = (await import("@/app/(dashboard)/assessments/[id]/page")).default;
const ListPage = (await import("@/app/(dashboard)/assessments/page")).default;

const row = (over: Partial<Assessment> = {}): Assessment => ({
  id: "a-1",
  title: "Review",
  employee_id: "e-me",
  employee_name: "Me Myself",
  type_code: "360",
  type_title: "360",
  status_code: "sent",
  status_title: "Sent",
  group_id: null,
  passing_score: 70,
  created_at: "2026-01-10T00:00:00Z",
  finished_at: null,
  can_manage: false,
  can_view_results: false,
  can_view_detailed_results: false,
  ...over,
});

const RESULTS = [
  { competence_id: "c-low", percent: 40 },
  { competence_id: "c-high", percent: 90 },
].map((r) => ({
  ...r,
  avg_score: 3,
  calibrated_score: null,
  level: null,
  per_level_results: [
    {
      skill_level_id: "sl-1",
      skill_level_title: "Junior",
      sort_index: 0,
      percent: r.percent,
    },
  ],
})) as unknown as AssessmentDetail["results"];

const detail = (over: Partial<AssessmentDetail> = {}): AssessmentDetail =>
  ({
    ...row(),
    initiator_id: "u-author",
    initiator_name: "Ann Author",
    specialization_id: null,
    grade_id: null,
    scale_id: "s-1",
    approver_id: null,
    cpa_id: null,
    ended_at: null,
    participants: [
      {
        id: "p-1",
        user_id: "u-me",
        user_name: "Me Myself",
        employee_id: "e-me",
        can_view_profile: true,
        role: "self",
        is_completed: false,
      },
    ],
    competence_ids: ["c-low", "c-high"],
    competences: [],
    criteria_type: "competences",
    specialization_title: null,
    grade_title: null,
    recommendation: {
      passing_score: 70,
      recommended_grade_id: null,
      recommended_grade_title: null,
      recommended_grade_passed: false,
      grades: [],
      computed_at: null,
    },
    results: RESULTS,
    overall_percent: 65,
    scale: {
      id: "s-1",
      title: "Scale",
      levels: [],
      is_snapshot: true,
      deleted_at: null,
      options: [
        { id: "o-1", title: "Often", sort_index: 0, score: 4, weight: 4, is_neutral: false },
      ],
    },
    ...over,
  }) as unknown as AssessmentDetail;

const DETAILED = {
  assessment_id: "a-1",
  role_percents_overall: { self: 90, manager: 40 },
  competences: [
    {
      competence_id: "c-low",
      competence_title: "Low",
      percent: 40,
      role_percents: { self: 90, manager: 40 },
      all_dont_know: false,
      skill_levels: [
        {
          skill_level_id: "sl-1",
          skill_level_title: "Junior",
          sort_index: 0,
          percent_for_skill_level: 40,
          all_dont_know: false,
          questions: [
            {
              indicator_id: "i-1",
              indicator_title: "Plans the work",
              roles: [],
              comments: [],
              overall_avg_weight: 4,
              overall_percent: 40,
              overall_answer_title: "Often",
              overall_answer_code: null,
              overall_answer_option_id: "o-1",
              all_dont_know: false,
              is_calibrated: true,
              calibrated_answer_option_id: "o-1",
            },
          ],
        },
      ],
    },
  ],
};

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
  params.delete("tab");
});

async function render(node: React.ReactNode) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages} timeZone="UTC">
        {node}
      </NextIntlClientProvider>,
    );
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const has = (id: string) => document.querySelector(`[data-testid="${id}"]`) !== null;
const byPrefix = (prefix: string) =>
  [...document.querySelectorAll(`[data-testid^="${prefix}"]`)].map((el) =>
    el.getAttribute("data-testid"),
  );

async function openDetail(over: Partial<AssessmentDetail>) {
  get.mockImplementation((url: string) => {
    if (url === "/assessments/a-1") return Promise.resolve(detail(over));
    if (url.endsWith("/detailed-results")) return Promise.resolve(DETAILED);
    if (url.startsWith("/employees/e-me"))
      return Promise.resolve({ id: "e-me", user_id: "u-me", user_name: "Me Myself" });
    return Promise.resolve([]);
  });
  await render(<DetailPage />);
}

const MANAGE_IDS = [
  "assessment-btn-edit-title",
  "assessment-btn-edit-deadline",
  "assessment-criteria-btn-add",
  "assessment-scale-btn-change",
  "assessment-participants-btn-add",
];
const HIGHLIGHTS = ["assessment-growth-zones", "assessment-strengths"];
const DETAILED_IDS = ["assessment-role-divergence", "assessment-detailed-results"];
const scoreShown = () =>
  /\d/.test(
    document.querySelector('[data-testid="assessment-scale-card"]')!.textContent ?? "",
  );

describe("assessment page follows the API's flags (HRP-1226)", () => {
  it("can_manage: false leaves no control, even to an admin at manage", async () => {
    await openDetail({ status_code: "draft", can_manage: false });
    for (const id of MANAGE_IDS) expect(has(id), id).toBe(false);
    expect(byPrefix("assessment-btn-status-")).toEqual([]);
    expect(scoreShown()).toBe(false);
  });

  it("can_manage: true offers them", async () => {
    await openDetail({ status_code: "draft", can_manage: true });
    for (const id of MANAGE_IDS) expect(has(id), id).toBe(true);
    expect(byPrefix("assessment-btn-status-")).not.toEqual([]);
    expect(scoreShown()).toBe(true);
  });

  it.each([false, true])("no scale yet, can_manage: %s", async (can_manage) => {
    await openDetail({ status_code: "draft", can_manage, scale: null, scale_id: null });
    expect(has("assessment-scale-card")).toBe(true);
    expect(has("assessment-scale-btn-add")).toBe(can_manage);
  });

  it("can_manage: false keeps the preview and one's own questionnaire", async () => {
    await openDetail({ status_code: "sent", can_manage: false });
    expect(byPrefix("assessment-btn-status-")).toEqual([]);
    expect(has("assessment-btn-preview-questions")).toBe(true);
    expect(has("assessment-take-cta")).toBe(true);
    expect(has("assessment-participant-p-1-evaluate")).toBe(true);
  });

  it.each(["on_review", "done", "cancelled"])(
    "can_view_results: false hides every result block (%s)",
    async (status_code) => {
      await openDetail({ status_code, can_view_results: false });
      expect(document.getElementById("results")).toBeNull();
      for (const id of [...HIGHLIGHTS, ...DETAILED_IDS, "assessment-recommendation-card"])
        expect(has(id), id).toBe(false);
    },
  );

  it("results without the detailed ones: highlights, recommendation and levels only", async () => {
    await openDetail({ status_code: "done", can_view_results: true });
    expect(document.getElementById("results")).not.toBeNull();
    for (const id of [...HIGHLIGHTS, "assessment-recommendation-card"])
      expect(has(id), id).toBe(true);
    for (const id of DETAILED_IDS) expect(has(id), id).toBe(false);
    expect(get.mock.calls.some(([url]) => String(url).includes("detailed-results"))).toBe(
      false,
    );
    // The per-level breakdown still opens from a results row.
    const percent = document.querySelector(
      '[data-testid="assessment-results-row-c-low-percent"]',
    )!;
    const opener = percent.querySelector("button") ?? percent.closest("tr")!.querySelector("button");
    expect(opener).not.toBeNull();
    await act(async () => opener!.click());
    expect(document.body.textContent).toContain("Junior");
  });

  it("can_view_detailed_results: true adds the gap and the detailed card", async () => {
    await openDetail({
      status_code: "on_review",
      can_view_results: true,
      can_view_detailed_results: true,
    });
    for (const id of DETAILED_IDS) expect(has(id), id).toBe(true);
    expect(has("detailed-results-btn-calibrate")).toBe(false);
  });

  it("calibration is can_manage's", async () => {
    await openDetail({
      status_code: "on_review",
      can_manage: true,
      can_view_results: true,
      can_view_detailed_results: true,
    });
    expect(has("detailed-results-btn-calibrate")).toBe(true);
  });

  const reviewer = { can_view_results: true, can_view_detailed_results: true };

  it.each([
    ["running", { status_code: "on_review", calibration_in_progress: true }],
    ["saved", { status_code: "on_review", has_calibrated_totals: true }],
    ["saved, done", { status_code: "done", has_calibrated_totals: true }],
  ])("can_manage: false reads the totals of a calibration (%s)", async (_, state) => {
    await openDetail({ ...state, ...reviewer, can_manage: false });
    expect(has("detailed-results-competence-c-low")).toBe(true);
    expect(byPrefix("calibrate-total-")).toEqual([]);
    // Folded like any other: the edit mode alone forces the rows open.
    expect(has("detailed-results-question-i-1")).toBe(false);
    expect(byPrefix("detailed-results-btn-")).toEqual([]);
  });

  it("can_manage: true edits the totals while the calibration runs", async () => {
    await openDetail({
      ...reviewer,
      status_code: "on_review",
      can_manage: true,
      calibration_in_progress: true,
    });
    expect(byPrefix("calibrate-total-")).toEqual(["calibrate-total-i-1"]);
    expect(byPrefix("detailed-results-btn-")).toEqual([
      "detailed-results-btn-discard",
      "detailed-results-btn-save-calibration",
    ]);
  });

  it("a saved calibration leaves the edit mode and can be reopened or cancelled", async () => {
    await openDetail({
      ...reviewer,
      status_code: "on_review",
      can_manage: true,
      has_calibrated_totals: true,
    });
    expect(byPrefix("calibrate-total-")).toEqual([]);
    expect(byPrefix("detailed-results-btn-")).toEqual([
      "detailed-results-btn-calibrate",
      "detailed-results-btn-cancel-calibration",
    ]);
  });

  it("no results: no Results card", async () => {
    await openDetail({ status_code: "done", can_view_results: true, results: [] });
    expect(document.getElementById("results")).toBeNull();
    for (const id of HIGHLIGHTS) expect(has(id), id).toBe(false);
  });

  it("names the author in the subtitle, or the type alone", async () => {
    const subtitle = () =>
      document.querySelector('[data-testid="assessment-subtitle"]')!.textContent!;
    await openDetail({ initiator_name: null });
    const type = subtitle();
    expect(type).not.toContain("author");
    act(() => root.unmount());
    root = createRoot(container);
    await openDetail({ initiator_name: "Ann Author" });
    expect(subtitle()).toBe(`${type}, author: Ann Author`);
  });

  it("shows the loading placeholder, no action, until the assessment is in", async () => {
    get.mockImplementation((url: string) =>
      url === "/assessments/a-1" ? new Promise(() => {}) : Promise.resolve([]),
    );
    await render(<DetailPage />);
    expect(container.textContent).toBe(enMessages.common.loading);
  });
});

describe("assessments list follows can_manage (HRP-1226)", () => {
  const rows = [
    row({ id: "own", can_manage: false }),
    row({ id: "run", can_manage: true }),
    row({ id: "over", can_manage: true, status_code: "done" }),
  ];
  const group = {
    id: "g-1",
    title: "Mass",
    initiator_id: "u-author",
    assessment_count: 3,
    status_summary: { sent: 2, done: 1 },
    type_code: "360",
    created_at: "2026-01-10T00:00:00Z",
  };

  async function openList(items: unknown[]) {
    get.mockImplementation((url: string) => {
      if (url.startsWith("/assessments-grouped"))
        return Promise.resolve({ items, total: items.length });
      if (url === "/assessment-groups/g-1")
        return Promise.resolve({ ...group, assessments: rows });
      if (url.startsWith("/employees?")) return Promise.resolve({ items: [], total: 0 });
      return Promise.resolve({ count: 0 });
    });
    await render(<ListPage />);
  }
  const click = (el: Element | null | undefined) =>
    act(async () => {
      (el as HTMLElement).click();
    });

  const expectMenus = () => {
    for (const { id } of rows) expect(has(`assessments-row-${id}`), id).toBe(true);
    expect(has("assessments-row-own-actions")).toBe(false);
    expect(has("assessments-row-run-actions")).toBe(true);
    expect(has("assessments-row-over-actions")).toBe(false);
  };

  it.each(["all", "mine"])("single rows, tab %s", async (tab) => {
    params.set("tab", tab);
    await openList(rows.map((assessment) => ({ kind: "single", assessment })));
    expectMenus();
  });

  it("the rows of an expanded mass assessment", async () => {
    await openList([{ kind: "group", group }]);
    await click(document.querySelector('[data-testid="assessments-group-g-1"] button'));
    expectMenus();
  });

  it("names one's own skipped assessment after a bulk status change", async () => {
    await openList([{ kind: "group", group }]);
    post.mockResolvedValue({
      changed: 1,
      skipped: 1,
      total: 2,
      skipped_reasons: { own_assessment: 1 },
    });
    await click(
      document.querySelector('[data-testid="assessments-group-g-1"] [data-menu-item]'),
    );
    const dialog = document.querySelector('[role="dialog"]')!;
    const select = dialog.querySelector("select")!;
    await act(async () => {
      select.value = "cancelled";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await click(
      [...dialog.querySelectorAll("button")].find(
        (b) => b.textContent === enMessages.assessments.applyToAll,
      ),
    );
    expect(post).toHaveBeenCalledWith("/assessment-groups/g-1/status", {
      status_code: "cancelled",
    });
    const shown = [toast, toast.success, toast.error, toast.warning, toast.info]
      .flatMap((fn) => fn.mock.calls.map(([text]) => String(text)))
      .join("\n");
    expect(shown).toContain("(your own assessment is left unchanged)");
  });
});

describe("mass assessment whose saved criteria no child holds (HRP-1226)", () => {
  it("shows the criteria type alone and lets the competences be picked again", async () => {
    get.mockImplementation((url: string) =>
      Promise.resolve(
        url === "/assessment-groups/a-1"
          ? {
              id: "a-1",
              title: "Mass",
              initiator_id: "u-author",
              assessment_count: 1,
              status_summary: { draft: 1 },
              type_code: "360",
              type_title: "360",
              created_at: "2026-01-10T00:00:00Z",
              assessments: [row({ status_code: "draft" })],
              criteria_type: "competences",
              competences: [],
              specialization_id: null,
              specialization_title: null,
              grade_id: null,
              grade_title: null,
              passing_score: null,
              scale_id: null,
              scale: null,
            }
          : [],
      ),
    );
    await render(<GroupPage />);
    const card = document.querySelector('[data-testid="group-criteria-card"]')!;
    expect(card.textContent).toContain(enMessages.assessments.criteriaTypeCompetences);
    expect(card.textContent).not.toContain(enMessages.assessments.fieldCompetences);

    await act(async () =>
      document
        .querySelector<HTMLElement>('[data-testid="group-criteria-btn-edit"]')!
        .click(),
    );
    const sheet = document.querySelector('[data-testid="criteria-sheet"]')!;
    expect(sheet.textContent).toContain(enMessages.assessments.selectCompetencesHint);
    expect(has("criteria-pick-competences")).toBe(true);
    expect(byPrefix("criteria-comp-")).toEqual([]);
  });
});
