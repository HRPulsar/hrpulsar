// @vitest-environment jsdom
//
// HRP-1322 — vacancy first, then the decision.
//
// A vacancy opens on its people in two views, Decisions (the table) and
// Pipeline (the board by stage). They must show the same people and never
// drift after a score or a stage change, so both are drawn from one state
// by one component - mounted here and driven through both views, with the
// short actions they share. The candidate page's rail and its "Against the
// role profile" card are mounted too, and so is the shared search.

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type {
  CandidateVacancyApplication,
  CandidateVacancyEnrichedRow,
  DecisionStatus,
  RecruitmentSearchResult,
  VacancyStage,
} from "@/lib/recruitment-types";

const patch = vi.fn();
let rows: CandidateVacancyEnrichedRow[] = [];
let stages: VacancyStage[] = [];
let canEvaluate = true;
let canManage = true;
let found: RecruitmentSearchResult = {
  vacancies: [],
  vacancies_truncated: false,
  people: [],
  people_truncated: false,
};
const searched: string[] = [];
const enrichedUrls: string[] = [];
// How the search request answers; a test may hold or fail it.
let answerSearch: (url: string) => Promise<RecruitmentSearchResult> = () =>
  Promise.resolve(found);
// How the people of a vacancy are read; a test may hold or fail a read.
let answerEnriched: (url: string) => Promise<CandidateVacancyEnrichedRow[]> =
  () => Promise.resolve(rows);
let answerMatrix: (url: string) => Promise<unknown> = () =>
  Promise.reject(new Error("no matrix"));
// How many people the vacancy read says the vacancy holds.
let vacancyCount = 0;

vi.mock("@/lib/api", () => {
  // The real one's shape: a status and the AppError code.
  class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
      public detail?: unknown,
      public code?: string,
    ) {
      super(message);
    }
  }
  return {
    ApiError,
    api: {
      get: vi.fn((url: string) => {
        if (url.startsWith("/recruitment/search")) {
          searched.push(url);
          return answerSearch(url);
        }
        if (url.includes("/candidates/enriched")) {
          enrichedUrls.push(url);
          return answerEnriched(url);
        }
        if (url.includes("/assessment-matrix")) return answerMatrix(url);
        if (url === "/recruitment/vacancies/vac-1")
          return Promise.resolve({ id: "vac-1", candidates_count: vacancyCount });
        return Promise.resolve(stages);
      }),
      patch: (...args: unknown[]) => patch(...args),
      post: vi.fn(() => Promise.resolve({})),
      delete: vi.fn(() => Promise.resolve({})),
    },
  };
});

vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({
    canManageSection: () => canManage,
    canViewSection: () => true,
    canEvaluateCandidates: canEvaluate,
  }),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock("next/link", () => ({
  default: ({
    href,
    children,
    ...rest
  }: {
    href: string;
    children: ReactNode;
  }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

const toastError = vi.fn();
vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    error: (...args: unknown[]) => toastError(...args),
  }),
}));

// jsdom's localStorage is unavailable under this vitest setup - the same
// in-memory stub the sibling suites use.
const storage = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (k: string) => storage.get(k) ?? null,
  setItem: (k: string, v: string) => void storage.set(k, String(v)),
  removeItem: (k: string) => void storage.delete(k),
  clear: () => storage.clear(),
});

const { ApiError } = await import("@/lib/api");
const { VacancyCandidatesTable } = await import(
  "@/components/recruitment/vacancy-candidates-table"
);
const { decisionBucket } = await import(
  "@/components/recruitment/decision-status"
);
const { RecruitmentSearch } = await import(
  "@/components/recruitment/recruitment-search"
);
const { CandidateDecisionRail } = await import(
  "@/components/recruitment/candidate-decision-rail"
);
const { RoleCoverageCard } = await import(
  "@/components/recruitment/role-coverage-card"
);
const { VACANCY_TAB_KEYS, tabFromParam } = await import("@/lib/vacancy-tabs");

const stage = (id: string, type: VacancyStage["stage_type"], order: number) =>
  ({
    id,
    name: id,
    code: id,
    sort_order: order,
    is_terminal: type !== "active",
    stage_type: type,
    color: null,
  }) as VacancyStage;

function mkRow(
  id: string,
  status: DecisionStatus,
  overrides: Partial<CandidateVacancyEnrichedRow> = {},
): CandidateVacancyEnrichedRow {
  return {
    id,
    candidate_id: `cand-${id}`,
    vacancy_id: "vac-1",
    candidate_name: `Person ${id}`,
    last_position: null,
    years_of_experience: null,
    stage_id: "new",
    stage: stage("new", "active", 1),
    status: "new",
    manager_score: null,
    ai_score: 0.5,
    ai_score_on_scale: 2.5,
    scale_min: 1,
    scale_max: 4,
    score_divergence: false,
    overall_divergence: false,
    divergence_count: 0,
    ai_readiness: "resume_only",
    ai_verdict: "needs_check",
    ai_verdict_summary: null,
    ai_key_strength: null,
    ai_key_risk: null,
    ai_risk_mitigation: null,
    decision_status: status,
    evidence_missing: status === "needs_evidence" ? "resume" : null,
    has_resume: status !== "needs_evidence",
    has_manager_round: false,
    version: 1,
    added_at: "2026-12-01T09:00:00Z",
    ...overrides,
  };
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  storage.clear();
  patch.mockReset();
  toastError.mockReset();
  enrichedUrls.length = 0;
  canEvaluate = true;
  canManage = true;
  answerEnriched = () => Promise.resolve(rows);
  answerMatrix = () => Promise.reject(new Error("no matrix"));
  vacancyCount = 0;
  stages = [
    stage("new", "active", 1),
    stage("hired", "terminal_positive", 2),
    stage("rejected", "terminal_negative", 3),
  ];
  rows = [
    mkRow("a", "needs_decision"),
    mkRow("b", "needs_evidence"),
    mkRow("c", "hired", {
      stage_id: "hired",
      stage: stage("hired", "terminal_positive", 2),
      manager_score: 3,
    }),
  ];
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const flush = async () => {
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
};

function wrap(node: ReactNode) {
  return (
    <NextIntlClientProvider locale="en" messages={enMessages}>
      {node}
    </NextIntlClientProvider>
  );
}

async function mount(
  props: {
    total?: number;
    onRowCountChange?: (n: number | null) => void;
    reloadToken?: number;
  } = {},
) {
  await act(async () => {
    root.render(
      wrap(<VacancyCandidatesTable vacancyId="vac-1" reloadToken={0} {...props} />),
    );
  });
  // The two reads the table starts with.
  await flush();
}

async function remount() {
  act(() => root.unmount());
  root = createRoot(container);
  await mount();
}

const q = (testId: string) =>
  document.querySelector<HTMLElement>(`[data-testid="${testId}"]`);
const click = async (testId: string) => {
  await act(async () => {
    q(testId)!.click();
  });
  await flush();
};
const statusIn = (prefix: string, id: string) =>
  q(`${prefix}-${id}-status`)?.dataset.status;
const isDisabled = (el: HTMLElement | null) =>
  !!el &&
  (el.hasAttribute("disabled") ||
    el.hasAttribute("data-disabled") ||
    el.getAttribute("aria-disabled") === "true");

async function typeScore(value: string) {
  const input = q("manager-score-dialog-input") as HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    )!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** A promise the test settles when it wants. */
function held<T>() {
  let settle!: (value: T) => void;
  let fail!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    settle = res;
    fail = rej;
  });
  return { promise, settle, fail };
}

