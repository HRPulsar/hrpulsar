// @vitest-environment jsdom
//
// HRP-1322 — a round created while the rounds list is being read. The read
// that left before the round can answer after it, with or without the new
// round in it: the round is read again after its POST, so it shows once,
// stays selected, and the rounds and evaluators of the candidacy stay on
// screen with it. And a round created on one vacancy never lands on another
// one's rounds when the vacancy select moves while the POST is out.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const round = (id: string, type: string) => ({
  id,
  type,
  round_number: type === "interview" ? 1 : null,
  status: "in_progress",
  completed_at: null,
  archived_at: null,
  invites: [],
  evaluators: [],
});

const INTERVIEW = round("r-interview", "interview");
const FINAL = round("r-final", "final");
const OTHER = round("r-other", "interview");

// Each rounds read is held until the test answers it - the latest read of
// a candidacy by its id.
const pendingRounds = new Map<string, (rows: unknown[]) => void>();
const failingRounds = new Map<string, (err: Error) => void>();
const answerRounds = (rows: unknown[], cvId = "cv-1") =>
  pendingRounds.get(cvId)!(rows);
// A held POST answers when the test says so.
let holdPost = false;
let answerPost: (row: unknown) => void = () => {};
// The evaluator sheets of a round, as the server lists them.
let sheets: unknown[] = [];

vi.mock("@/lib/api", () => ({
  ApiError: Error,
  api: {
    get: vi.fn((url: string) => {
      if (url.endsWith("/assessment-rounds")) {
        return new Promise((resolve, reject) => {
          pendingRounds.set(url.split("/")[3]!, resolve);
          failingRounds.set(url.split("/")[3]!, reject);
        });
      }
      if (/^\/recruitment\/vacancies\/vac-\d\/profile/.test(url))
        return Promise.resolve({ profile_data: { competences: [] } });
      if (/^\/recruitment\/vacancies\/vac-\d$/.test(url))
        return Promise.resolve({ assessment_scale_snapshot: null });
      if (url.endsWith("/assessments")) return Promise.resolve(sheets);
      if (url === "/auth/me") return Promise.resolve({ id: AUTH_USER.id });
      if (url.endsWith("/aggregate"))
        return Promise.resolve({
          average: null,
          average_weight: null,
          divergence_threshold: 1,
          can_complete: false,
          unscored_critical_ids: [],
          competences: [],
        });
      return Promise.resolve([]);
    }),
    patch: vi.fn(() => Promise.resolve({})),
    post: vi.fn(() =>
      holdPost
        ? new Promise((resolve) => {
            answerPost = resolve;
          })
        : Promise.resolve(FINAL),
    ),
  },
}));

vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user: AUTH_USER }),
}));

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));

const AUTH_USER = {
  id: "u-admin",
  roles: ["admin"],
  sections: { recruitment: "manage" },
};

const { ManagerAssessmentSection } = await import(
  "@/components/recruitment/manager-assessment-section"
);

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  holdPost = false;
  sheets = [];
  pendingRounds.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const flush = async () => {
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
};

const tabs = (id: string) =>
  container.querySelectorAll(`[data-testid="assessment-round-tab-${id}"]`);

const VACANCIES = [
  { id: "cv-1", vacancy_id: "vac-1", vacancy_title: "Engineer" },
  { id: "cv-2", vacancy_id: "vac-2", vacancy_title: "Designer" },
];

async function mount(vacancies = VACANCIES.slice(0, 1)) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ManagerAssessmentSection
          vacancies={vacancies}
          initialVacancyId="vac-1"
        />
      </NextIntlClientProvider>,
    );
  });
  await flush();
}

async function addFinal() {
  const add = container.querySelector<HTMLButtonElement>(
    '[data-testid="assessment-round-add-final"]',
  );
  expect(add).not.toBeNull();
  await act(async () => add!.click());
  await flush();
}

