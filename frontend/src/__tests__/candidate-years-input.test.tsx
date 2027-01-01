// @vitest-environment jsdom
//
// HRP-1381 — the years field of the candidate's personal data: the spinner
// stops at 0 and 80, a sign or a fraction cannot be typed, and what is saved
// is what the field shows. The page is mounted with its other blocks stubbed.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const card = {
  id: "cand-1",
  full_name: "Ada",
  email: null,
  phone: null,
  linkedin_url: null,
  location: null,
  current_position: "Lead",
  years_of_experience: 0 as number | null,
  source: null,
  notes: null,
  parsed_resume_jsonb: null,
  is_employee: false,
  candidate_files: [],
  vacancy_applications: [],
};
const send = vi.fn();
const toastError = vi.fn();

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: {
    get: vi.fn(() => Promise.resolve({})),
    getWithMeta: vi.fn(() =>
      Promise.resolve({ data: card, headers: new Headers() }),
    ),
    sendWithMeta: (...args: unknown[]) => send(...args),
  },
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({
    canManageSection: () => true,
    canViewSection: () => true,
    seesAllHiring: true,
  }),
}));
vi.mock("@/context/auth-context", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "cand-1" }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: (...a: unknown[]) => toastError(...a) },
}));
vi.mock("@/components/recruitment/ai-insights-section", () => ({ AiInsightsSection: () => null }));
vi.mock("@/components/recruitment/candidate-decision-rail", () => ({ CandidateDecisionRail: () => null }));
vi.mock("@/components/recruitment/recruitment-search", () => ({ RecruitmentSearch: () => null }));
vi.mock("@/components/recruitment/role-coverage-card", () => ({ RoleCoverageCard: () => null }));
vi.mock("@/components/recruitment/candidate-interviews-section", () => ({ CandidateInterviewsSection: () => null }));
vi.mock("@/components/recruitment/interview-question-sets", () => ({ InterviewQuestionSets: () => null }));
vi.mock("@/components/recruitment/manager-assessment-section", () => ({ ManagerAssessmentSection: () => null }));
vi.mock("@/components/recruitment/parsed-resume-editor", () => ({ ParsedResumeEditor: () => null }));
vi.mock("@/components/recruitment/vacancy-applications-card", () => ({ VacancyApplicationsCard: () => null }));

const { default: CandidateDetailPage } = await import(
  "@/app/(dashboard)/recruitment/candidates/[id]/page"
);

let container: HTMLDivElement;
let root: Root;
const q = (id: string) =>
  document.querySelector<HTMLElement>(`[data-testid="${id}"]`)!;
const years = () =>
  document.getElementById("personal-years_of_experience") as HTMLInputElement;

async function openForm() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CandidateDetailPage />
      </NextIntlClientProvider>,
    );
  });
  await act(async () => q("candidate-card-edit-personal-btn").click());
}
async function setYears(value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!
      .set!.call(years(), value);
    years().dispatchEvent(new Event("input", { bubbles: true }));
  });
}
const save = () =>
  act(async () => q("candidate-card-save-personal-btn").click());

/** Whether the field refuses the key. */
function refuses(el: HTMLElement, key: string, init: KeyboardEventInit = {}) {
  const event = new KeyboardEvent("keydown", {
    key,
    bubbles: true,
    cancelable: true,
    ...init,
  });
  act(() => void el.dispatchEvent(event));
  return event.defaultPrevented;
}

beforeEach(() => {
  card.years_of_experience = 0;
  toastError.mockReset();
  send.mockReset();
  send.mockImplementation((_url: string, _method: string, body: object) =>
    Promise.resolve({ data: { ...card, ...body }, headers: new Headers() }),
  );
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("Years of experience in the personal data form (HRP-1381)", () => {
  it("does not step below 0 or above 80", async () => {
    await openForm();
    years().stepDown();
    expect(years().value).toBe("0");
    await setYears("80");
    years().stepUp();
    expect(years().value).toBe("80");
  });

  it("refuses a sign, an exponent and a separator from the keyboard", async () => {
    await openForm();
    for (const key of ["-", "+", "e", "E", ".", ","])
      expect(refuses(years(), key), key).toBe(true);
    for (const key of ["5", "Backspace", "ArrowDown", "Tab"])
      expect(refuses(years(), key), key).toBe(false);
    // Zooming the page out is not typing.
    expect(refuses(years(), "-", { ctrlKey: true })).toBe(false);
  });

  it("leaves the text fields alone", async () => {
    await openForm();
    const position = document.getElementById("personal-current_position")!;
    expect(refuses(position, "-")).toBe(false);
    expect(refuses(position, "e")).toBe(false);
    expect(position.hasAttribute("min")).toBe(false);
  });

  it.each([
    ["-5", -5],
    ["1.5", 1.5],
  ])("sends a pasted %s as it is and shows the API's refusal", async (pasted, sent) => {
    send.mockRejectedValue(new Error("out of range"));
    await openForm();
    await setYears(pasted);
    await save();
    expect(send.mock.calls[0][2]).toMatchObject({ years_of_experience: sent });
    expect(toastError).toHaveBeenCalledWith("out of range");
  });

  it("saves a pasted 1e1 as 10, not as 1", async () => {
    await openForm();
    await setYears("1e1");
    await save();
    expect(send.mock.calls[0][2]).toMatchObject({ years_of_experience: 10 });
  });

  it("saves an empty field as null", async () => {
    await openForm();
    await setYears("");
    await save();
    expect(send.mock.calls[0][2]).toMatchObject({ years_of_experience: null });
  });

  it("saves 0 and shows it on the card", async () => {
    card.years_of_experience = 7;
    await openForm();
    await setYears("0");
    await save();
    expect(send.mock.calls[0][2]).toMatchObject({ years_of_experience: 0 });
    const label = enMessages.recruitment.candidateFieldYearsExperience;
    expect(q("candidate-card-section-personal").textContent).toContain(`${label}0`);
  });
});