// HRP-1380 / HRP-1381: the years in words, in every language the app ships.
// Catalogues by directory listing: a language may be absent from a build.
const YEARS: Record<string, Array<[number | null, string]>> = {
  en: [[null, "—"], [0, "—"], [1, "1 year"], [2, "2 years"], [9, "9 years"]],
  de: [[null, "—"], [0, "—"], [1, "1 Jahr"], [2, "2 Jahre"], [9, "9 Jahre"]],
  ru: [
    [null, "—"],
    [0, "—"],
    [1, "1 \u0433\u043e\u0434"],
    [2, "2 \u0433\u043e\u0434\u0430"],
    [5, "5 \u043b\u0435\u0442"],
    [21, "21 \u0433\u043e\u0434"],
  ],
};
describe("Experience in the Decisions list (HRP-1380)", () => {
  const dir = resolve(__dirname, "../../messages");
  const locales = readdirSync(dir)
    .map((f) => basename(f, ".json"))
    .filter((l) => l in YEARS);

  it.each(locales)("reads as words in the table and on the phone card: %s", async (locale) => {
    const messages = JSON.parse(
      readFileSync(resolve(dir, `${locale}.json`), "utf8"),
    );
    rows = YEARS[locale].map(([years], i) =>
      mkRow(`y${i}`, "needs_decision", { years_of_experience: years }),
    );
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale={locale} messages={messages}>
          <VacancyCandidatesTable vacancyId="vac-1" reloadToken={0} />
        </NextIntlClientProvider>,
      );
    });
    await flush();
    YEARS[locale].forEach(([, text], i) => {
      const cells = q(`vacancy-candidates-row-y${i}`)!.querySelectorAll("td");
      expect(cells[2].textContent).toBe(text);
      const card = q(`vacancy-candidates-mobile-row-y${i}`)!;
      expect(card.querySelector("p.tabular-nums")!.textContent).toBe(text);
    });
  });
});

