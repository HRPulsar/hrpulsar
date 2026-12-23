// @vitest-environment jsdom
//
// HRP-1322 — an interview analysis writes the candidacy's AI score, so the
// candidate page re-reads its decision when one ends. The Interviews block
// says so once, when nothing is transcribing or analysing any more - not on
// every poll, and not when nothing was running.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { Interview, InterviewProcessingStatus } from "@/lib/types";

const interview = (analysis: InterviewProcessingStatus): Interview => ({
  id: "iv-1",
  candidate_vacancy_id: "cv-1",
  status: "uploaded",
  transcription_status: "completed",
  analysis_status: analysis,
  interviewer_ids: [],
  interviewers: [],
  segments: [],
  ai_assessments: [],
});

// What the list of the candidate's interviews answers, read after read.
let lists: Interview[][] = [];

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: {
    get: vi.fn((url: string) => {
      if (url.includes("/interviews?"))
        return Promise.resolve(lists.length > 1 ? lists.shift() : lists[0]);
      if (url.includes("/consent/latest")) return Promise.resolve(null);
      return Promise.resolve([]);
    }),
    put: vi.fn(),
    post: vi.fn(),
  },
}));

vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({
    user: { roles: ["admin"], sections: { recruitment: "manage" } },
  }),
}));

vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));

vi.mock("next/navigation", () => ({ useParams: () => ({}) }));

vi.mock("@/hooks/use-cost-confirmation", () => ({
  useCreditGate: () => ({
    isSaas: false,
    cost: null,
    insufficient: false,
    refresh: vi.fn(),
  }),
}));

vi.mock("@/components/recruitment", () => ({
  AnalysisProgress: () => null,
  InterviewAnalysisPanel: () => null,
  InterviewPlayer: () => null,
  InterviewTextTranscriptDialog: () => null,
  InterviewUploadZone: () => null,
  RecruitmentBreadcrumbs: () => null,
  TranscriptEditDialog: () => null,
  TranscriptViewer: () => null,
}));

const { CandidateInterviewsSection } = await import(
  "@/components/recruitment/candidate-interviews-section"
);

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers();
  Object.defineProperty(document, "visibilityState", {
    value: "visible",
    configurable: true,
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
});

async function mount(onProcessingDone: () => void) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CandidateInterviewsSection
          candidateId="cand-1"
          vacancyOptions={[
            { id: "vac-1", title: "Engineer", candidate_vacancy_id: "cv-1" },
          ]}
          onProcessingDone={onProcessingDone}
        />
      </NextIntlClientProvider>,
    );
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

const poll = () =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(5000);
  });

describe("The Interviews block tells the page an analysis ended (HRP-1322)", () => {
  it("once, when the poll finds it done", async () => {
    lists = [
      [interview("processing")],
      [interview("processing")],
      [interview("completed")],
    ];
    const done = vi.fn();
    await mount(done);
    expect(done).not.toHaveBeenCalled();
    await poll();
    expect(done).not.toHaveBeenCalled();
    await poll();
    expect(done).toHaveBeenCalledTimes(1);
    // Nothing is running any more: no more polls, no more calls.
    await poll();
    expect(done).toHaveBeenCalledTimes(1);
  });

  it("not at all when nothing was running", async () => {
    lists = [[interview("completed")]];
    const done = vi.fn();
    await mount(done);
    await poll();
    expect(done).not.toHaveBeenCalled();
  });
});