async function selectVacancy(cvId: string) {
  const select = container.querySelector<HTMLSelectElement>(
    '[data-testid="candidate-section-assessments"] select',
  )!;
  await act(async () => {
    select.value = cvId;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await flush();
}

const spinning = () =>
  container.querySelector(
    '[data-testid="candidate-section-assessments"] .animate-spin',
  );
const selected = (id: string) =>
  tabs(id)[0]?.className.includes("bg-primary") ?? false;

// The first read is still on its way when the recruiter adds the Final
// round; that read is handed back, the one sent after the POST is held.
async function mountAndCreateFinal() {
  await mount();
  const first = pendingRounds.get("cv-1")!;
  await addFinal();
  expect(pendingRounds.get("cv-1")).not.toBe(first);
  return first;
}

describe("A round created during a rounds read (HRP-1322)", () => {
  it("shows once when the late read already holds it (31e18090)", async () => {
    const first = await mountAndCreateFinal();
    await act(async () => answerRounds([INTERVIEW, FINAL]));
    await flush();
    await act(async () => first([INTERVIEW, FINAL]));
    await flush();
    expect(tabs(FINAL.id)).toHaveLength(1);
    expect(tabs(INTERVIEW.id)).toHaveLength(1);
  });

  it("stays, and stays selected, when the late read does not hold it", async () => {
    const first = await mountAndCreateFinal();
    // The read that left before the round lands first, without it; then
    // the one sent after the POST.
    await act(async () => first([INTERVIEW]));
    await flush();
    await act(async () => answerRounds([INTERVIEW, FINAL]));
    await flush();
    expect(tabs(INTERVIEW.id)).toHaveLength(1);
    expect(tabs(FINAL.id)).toHaveLength(1);
    expect(selected(FINAL.id)).toBe(true);
    // The dropped read hands the spinner back instead of leaving it on.
    expect(spinning()).toBeNull();
  });

  it("keeps the strip and the new round when the read after it fails", async () => {
    await mount();
    await act(async () => answerRounds([INTERVIEW]));
    await flush();
    await addFinal();
    // The POST went through; the read sent after it does not.
    await act(async () => failingRounds.get("cv-1")!(new Error("offline")));
    await flush();
    expect(tabs(INTERVIEW.id)).toHaveLength(1);
    expect(tabs(FINAL.id)).toHaveLength(1);
    expect(selected(FINAL.id)).toBe(true);
    expect(spinning()).toBeNull();
    const { toast } = await import("sonner");
    expect(toast.error).toHaveBeenCalledWith(
      enMessages.recruitment.managerAssessmentRoundsRefreshFailed,
    );
  });

  it("keeps an evaluator added while the round was created", async () => {
    await mount();
    await act(async () => answerRounds([INTERVIEW]));
    await flush();
    // The recruiter starts scoring Interview: the rounds are read again.
    sheets = [
      {
        id: "s-1",
        round_id: INTERVIEW.id,
        evaluator_type: "user",
        evaluator_user_id: AUTH_USER.id,
        evaluator_invite_id: null,
        evaluator_display_name: "Admin",
        status: "draft",
        final_notes: null,
        competence_scores: [],
        indicator_scores: [],
      },
    ];
    const start = [...container.querySelectorAll("button")].find(
      (b) => b.textContent === enMessages.recruitment.managerAssessmentStartScoring,
    )!;
    await act(async () => start.click());
    await flush();
    const withEvaluator = pendingRounds.get("cv-1")!;
    // Before that read answers, the Final round is created.
    await addFinal();
    expect(tabs(FINAL.id)).toHaveLength(1);
    const scored = {
      ...INTERVIEW,
      evaluators: [
        { user_id: AUTH_USER.id, full_name: "Admin", initials: "AD", submitted: false },
      ],
    };
    await act(async () => answerRounds([scored, FINAL]));
    await flush();
    await act(async () => withEvaluator([scored]));
    await flush();
    expect(tabs(FINAL.id)).toHaveLength(1);
    expect(selected(FINAL.id)).toBe(true);
    await act(async () =>
      container
        .querySelector<HTMLElement>(`[data-testid="assessment-round-tab-${INTERVIEW.id}"]`)!
        .click(),
    );
    await flush();
    expect(
      container.querySelector(`[data-testid="assessment-round-evaluator-${AUTH_USER.id}"]`),
    ).not.toBeNull();
  });
});

describe("The vacancy select moves while a round is created (HRP-1322)", () => {
  it("leaves the round of the vacancy left behind off the next one", async () => {
    holdPost = true;
    await mount(VACANCIES);
    await act(async () => answerRounds([INTERVIEW]));
    await flush();
    await addFinal();
    // Final on Engineer is out; the recruiter moves to Designer.
    await selectVacancy("cv-2");
    await act(async () => answerRounds([OTHER], "cv-2"));
    await flush();
    await act(async () => answerPost(FINAL));
    await flush();
    expect(tabs(FINAL.id)).toHaveLength(0);
    expect(tabs(INTERVIEW.id)).toHaveLength(0);
    expect(tabs(OTHER.id)).toHaveLength(1);
    expect(selected(OTHER.id)).toBe(true);
  });

  it("opens the round when the select is back before its rounds land", async () => {
    holdPost = true;
    await mount(VACANCIES);
    await act(async () => answerRounds([INTERVIEW]));
    await flush();
    await addFinal();
    await selectVacancy("cv-2");
    await act(async () => answerRounds([OTHER], "cv-2"));
    await flush();
    // Back on Engineer: its rounds are being read again when the POST answers.
    await selectVacancy("cv-1");
    await act(async () => answerPost(FINAL));
    await flush();
    // The read that answers is the one sent after the POST - it holds Final.
    await act(async () => answerRounds([INTERVIEW, FINAL]));
    await flush();
    expect(tabs(OTHER.id)).toHaveLength(0);
    expect(tabs(FINAL.id)).toHaveLength(1);
    expect(selected(FINAL.id)).toBe(true);
    expect(spinning()).toBeNull();
  });

  it("keeps the spinner while a newer read is out", async () => {
    await mount(VACANCIES);
    const first = pendingRounds.get("cv-1")!;
    await selectVacancy("cv-2");
    // The read of the vacancy left behind answers late: dropped, and the
    // spinner stays on for the read that is still out.
    await act(async () => first([INTERVIEW]));
    await flush();
    expect(tabs(INTERVIEW.id)).toHaveLength(0);
    expect(spinning()).not.toBeNull();
    await act(async () => answerRounds([OTHER], "cv-2"));
    await flush();
    expect(spinning()).toBeNull();
  });
});