describe("Decisions and Pipeline are one set of people (HRP-1322)", () => {
  it("opens on Decisions, shows the same people in Pipeline and remembers the view", async () => {
    await mount();
    expect(q("vacancy-candidates-table")).not.toBeNull();
    expect(q("recruitment-kanban")).toBeNull();
    const inTable = rows.map((r) => statusIn("vacancy-candidates-row", r.id));
    expect(inTable).toEqual(["needs_decision", "needs_evidence", "hired"]);

    await click("vacancy-candidates-view-pipeline");
    expect(q("recruitment-kanban")).not.toBeNull();
    expect(q("vacancy-candidates-table")).toBeNull();
    // Same people, same statuses - and each card sits in its stage's column.
    expect(rows.map((r) => statusIn("kanban-card", r.id))).toEqual(inTable);
    expect(q("kanban-column-new")!.contains(q("kanban-card-a"))).toBe(true);
    expect(q("kanban-column-hired")!.contains(q("kanban-card-c"))).toBe(true);
    expect(q("kanban-column-new-count")!.textContent).toBe("2");
    // The name on a card is the candidate page, in the vacancy it came from;
    // the card has no separate "Open" (QA 21.12).
    expect(q("kanban-card-a-open")!.getAttribute("href")).toBe(
      "/recruitment/candidates/cand-a?vacancyId=vac-1",
    );
    expect(
      [...q("kanban-card-a")!.querySelectorAll("a, button")]
        .filter((el) => !el.closest('[data-testid$="-stage-select"]'))
        .map((el) => el.textContent),
    ).toEqual(["Person a", enMessages.recruitment.managerScoreSet]);
    expect(storage.get("hrp:vacancy-candidates:view")).toBe("pipeline");

    // A fresh mount - another vacancy, a reload - opens the remembered view.
    await remount();
    expect(q("recruitment-kanban")).not.toBeNull();
  });

  it("shows a saved manager score in both views at once", async () => {
    patch.mockResolvedValue(
      mkRow("a", "scores_diverge", {
        manager_score: 4,
        score_divergence: true,
        overall_divergence: true,
        version: 2,
      }),
    );
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    // The score is typed on the vacancy scale the row carries.
    expect(q("manager-score-dialog")!.textContent).toContain("from 1 to 4");
    await typeScore("4");
    await click("manager-score-dialog-save");

    // The existing PATCH, with the row's version as If-Match.
    expect(patch).toHaveBeenCalledWith(
      "/recruitment/candidate-vacancies/a",
      { manager_score: 4 },
      { headers: { "If-Match": 'W/"1"' } },
    );
    expect(q("manager-score-dialog")).toBeNull();
    expect(statusIn("vacancy-candidates-row", "a")).toBe("scores_diverge");
    // No competence diverges, the overall scores do: the chip says so, and
    // the two numbers the status compares are on the row.
    expect(q("vacancy-candidates-row-a-divergence-overall")).not.toBeNull();
    // HRP-1331: on the phone card, under the status; the table's Candidate
    // column leaves them to the Manager and AI columns. No-break spaces keep
    // each score with its label.
    expect(q("vacancy-candidates-mobile-row-a-status-scores")!.textContent).toBe(
      "AI\u00a02.5\u00a0/\u00a04 · Manager\u00a04.0\u00a0/\u00a04",
    );
    expect(q("vacancy-candidates-row-a-status-scores")).toBeNull();
    // A typed score has no competence percent: it shows on its scale.
    expect(q("vacancy-candidates-row-a-manager-score-value")!.textContent).toBe(
      "4.0\u00a0/\u00a04",
    );
    await click("vacancy-candidates-view-pipeline");
    expect(statusIn("kanban-card", "a")).toBe("scores_diverge");
  });

  it("refuses a score outside the vacancy scale on both sides, and takes a comma", async () => {
    patch.mockResolvedValue(mkRow("a", "aligned", { manager_score: 3.5 }));
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    expect(q("manager-score-dialog-error")).toBeNull();
    for (const value of ["", "0.5", "4.5", "abc"]) {
      await typeScore(value);
      await click("manager-score-dialog-save");
      const error = q("manager-score-dialog-error")!;
      expect(error.getAttribute("role")).toBe("alert");
      expect(
        q("manager-score-dialog-input")!.getAttribute("aria-describedby"),
      ).toBe(error.id);
    }
    expect(patch).not.toHaveBeenCalled();
    // A browser of another locale types "3,5".
    await typeScore("3,5");
    await click("manager-score-dialog-save");
    expect(patch).toHaveBeenCalledWith(
      "/recruitment/candidate-vacancies/a",
      { manager_score: 3.5 },
      expect.anything(),
    );
  });

  it("narrows both views with the same status filter, kept for the vacancy", async () => {
    await mount();
    expect(q("vacancy-candidates-status-filter-decide")!.textContent).toBe(
      "To decide · 1",
    );
    expect(q("vacancy-candidates-status-filter-all")!.textContent).toBe(
      "All · 3",
    );
    await click("vacancy-candidates-status-filter-waiting");
    expect(q("vacancy-candidates-row-b")).not.toBeNull();
    expect(q("vacancy-candidates-row-a")).toBeNull();
    await click("vacancy-candidates-view-pipeline");
    expect(q("kanban-card-b")).not.toBeNull();
    expect(q("kanban-card-a")).toBeNull();
    // Back from a candidate: the same narrowed list.
    await remount();
    expect(
      q("vacancy-candidates-status-filter-waiting")!.getAttribute("aria-pressed"),
    ).toBe("true");
    expect(q("kanban-card-a")).toBeNull();
    // Only a narrowed list is remembered: back to all, nothing is kept.
    await click("vacancy-candidates-status-filter-all");
    expect(storage.has("hrp:vacancy-candidates:bucket:vac-1")).toBe(false);
  });

  it("says once, above the list, why someone who cannot evaluate cannot act", async () => {
    canEvaluate = false;
    await mount();
    const reason = enMessages.recruitment.decisionLockedNoAccess;
    expect(q("vacancy-candidates-locked")!.textContent).toBe(reason);
    const button = q("vacancy-candidates-row-a-score-btn") as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(isDisabled(q("vacancy-candidates-row-a-stage-select"))).toBe(true);
    // HRP-1331: the locked select still names the stage - it cannot be
    // opened to read it - then why it is locked.
    expect(
      q("vacancy-candidates-row-a-stage-select")!.getAttribute("title"),
    ).toBe(`new — ${reason}`);
    await click("vacancy-candidates-view-pipeline");
    expect(q("vacancy-candidates-locked")!.textContent).toBe(reason);
    expect(isDisabled(q("kanban-card-a-stage-select"))).toBe(true);
    expect((q("kanban-card-a-score-btn") as HTMLButtonElement).disabled).toBe(
      true,
    );
  });

  it("sends a candidacy with a round to the rounds, on the row and the board", async () => {
    rows = [mkRow("a", "aligned", { manager_score: 3, has_manager_round: true })];
    await mount();
    const rounds = "/recruitment/candidates/cand-a?vacancyId=vac-1#manager-assessments";
    const action = q("vacancy-candidates-row-a-score-btn")!;
    expect(action.dataset.mode).toBe("rounds");
    expect(action.getAttribute("href")).toBe(rounds);
    await click("vacancy-candidates-row-a-score-btn");
    expect(q("manager-score-dialog")).toBeNull();
    await click("vacancy-candidates-view-pipeline");
    expect(q("kanban-card-a-score-btn")!.getAttribute("href")).toBe(rounds);
  });

  it("names what a needs-evidence row is missing", async () => {
    rows = [
      mkRow("a", "needs_evidence"),
      mkRow("b", "needs_evidence", {
        has_resume: true,
        manager_score: 3,
        ai_score: null,
        ai_score_on_scale: null,
        evidence_missing: "ai_analysis",
      }),
    ];
    await mount();
    // HRP-1331: on the phone card and the board; not in the table's
    // Candidate column, where the score columns say what is missing.
    expect(q("vacancy-candidates-mobile-row-a-missing")!.textContent).toBe(
      "No resume",
    );
    expect(q("vacancy-candidates-mobile-row-b-missing")!.textContent).toBe(
      "No AI analysis",
    );
    expect(q("vacancy-candidates-row-b-missing")).toBeNull();
    await click("vacancy-candidates-view-pipeline");
    expect(q("kanban-card-b-missing")!.dataset.missing).toBe("ai_analysis");
  });

  it("keeps only the name and the status chip in the Candidate column (HRP-1331)", async () => {
    rows = [
      mkRow("a", "scores_diverge", { manager_score: 4, has_resume: true }),
      mkRow("b", "needs_evidence", {
        has_resume: true,
        manager_score: 3,
        ai_score: null,
        ai_score_on_scale: null,
        evidence_missing: "ai_analysis",
      }),
    ];
    await mount();
    for (const [id, status] of [
      ["a", "Scores diverge"],
      ["b", "Needs evidence"],
    ]) {
      const cell = q(`vacancy-candidates-row-${id}`)!.querySelector("td")!;
      // The name, then the chip - no score line, no missing note, no link
      // to the resume.
      expect(cell.textContent).toBe(`Person ${id}${status}`);
      expect(cell.querySelectorAll("a")).toHaveLength(1);
      expect(cell.querySelector("a")!.getAttribute("href")).toBe(
        `/recruitment/candidates/cand-${id}?vacancyId=vac-1`,
      );
    }
    // The scores stay on the row, in their own columns.
    expect(q("vacancy-candidates-row-a-manager-score-value")!.textContent).toBe(
      "4.0\u00a0/\u00a04",
    );
    expect(q("vacancy-candidates-row-a-ai-score")!.textContent).toContain(
      "2.5\u00a0/\u00a04",
    );
    // On a phone there are no columns: the card keeps the score line.
    expect(q("vacancy-candidates-mobile-row-a-status-scores")).not.toBeNull();
  });

  it("offers no score action on a closed candidacy (HRP-1331)", async () => {
    const terminal = {
      stage_id: "done",
      stage: stage("done", "terminal_neutral", 3),
    };
    rows = [
      mkRow("hired", "hired", { manager_score: 3, ...terminal }),
      mkRow("rejected", "rejected", {
        stage_id: "rejected",
        stage: stage("rejected", "terminal_negative", 3),
      }),
      mkRow("withdrew", "closed", { has_manager_round: true, ...terminal }),
      // "Hired, score missing" asks for the score: it keeps the action.
      mkRow("unscored", "hired_score_missing", terminal),
      mkRow("open", "needs_decision"),
    ];
    await mount();
    for (const id of ["hired", "rejected", "withdrew"]) {
      expect(q(`vacancy-candidates-row-${id}-score-btn`)).toBeNull();
      expect(q(`vacancy-candidates-mobile-row-${id}-score-btn`)).toBeNull();
    }
    expect(q("vacancy-candidates-row-unscored-score-btn")!.textContent).toBe(
      "Set score",
    );
    expect(q("vacancy-candidates-row-open-score-btn")).not.toBeNull();
    await click("vacancy-candidates-view-pipeline");
    expect(q("kanban-card-rejected")).not.toBeNull();
    expect(q("kanban-card-rejected-score-btn")).toBeNull();
    expect(q("kanban-card-open-score-btn")).not.toBeNull();
  });

  it("sorts a typed score with the competence percents", async () => {
    rows = [
      mkRow("a", "aligned", { manager_percent: 50 }),
      mkRow("b", "aligned", { manager_score: 3, manager_score_percent: 66.7 }),
      mkRow("c", "needs_decision"),
    ];
    await mount();
    const order = [
      ...document.querySelectorAll<HTMLElement>(
        '[data-testid^="vacancy-candidates-row-"][data-testid$="-status"]',
      ),
    ].map((el) => el.dataset.testid);
    expect(order).toEqual([
      "vacancy-candidates-row-b-status",
      "vacancy-candidates-row-a-status",
      "vacancy-candidates-row-c-status",
    ]);
  });

  it("draws a status this build does not know as a neutral chip", async () => {
    rows = [mkRow("a", "from_the_future" as DecisionStatus)];
    await mount();
    expect(q("vacancy-candidates-row-a-status")!.textContent).toBe(
      "Unknown status",
    );
  });
});

describe("The vacancy page after QA (HRP-1322, 21.12)", () => {
  it("puts Overview first in the tabs and opens on Candidates", () => {
    expect(VACANCY_TAB_KEYS.map((tab) => tab.value)).toEqual([
      "overview",
      "candidates",
      "questions",
      "assessments",
      "reports",
      "analytics",
    ]);
    // No `?tab=`, an empty one or one this build does not know: Candidates.
    expect(tabFromParam(null)).toBe("candidates");
    expect(tabFromParam("")).toBe("candidates");
    expect(tabFromParam("constructor")).toBe("candidates");
    expect(tabFromParam("overview")).toBe("overview");
    expect(tabFromParam("analytics")).toBe("analytics");
    // HRP-180: the old Profile tab lives on Overview.
    expect(tabFromParam("profile")).toBe("overview");
    // Every tab is labelled from the catalog and keeps its testid.
    for (const tab of VACANCY_TAB_KEYS) {
      expect(
        (enMessages.recruitment as Record<string, string>)[tab.labelKey],
      ).toBeTruthy();
      expect(tab.testId).toBe(`recruitment-vacancy-tab-${tab.value}`);
    }
  });

  it("lets a stage name break inside a word, in the table and on the board", async () => {
    await mount();
    // jsdom lays nothing out, so this pins the CSS that decides the line: a
    // break inside a word (`break-all`) fills the one clamped line to the
    // select's edge, where a break only at a word (`overflow-wrap`) left
    // "Interview with..." and blank space after it. The stand measures it.
    const nameIn = (testId: string) => {
      const value = q(testId)!.querySelector('[data-slot="select-value"]')!;
      expect(value.children).toHaveLength(1);
      return value.firstElementChild!;
    };
    for (const testId of [
      "vacancy-candidates-row-a-stage-select",
      "vacancy-candidates-mobile-row-a-stage-select",
    ]) {
      const name = nameIn(testId);
      expect(name.textContent).toBe("new");
      expect(name.classList).toContain("break-all");
      expect(name.classList).toContain("line-clamp-1");
      expect(name.className).not.toContain("overflow-wrap");
    }
    await click("vacancy-candidates-view-pipeline");
    expect(nameIn("kanban-card-a-stage-select").classList).toContain("break-all");
    // On the card the select stands alone in its row, as wide as the card.
    const select = q("kanban-card-a-stage-select")!;
    expect(select.parentElement).toBe(q("kanban-card-a"));
    expect(select.classList).toContain("w-full");
  });

  it("brings the board sideways to the first column with someone in it", async () => {
    // Nobody in the first column, even under "All": a waits for a decision
    // in screening, c is closed in rejected, and nobody waits for evidence.
    stages = [
      stage("new", "active", 1),
      stage("screening", "active", 2),
      stage("hired", "terminal_positive", 3),
      stage("rejected", "terminal_negative", 4),
    ];
    rows = [
      mkRow("a", "needs_decision", {
        stage_id: "screening",
        stage: stage("screening", "active", 2),
      }),
      mkRow("c", "rejected", {
        stage_id: "rejected",
        stage: stage("rejected", "terminal_negative", 4),
      }),
    ];
    // jsdom lays nothing out: the columns stand 300 px apart, the board at 0.
    const columns = stages.map((s) => `kanban-column-${s.id}`);
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        const i = columns.indexOf(this.dataset.testid ?? "");
        const shift = q("recruitment-kanban")?.scrollLeft ?? 0;
        return { left: i < 0 ? 0 : i * 300 - shift } as DOMRect;
      });
    // Nor does it scroll: scrollTo moves scrollLeft and says how.
    const scrolls: ScrollToOptions[] = [];
    Object.defineProperty(HTMLElement.prototype, "scrollTo", {
      configurable: true,
      value(this: HTMLElement, options: ScrollToOptions) {
        scrolls.push(options);
        this.scrollLeft = options.left ?? this.scrollLeft;
      },
    });
    try {
      await mount();
      await click("vacancy-candidates-view-pipeline");
      const board = () => q("recruitment-kanban")!;
      // Opened on "All": at a, in the second column - at once, not a glide
      // from the left. (jsdom never paints, so "before the first paint" -
      // the layout effect - is not provable here; the instant call is.)
      expect(board().scrollLeft).toBe(300);
      expect(scrolls).toEqual([{ left: 300, behavior: "instant" }]);
      // "Closed": c, in the fourth.
      await click("vacancy-candidates-status-filter-closed");
      expect(board().scrollLeft).toBe(900);
      // Nobody waits for evidence: the board stays where it is.
      await click("vacancy-candidates-status-filter-waiting");
      expect(q("kanban-card-c")).toBeNull();
      expect(board().scrollLeft).toBe(900);
      // "All" again: back to a.
      await click("vacancy-candidates-status-filter-all");
      expect(board().scrollLeft).toBe(300);
      // Scrolled away by hand, a click on the filter already on brings it back.
      board().scrollLeft = 0;
      await click("vacancy-candidates-status-filter-all");
      expect(board().scrollLeft).toBe(300);
      // A row saved on the board re-renders it and leaves it where it is.
      patch.mockResolvedValue(
        mkRow("a", "aligned", {
          stage_id: "screening",
          stage: stage("screening", "active", 2),
          manager_score: 3,
          version: 2,
        }),
      );
      board().scrollLeft = 120;
      await click("kanban-card-a-score-btn");
      await typeScore("3");
      await click("manager-score-dialog-save");
      expect(statusIn("kanban-card", "a")).toBe("aligned");
      expect(board().scrollLeft).toBe(120);
      // A pick glides (the board's scroll-smooth): no instant jump again.
      expect(scrolls).toHaveLength(1);
      // Back from a candidate on a narrowed board: it opens at its people,
      // at once again.
      await click("vacancy-candidates-status-filter-closed");
      await remount();
      expect(board().scrollLeft).toBe(900);
      expect(scrolls).toHaveLength(2);
      expect(scrolls.at(-1)).toEqual({ left: 900, behavior: "instant" });
    } finally {
      rect.mockRestore();
      delete (HTMLElement.prototype as { scrollTo?: unknown }).scrollTo;
    }
  });
});

describe("The short actions (HRP-1322)", () => {
  it("lets a score be saved again after someone else changed the row", async () => {
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    patch.mockRejectedValueOnce(new ApiError(412, "Precondition failed"));
    // The re-read after the 412 brings the row's new version.
    rows = [mkRow("a", "needs_decision", { version: 2 }), ...rows.slice(1)];
    await click("manager-score-dialog-save");
    expect(toastError).toHaveBeenCalledWith(
      enMessages.recruitment.candidatesTableRowChanged,
    );
    expect(q("manager-score-dialog")).not.toBeNull();

    patch.mockResolvedValueOnce(mkRow("a", "aligned", { manager_score: 3, version: 3 }));
    await click("manager-score-dialog-save");
    expect(patch).toHaveBeenLastCalledWith(
      "/recruitment/candidate-vacancies/a",
      { manager_score: 3 },
      { headers: { "If-Match": 'W/"2"' } },
    );
    expect(q("manager-score-dialog")).toBeNull();
  });

  it("keeps the dialog and the row when the save fails", async () => {
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    patch.mockRejectedValueOnce(new ApiError(500, "The server said no"));
    await click("manager-score-dialog-save");
    expect(toastError).toHaveBeenCalledWith("The server said no");
    expect(q("manager-score-dialog")).not.toBeNull();
    expect(statusIn("vacancy-candidates-row", "a")).toBe("needs_decision");
  });

  it("closes the dialog and re-reads when a round began meanwhile", async () => {
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    rows = [mkRow("a", "aligned", { has_manager_round: true }), ...rows.slice(1)];
    patch.mockRejectedValueOnce(
      new ApiError(409, "Score it in the round.", undefined, "manager_score_set_by_rounds"),
    );
    await click("manager-score-dialog-save");
    expect(q("manager-score-dialog")).toBeNull();
    expect(q("vacancy-candidates-row-a-score-btn")!.dataset.mode).toBe("rounds");
  });

  it("holds the stage select while a save of the row is on its way", async () => {
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    const save = held<CandidateVacancyEnrichedRow>();
    patch.mockReturnValueOnce(save.promise);
    await click("manager-score-dialog-save");
    expect(isDisabled(q("vacancy-candidates-row-a-stage-select"))).toBe(true);
    expect(isDisabled(q("vacancy-candidates-row-b-stage-select"))).toBe(false);
    await act(async () => save.settle(mkRow("a", "aligned", { manager_score: 3 })));
    await flush();
    expect(isDisabled(q("vacancy-candidates-row-a-stage-select"))).toBe(false);
  });

  it("does not let a re-read that left before a save put the old row back", async () => {
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("4");
    // A 412 starts a re-read; it is slow to answer.
    const reread = held<CandidateVacancyEnrichedRow[]>();
    answerEnriched = () => reread.promise;
    patch.mockRejectedValueOnce(new ApiError(412, "Precondition failed"));
    await click("manager-score-dialog-save");
    // The second save lands first.
    patch.mockResolvedValueOnce(
      mkRow("a", "scores_diverge", { manager_score: 4, score_divergence: true, version: 2 }),
    );
    await click("manager-score-dialog-save");
    expect(statusIn("vacancy-candidates-row", "a")).toBe("scores_diverge");
    // The old snapshot arrives after it.
    await act(async () => reread.settle(rows));
    await flush();
    expect(statusIn("vacancy-candidates-row", "a")).toBe("scores_diverge");
  });

  it("says when the vacancy holds more people than the list shows", async () => {
    rows = Array.from({ length: 200 }, (_, n) => mkRow(`r${n}`, "needs_decision"));
    const counted = vi.fn();
    await mount({ total: 250, onRowCountChange: counted });
    expect(enrichedUrls[0]).toContain("limit=200");
    expect(q("vacancy-candidates-truncated")!.textContent).toBe(
      "Showing the first 200 of 250 candidates; the counts above cover the people shown.",
    );
    // A cut read proves no count: it says the count has to be asked for.
    expect(counted.mock.calls).toEqual([[null]]);
    // A removal takes the rows under the limit; the vacancy still holds more.
    await click("vacancy-candidates-row-r0-delete-btn");
    await click("vacancy-candidate-delete-confirm-modal-confirm");
    expect(q("vacancy-candidates-truncated")!.textContent).toBe(
      "Showing the first 199 of 250 candidates; the counts above cover the people shown.",
    );
    expect(counted).toHaveBeenLastCalledWith(null);
    // Two hundred rows, each with its selects, take their time to draw.
  }, 30_000);

  it("counts the one past two hundred by asking the vacancy (section)", async () => {
    rows = Array.from({ length: 200 }, (_, n) => mkRow(`r${n}`, "needs_decision"));
    vacancyCount = 201;
    const { VacancyCandidatesSection } = await import(
      "@/app/(dashboard)/recruitment/requisitions/_components/VacancyCandidatesSection"
    );
    await act(async () => {
      root.render(wrap(<VacancyCandidatesSection vacancyId="vac-1" count={200} />));
    });
    await flush();
    // The page knew 200; one more was added. The cut read asks the vacancy.
    expect(q("vacancy-section-candidates")!.textContent).toContain("(201)");
    expect(q("vacancy-candidates-truncated")!.textContent).toBe(
      "Showing the first 200 of 201 candidates; the counts above cover the people shown.",
    );
  }, 30_000);

  it("does not ask the vacancy for its count on every background poll", async () => {
    vi.useFakeTimers();
    const visible = vi
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("visible");
    try {
      rows = Array.from({ length: 200 }, (_, n) =>
        mkRow(`r${n}`, "needs_decision", { ai_analysis_in_progress: n === 0 }),
      );
      const counted = vi.fn();
      await mount({ total: 250, onRowCountChange: counted });
      expect(counted.mock.calls).toEqual([[null]]);
      // An analysis is running: the table reads again quietly.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      await flush();
      expect(enrichedUrls).toHaveLength(2);
      expect(counted.mock.calls).toEqual([[null]]);
    } finally {
      visible.mockRestore();
      vi.useRealTimers();
    }
  }, 30_000);

  it("asks for the count once when a poll finds the list grown to the limit", async () => {
    vi.useFakeTimers();
    const visible = vi
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("visible");
    const people = (n: number) =>
      Array.from({ length: n }, (_, i) =>
        mkRow(`r${i}`, "needs_decision", { ai_analysis_in_progress: i === 0 }),
      );
    const tick = async () => {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      await flush();
    };
    try {
      rows = people(199);
      const counted = vi.fn();
      await mount({ total: 199, onRowCountChange: counted });
      expect(counted.mock.calls).toEqual([[199]]);
      // One more person while the analysis runs: the poll's read is cut.
      rows = people(200);
      await tick();
      expect(counted.mock.calls).toEqual([[199], [null]]);
      // Still cut on the next tick: the count is not asked for again.
      await tick();
      expect(enrichedUrls).toHaveLength(3);
      expect(counted.mock.calls).toEqual([[199], [null]]);
    } finally {
      visible.mockRestore();
      vi.useRealTimers();
    }
  }, 60_000);

  it("does not read the table again when the page renders again (section)", async () => {
    const { VacancyCandidatesSection } = await import(
      "@/app/(dashboard)/recruitment/requisitions/_components/VacancyCandidatesSection"
    );
    // The vacancy page hands a new count callback on every render.
    const render = async () => {
      await act(async () => {
        root.render(
          wrap(
            <VacancyCandidatesSection vacancyId="vac-1" count={3} onCountChange={() => {}} />,
          ),
        );
      });
      await flush();
    };
    await render();
    expect(enrichedUrls).toHaveLength(1);
    await render();
    await render();
    expect(enrichedUrls).toHaveLength(1);
  });

  it("counts by the rows when the read was not cut", async () => {
    const counted = vi.fn();
    await mount({ total: 3, onRowCountChange: counted });
    expect(q("vacancy-candidates-truncated")).toBeNull();
    expect(counted).toHaveBeenCalledWith(3);
  });

  const cancelDialog = async () => {
    const cancel = [...q("manager-score-dialog")!.querySelectorAll("button")].find(
      (b) => b.textContent === enMessages.common.cancel,
    )!;
    await act(async () => cancel.click());
    await flush();
  };

  it("takes the re-read after a 412 even when another row was saved meanwhile", async () => {
    rows = [mkRow("a", "needs_decision"), mkRow("b", "needs_decision")];
    await mount();
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    const reread = held<CandidateVacancyEnrichedRow[]>();
    answerEnriched = () => reread.promise;
    patch.mockRejectedValueOnce(new ApiError(412, "Precondition failed"));
    await click("manager-score-dialog-save");
    await cancelDialog();
    // Someone saves b while the re-read is out.
    await click("vacancy-candidates-row-b-score-btn");
    await typeScore("2");
    patch.mockResolvedValueOnce(mkRow("b", "aligned", { manager_score: 2, version: 2 }));
    await click("manager-score-dialog-save");
    // The re-read left before b was saved: it brings a's new version and b's old one.
    await act(async () =>
      reread.settle([
        mkRow("a", "needs_decision", { version: 2 }),
        mkRow("b", "needs_decision", { version: 1 }),
      ]),
    );
    await flush();
    expect(statusIn("vacancy-candidates-row", "b")).toBe("aligned");
    // a goes out with the version the re-read brought, not a second 412.
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    patch.mockResolvedValueOnce(mkRow("a", "aligned", { manager_score: 3, version: 3 }));
    await click("manager-score-dialog-save");
    expect(patch).toHaveBeenLastCalledWith(
      "/recruitment/candidate-vacancies/a",
      { manager_score: 3 },
      { headers: { "If-Match": 'W/"2"' } },
    );
  });

  it("shows a person added while a save was on its way", async () => {
    rows = [mkRow("a", "needs_decision")];
    await mount();
    // Someone was added: the table reads again, slowly.
    const reread = held<CandidateVacancyEnrichedRow[]>();
    answerEnriched = () => reread.promise;
    await mount({ reloadToken: 1 });
    await click("vacancy-candidates-row-a-score-btn");
    await typeScore("3");
    patch.mockResolvedValueOnce(mkRow("a", "aligned", { manager_score: 3, version: 2 }));
    await click("manager-score-dialog-save");
    await act(async () =>
      reread.settle([mkRow("a", "needs_decision"), mkRow("d", "needs_decision")]),
    );
    await flush();
    expect(q("vacancy-candidates-row-d")).not.toBeNull();
    expect(statusIn("vacancy-candidates-row", "a")).toBe("aligned");
  });

  it("does not bring a removed person back from a read that left before", async () => {
    const counted = vi.fn();
    await mount({ total: 3, onRowCountChange: counted });
    const reread = held<CandidateVacancyEnrichedRow[]>();
    answerEnriched = () => reread.promise;
    await mount({ total: 3, onRowCountChange: counted, reloadToken: 1 });
    await click("vacancy-candidates-row-b-delete-btn");
    await click("vacancy-candidate-delete-confirm-modal-confirm");
    expect(q("vacancy-candidates-row-b")).toBeNull();
    expect(counted).toHaveBeenLastCalledWith(2);
    // The read that left before the removal still holds b.
    await act(async () => reread.settle(rows));
    await flush();
    expect(q("vacancy-candidates-row-b")).toBeNull();
    expect(counted).toHaveBeenLastCalledWith(2);
  });
});

describe("The candidate page rail (HRP-1322)", () => {
  const APPLICATION = {
    cv_id: "a",
    vacancy_id: "vac-1",
    vacancy_title: "Golang Developer",
    vacancy_status: "open",
  } as CandidateVacancyApplication;

  async function mountRail(reloadToken = 0) {
    await act(async () => {
      root.render(
        wrap(
          <CandidateDecisionRail
            candidateId="cand-a"
            application={APPLICATION}
            reloadToken={reloadToken}
            onChanged={() => {}}
          />,
        ),
      );
    });
    await flush();
  }

  it("shows the queue's own row and acts through the same PATCH", async () => {
    rows = [mkRow("a", "needs_decision")];
    await mountRail();
    expect(enrichedUrls).toEqual([
      "/recruitment/vacancies/vac-1/candidates/enriched?candidate_id=cand-a",
    ]);
    expect(q("candidate-decision-rail-status")!.dataset.status).toBe(
      "needs_decision",
    );
    expect(q("candidate-decision-rail-ai-score")!.textContent).toBe("2.5\u00a0/\u00a04");
    expect(q("candidate-decision-rail-manager-score")!.textContent).toBe(
      enMessages.recruitment.candidatesTableManagerNotAssessed,
    );
    expect(q("candidate-decision-rail-score-btn")!.dataset.mode).toBe("dialog");
  });

  it("asks before hiring, then moves the candidate to the hired stage", async () => {
    rows = [mkRow("a", "needs_decision")];
    patch.mockResolvedValue(
      mkRow("a", "hired_score_missing", {
        stage_id: "hired",
        stage: stage("hired", "terminal_positive", 2),
        version: 2,
      }),
    );
    await mountRail();
    await click("candidate-decision-rail-hire-btn");
    const confirm = q("vacancy-stage-terminal-confirm-modal")!;
    expect(confirm.textContent).toContain("Cancel");
    expect(patch).not.toHaveBeenCalled();
    await click("vacancy-stage-terminal-confirm-modal-confirm");
    expect(patch).toHaveBeenCalledWith(
      "/recruitment/candidate-vacancies/a",
      { stage_id: "hired" },
      { headers: { "If-Match": 'W/"1"' } },
    );
    expect(q("candidate-decision-rail-status")!.dataset.status).toBe(
      "hired_score_missing",
    );
    // A closed candidacy offers no Hire / Reject.
    expect(q("candidate-decision-rail-hire-btn")).toBeNull();
    // HRP-1331: hired without a score still asks for it.
    expect(q("candidate-decision-rail-score-btn")!.textContent).toBe("Set score");
  });

  it("offers the score only where the candidacy still asks for it, by the shared rule (HRP-1331)", async () => {
    const hired = { stage_id: "hired", stage: stage("hired", "terminal_positive", 2) };
    const cases: [DecisionStatus, Partial<CandidateVacancyEnrichedRow>, string | null][] = [
      ["hired", { manager_score: 3, ...hired }, null],
      ["rejected", { stage_id: "rejected", stage: stage("rejected", "terminal_negative", 3) }, null],
      ["closed", { stage_id: "withdrew", stage: stage("withdrew", "terminal_neutral", 4) }, null],
      // "Hired, score missing" asks for exactly that.
      ["hired_score_missing", hired, "Set score"],
    ];
    let reload = 0;
    for (const [status, over, action] of cases) {
      rows = [mkRow("a", status, over)];
      await mountRail(reload++);
      expect(q("candidate-decision-rail-status")!.dataset.status).toBe(status);
      expect(q("candidate-decision-rail-score-btn")?.textContent ?? null).toBe(action);
      // An outcome is there: no Hire / Reject, whatever the score.
      expect(q("candidate-decision-rail-hire-btn")).toBeNull();
      expect(q("candidate-decision-rail-reject-btn")).toBeNull();
    }
  });

  it("ends the candidacy on either signal when the status and the stage disagree (HRP-1331)", async () => {
    const cases: [string, Partial<CandidateVacancyEnrichedRow>][] = [
      // A final status on a stage that is not terminal (the default "new").
      ["rejected", {}],
      // A status this build does not know, on a terminal stage.
      ["on_probation", { stage_id: "hired", stage: stage("hired", "terminal_positive", 2) }],
    ];
    let reload = 10;
    for (const [status, over] of cases) {
      rows = [mkRow("a", status as DecisionStatus, over)];
      await mountRail(reload++);
      expect(q("candidate-decision-rail-status")!.dataset.status).toBe(status);
      expect(q("candidate-decision-rail-hire-btn")).toBeNull();
      expect(q("candidate-decision-rail-reject-btn")).toBeNull();
      // The score action follows the same rule: nothing to score here.
      expect(q("candidate-decision-rail-score-btn")).toBeNull();
    }
    // And an open candidacy on an open stage still decides.
    rows = [mkRow("a", "needs_decision")];
    await mountRail(reload++);
    expect(q("candidate-decision-rail-hire-btn")).not.toBeNull();
    expect(q("candidate-decision-rail-reject-btn")).not.toBeNull();
    expect(q("candidate-decision-rail-score-btn")).not.toBeNull();
  });

  it("shows only the overall scores when they are what diverges", async () => {
    rows = [
      mkRow("a", "scores_diverge", {
        manager_score: 4,
        score_divergence: true,
        overall_divergence: true,
      }),
    ];
    await mountRail();
    expect(q("candidate-decision-rail-divergence-overall")!.textContent).toBe(
      "Overall scores: manager 4.0\u00a0/\u00a04, AI 2.5\u00a0/\u00a04",
    );
    expect(q("candidate-decision-rail-divergence-competences")).toBeNull();
  });

  it("shows the diverging competences with the way to the canvas when they diverge", async () => {
    rows = [
      mkRow("a", "scores_diverge", {
        manager_score: 2.5,
        score_divergence: true,
        divergence_count: 2,
        profile_competence_count: 5,
      }),
    ];
    await mountRail();
    expect(q("candidate-decision-rail-divergence-overall")).toBeNull();
    expect(
      q("candidate-decision-rail-divergence-competences")!.textContent,
    ).toContain("2/5");
    expect(
      q("candidate-decision-rail-divergence-canvas")!.getAttribute("href"),
    ).toBe(
      "/recruitment/requisitions/vac-1/assessments/canvas?filter=divergences&candidates=a&back=candidate",
    );
    // The dialog says why an equal overall score may leave the status.
    await click("candidate-decision-rail-score-btn");
    expect(q("manager-score-dialog-competences-note")).not.toBeNull();
  });

  it("sends a candidacy with a round to the rounds", async () => {
    rows = [mkRow("a", "aligned", { manager_score: 3, has_manager_round: true })];
    await mountRail();
    expect(q("candidate-decision-rail-score-btn")!.getAttribute("href")).toBe(
      "/recruitment/candidates/cand-a?vacancyId=vac-1#manager-assessments",
    );
  });

  it("keeps what it showed when a re-read fails, and can try again", async () => {
    rows = [mkRow("a", "needs_decision")];
    await mountRail();
    answerEnriched = () => Promise.reject(new Error("offline"));
    await mountRail(1);
    expect(q("candidate-decision-rail-status")!.dataset.status).toBe(
      "needs_decision",
    );
    expect(q("candidate-decision-rail-refresh-failed")).not.toBeNull();
    // While the retry is out the button says so and takes no second press.
    let again = held<CandidateVacancyEnrichedRow[]>();
    answerEnriched = () => again.promise;
    await click("candidate-decision-rail-retry");
    expect(isDisabled(q("candidate-decision-rail-retry"))).toBe(true);
    expect(q("candidate-decision-rail-retry")!.getAttribute("aria-busy")).toBe(
      "true",
    );
    // A failed retry hands the button back.
    await act(async () => again.fail(new Error("offline")));
    await flush();
    expect(isDisabled(q("candidate-decision-rail-retry"))).toBe(false);
    again = held<CandidateVacancyEnrichedRow[]>();
    await click("candidate-decision-rail-retry");
    await act(async () => again.settle(rows));
    await flush();
    expect(q("candidate-decision-rail-refresh-failed")).toBeNull();
  });

  it("tells a failed first read from a candidacy that is not on the list", async () => {
    answerEnriched = () => Promise.reject(new Error("offline"));
    await mountRail();
    expect(q("candidate-decision-rail-failed")).not.toBeNull();
    expect(q("candidate-decision-rail-retry")).not.toBeNull();

    act(() => root.unmount());
    root = createRoot(container);
    answerEnriched = () => Promise.resolve([]);
    await mountRail();
    expect(q("candidate-decision-rail-failed")).toBeNull();
    expect(q("candidate-decision-rail-empty")!.textContent).toBe(
      enMessages.recruitment.decisionRailNoRow,
    );
  });

  it("says it is loading, not that it is loading candidates", async () => {
    answerEnriched = () => new Promise(() => {});
    await mountRail();
    expect(q("candidate-decision-rail-loading")!.textContent).toBe(
      enMessages.common.loading,
    );
  });
});

describe("Against the role profile (HRP-1322)", () => {
  const competence = (id: string) => ({ id, name: `Competence ${id}` });
  const cell = (competence_id: string, ai_status: string, ai_score: number | null) => ({
    competence_id,
    manager_score: null,
    manager_evaluator_count: 0,
    ai_score,
    ai_status,
    divergence: false,
    manager_percent: null,
    ai_percent: null,
  });
  const matrix = (cells: unknown[]) => ({
    min_score: 1,
    max_score: 4,
    competences: [competence("x"), competence("y"), competence("z")],
    candidates: [{ candidate_vacancy_id: "a", cells }],
  });

  async function mountCard(canRunAnalysis = true) {
    await act(async () => {
      root.render(
        wrap(
          <RoleCoverageCard
            vacancyId="vac-1"
            cvId="a"
            reloadToken={0}
            canRunAnalysis={canRunAnalysis}
          />,
        ),
      );
    });
    await flush();
  }

  it("holds its place while the matrix loads", async () => {
    answerMatrix = () => new Promise(() => {});
    await mountCard();
    expect(q("candidate-section-role-coverage-loading")).not.toBeNull();
  });

  it("calls a competence found only when the AI scored it above the bottom of the scale", async () => {
    answerMatrix = () =>
      Promise.resolve(
        matrix([cell("x", "ready", 3), cell("y", "ready", 1), cell("z", "missing", null)]),
      );
    await mountCard();
    const status = (id: string) =>
      q(`candidate-section-role-coverage-${id}`)!.dataset.status;
    expect([status("x"), status("y"), status("z")]).toEqual([
      "found",
      "not_found",
      "not_checked",
    ]);
    expect(q("candidate-section-role-coverage-summary")!.textContent).toBe(
      "Found 1 of 3 profile competences.",
    );
  });

  it("points to AI Insights only for whoever has it", async () => {
    answerMatrix = () => Promise.resolve(matrix([]));
    await mountCard(true);
    expect(q("candidate-section-role-coverage-not-analysed")!.textContent).toBe(
      enMessages.recruitment.roleCoverageNotAnalysed,
    );
    act(() => root.unmount());
    root = createRoot(container);
    await mountCard(false);
    expect(q("candidate-section-role-coverage-not-analysed")!.textContent).toBe(
      enMessages.recruitment.roleCoverageNotAnalysedReader,
    );
  });

  it("is not a card at all when the matrix cannot be read", async () => {
    await mountCard();
    expect(q("candidate-section-role-coverage")).toBeNull();
  });
});

describe("The shared search (HRP-1322)", () => {
  const type = async (value: string) => {
    const input = q("recruitment-search-input") as HTMLInputElement;
    await act(async () => {
      Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype,
        "value",
      )!.set!.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    // The debounce, then the answer.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
  };

  beforeEach(() => {
    vi.useFakeTimers();
    searched.length = 0;
    answerSearch = () => Promise.resolve(found);
    found = {
      vacancies_truncated: false,
      people_truncated: false,
      vacancies: [
        {
          id: "vac-1",
          title: "Golang Developer",
          status: "open",
          position_title: "Backend Developer",
          division_name: "Backend",
        },
      ],
      people: [
        {
          candidate_id: "cand-1",
          candidate_name: "Yuri Zakharov",
          source: "resume",
          snippet: "…four years of Golang at a marketplace…",
          vacancy_id: "vac-1",
          vacancy_title: "Golang Developer",
        },
        {
          candidate_id: "cand-2",
          candidate_name: "Golan Heights",
          source: "name",
          snippet: null,
          vacancy_id: null,
          vacancy_title: null,
        },
      ],
    };
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  async function mountSearch() {
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale="en" messages={enMessages}>
          <RecruitmentSearch />
        </NextIntlClientProvider>,
      );
    });
  }

  it("asks only from two characters on and shows vacancies and people in two groups", async () => {
    await mountSearch();
    expect(q("recruitment-search-results")).toBeNull();
    await type("g");
    expect(searched).toEqual([]);
    expect(q("recruitment-search-results")!.textContent).toBe(
      "Type at least 2 characters.",
    );

    await type("  golan  ");
    // Trimmed and encoded - the URL the router test pins.
    expect(searched).toEqual(["/recruitment/search?q=golan"]);
    expect(q("recruitment-search-vacancies")!.textContent).toContain(
      "Vacancies · 1",
    );
    expect(q("recruitment-search-people")!.textContent).toContain("People · 2");
    // The match is marked in the title and in the text around it.
    const marks = [...document.querySelectorAll("mark")].map(
      (m) => m.textContent,
    );
    expect(marks).toEqual(["Golan", "Golan", "Golan"]);
    expect(
      q("recruitment-search-person-cand-1-snippet")!.textContent,
    ).toContain("four years of Golang");
  });

  it("opens a vacancy and a person as pages, the person in the vacancy of the match", async () => {
    await mountSearch();
    await type("golan");
    const href = (testId: string) =>
      q(testId)!.querySelector("a")!.getAttribute("href");
    expect(href("recruitment-search-vacancy-vac-1")).toBe(
      "/recruitment/requisitions/vac-1",
    );
    expect(href("recruitment-search-person-cand-1")).toBe(
      "/recruitment/candidates/cand-1?vacancyId=vac-1",
    );
    // Someone on no vacancy the reader may open: the page alone.
    expect(href("recruitment-search-person-cand-2")).toBe(
      "/recruitment/candidates/cand-2",
    );
  });

  it("puts the results away on a click elsewhere and keeps the query", async () => {
    await mountSearch();
    await type("golan");
    expect(q("recruitment-search-results")).not.toBeNull();
    await act(async () => {
      document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    });
    expect(q("recruitment-search-results")).toBeNull();
    expect((q("recruitment-search-input") as HTMLInputElement).value).toBe(
      "golan",
    );
  });

  const input = () => q("recruitment-search-input") as HTMLInputElement;
  const press = async (target: HTMLElement, key: string) => {
    let event!: KeyboardEvent;
    await act(async () => {
      event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
      target.dispatchEvent(event);
    });
    return event;
  };

  it("puts the results away on Escape and keeps the query, from the field or a result", async () => {
    await mountSearch();
    await type("golan");
    act(() => input().focus());
    const fromField = await press(input(), "Escape");
    // The browser's own "Escape clears a search field" is held back.
    expect(fromField.defaultPrevented).toBe(true);
    expect(q("recruitment-search-results")).toBeNull();
    expect(input().value).toBe("golan");
    // A second Escape on a closed panel does not clear the query either.
    expect((await press(input(), "Escape")).defaultPrevented).toBe(true);
    expect(input().value).toBe("golan");

    // The field brings the results back; Escape on a result link closes
    // them, returns focus to the field and the query stays.
    await act(async () => input().click());
    const link = q("recruitment-search-vacancy-vac-1")!.querySelector("a")!;
    act(() => link.focus());
    await press(link, "Escape");
    expect(q("recruitment-search-results")).toBeNull();
    expect(document.activeElement).toBe(input());
    expect(input().value).toBe("golan");
  });

  it("closes when focus leaves the search, and a result click keeps the query", async () => {
    await mountSearch();
    await type("golan");
    const outside = document.createElement("button");
    document.body.appendChild(outside);
    act(() => input().focus());
    act(() => outside.focus());
    expect(q("recruitment-search-results")).toBeNull();
    outside.remove();

    await act(async () => input().click());
    await act(async () => {
      q("recruitment-search-person-cand-1")!.querySelector("a")!.click();
    });
    expect(q("recruitment-search-results")).toBeNull();
    expect(input().value).toBe("golan");
  });

  it("lets a snippet be selected and keeps the results open meanwhile", async () => {
    await mountSearch();
    await type("golan");
    act(() => input().focus());
    const press = (el: Element) => {
      const event = new MouseEvent("mousedown", { bubbles: true, cancelable: true });
      el.dispatchEvent(event);
      return event.defaultPrevented;
    };
    // A press on a result keeps the focus in the field, so the click lands.
    expect(press(q("recruitment-search-person-cand-1")!.querySelector("a")!)).toBe(true);
    // A press on the text is the browser's: selection works, and the focus
    // it moves goes to the results, which stay open.
    const snippet = q("recruitment-search-person-cand-1-snippet")!;
    expect(press(snippet)).toBe(false);
    act(() => q("recruitment-search-results")!.focus());
    expect(q("recruitment-search-results")).not.toBeNull();
    expect(document.activeElement).toBe(q("recruitment-search-results"));
  });

  it("tells the field and the reader what is going on", async () => {
    await mountSearch();
    // Longer queries are refused by the server; the field stops at its limit.
    expect(input().maxLength).toBe(200);
    expect(input().getAttribute("aria-expanded")).toBe("false");
    await type("golan");
    expect(input().getAttribute("aria-expanded")).toBe("true");
    expect(input().getAttribute("aria-controls")).toBe(
      q("recruitment-search-results")!.id,
    );
    const status = q("recruitment-search-status")!;
    expect(status.getAttribute("aria-live")).toBe("polite");
    expect(status.textContent).toBe("Vacancies: 1. People: 2.");
  });

  it("says when a group was cut at the limit", async () => {
    found = { ...found, people_truncated: true };
    await mountSearch();
    await type("golan");
    expect(q("recruitment-search-people")!.textContent).toContain("People · 2+");
    expect(q("recruitment-search-vacancies")!.textContent).toContain(
      "Vacancies · 1",
    );
    expect(q("recruitment-search-truncated")!.textContent).toBe(
      enMessages.recruitment.searchTruncated,
    );
    expect(q("recruitment-search-status")!.textContent).toBe(
      "Vacancies: 1. People: 2+.",
    );
  });

  it("offers to try the same query again after a failure", async () => {
    answerSearch = () => Promise.reject(new Error("boom"));
    await mountSearch();
    await type("golan");
    expect(q("recruitment-search-failed")).not.toBeNull();
    answerSearch = () => Promise.resolve(found);
    await click("recruitment-search-retry");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(searched).toEqual([
      "/recruitment/search?q=golan",
      "/recruitment/search?q=golan",
    ]);
    expect(q("recruitment-search-failed")).toBeNull();
    expect(q("recruitment-search-vacancy-vac-1")).not.toBeNull();
  });

  it("never shows the answer to an older query", async () => {
    const held: Record<string, (r: RecruitmentSearchResult) => void> = {};
    answerSearch = (url) =>
      new Promise((resolve) => {
        held[url] = resolve;
      });
    await mountSearch();
    await type("golan");
    await type("golang dev");
    const older = "/recruitment/search?q=golan";
    const newer = "/recruitment/search?q=golang%20dev";
    expect(searched).toEqual([older, newer]);
    await act(async () => held[newer]({ ...found, people: [] }));
    // The older answer lands last and is not the current query's.
    await act(async () => held[older](found));
    expect(q("recruitment-search-people")!.textContent).toContain("People · 0");
  });

  it("marks every occurrence where it is, whatever case folding does", async () => {
    found = {
      ...found,
      vacancies: [],
      people: [
        {
          candidate_id: "cand-3",
          candidate_name: "İrem Go",
          source: "resume",
          snippet: "İstanbul go-to Go person, GO",
          vacancy_id: null,
          vacancy_title: null,
        },
      ],
    };
    await mountSearch();
    await type("go");
    const marks = [
      ...q("recruitment-search-person-cand-3-snippet")!.querySelectorAll("mark"),
    ].map((m) => m.textContent);
    expect(marks).toEqual(["go", "Go", "GO"]);
  });
});

describe("The queue status vocabulary (HRP-1322)", () => {
  const STATUSES: DecisionStatus[] = [
    "needs_evidence",
    "needs_decision",
    "scores_diverge",
    "aligned",
    "hired_score_missing",
    "hired",
    "rejected",
    "closed",
  ];

  it("files every status under one of three queues", () => {
    expect(STATUSES.map(decisionBucket)).toEqual([
      "waiting",
      "decide",
      "decide",
      "decide",
      // Hired without the manager's score still asks for something.
      "decide",
      "closed",
      "closed",
      // The candidate withdrew: closed, not waiting for anyone.
      "closed",
    ]);
  });

  it("names every status in every catalog, in the ticket's words in English", () => {
    // Catalogs are discovered: ru.json is not in the public repo.
    const dir = resolve(__dirname, "../../messages");
    const catalogs = readdirSync(dir)
      .filter((file) => file.endsWith(".json"))
      .map(
        (file) =>
          [
            basename(file, ".json"),
            JSON.parse(readFileSync(resolve(dir, file), "utf8")).recruitment,
          ] as [string, Record<string, string>],
      );
    const keys = [
      "decisionStatusNeedsEvidence",
      "decisionStatusNeedsDecision",
      "decisionStatusScoresDiverge",
      "decisionStatusAligned",
      "decisionStatusHiredScoreMissing",
      "decisionStatusHired",
      "decisionStatusRejected",
      "decisionStatusClosed",
    ];
    for (const [locale, catalog] of catalogs) {
      for (const key of keys) expect(catalog[key], `${locale}.${key}`).toBeTruthy();
    }
    const en = catalogs.find(([locale]) => locale === "en")![1];
    expect(keys.map((key) => en[key])).toEqual([
      "Needs evidence",
      "Needs a decision",
      "Scores diverge",
      "Aligned",
      "Hired, score missing",
      "Hired",
      "Rejected",
      "Closed",
    ]);
  });
});
