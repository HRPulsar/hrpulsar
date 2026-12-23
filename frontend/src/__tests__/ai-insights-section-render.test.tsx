// @vitest-environment jsdom
//
// HRP-488 / HRP-489 / HRP-492 — what the AI Insights block actually
// renders. The sibling suites pin the pure decision functions; this one
// mounts the real component so a refactor of the visual shell cannot
// quietly reintroduce the controls the tickets removed (the refresh
// icon, the `data:` chip, the footer that repeated Analyze) or drop the
// ones they added.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type {
  AiAnalysisRun,
  ResumeExcerpt,
  TopupEligibility,
} from "@/lib/recruitment-types";

const runs: AiAnalysisRun[] = [];
let eligibility: TopupEligibility | null = null;
// HRP-979: the candidate's consent, as `consent/latest` reports it.
const SIGNED = { status: "signed", active: true };
let consent: { status: string; active: boolean } | null = SIGNED;

vi.mock("@/lib/api", () => ({
  ApiError: class ApiError extends Error {},
  api: {
    get: vi.fn((url: string) =>
      Promise.resolve(
        url.includes("consent/latest")
          ? consent
          : url.includes("topup-eligibility")
            ? eligibility
            : // Fresh objects on every read, as a real response has.
              runs.map((run) => ({ ...run })),
      ),
    ),
    post: vi.fn(() => Promise.resolve({ status: "queued" })),
  },
}));

vi.mock("@/context/auth-context", () => ({
  useAuth: () => ({ user: { deployment_mode: "saas" } }),
}));

vi.mock("sonner", () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}));

const { AiInsightsSection } = await import(
  "@/components/recruitment/ai-insights-section"
);

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  runs.length = 0;
  eligibility = null;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const APPLICATION = {
  cv_id: "cv-1",
  vacancy_id: "vac-1",
  vacancy_title: "QA Engineer",
  stage_id: null,
  stage_name: null,
  stage_type: null,
  status: "active",
  manager_score: null,
  ai_score: null,
  ai_verdict: "pending" as const,
  ai_verdict_summary: null,
  added_at: "2026-08-01T10:00:00Z",
};

function mkRun(overrides: Partial<AiAnalysisRun> = {}): AiAnalysisRun {
  return {
    id: "run-1",
    candidate_vacancy_id: "cv-1",
    mode: "resume_only",
    status: "completed",
    data_completeness: "partial",
    interview_id: null,
    verdict: "needs_check",
    verdict_summary: "Solid on paper.",
    key_strength: null,
    key_risk: null,
    risk_mitigation: null,
    recommendation_for_next_step: null,
    ai_score: 0.42,
    vacancy_profile_version: 1,
    archived_at: null,
    replaced_by_id: null,
    supersedes_id: null,
    created_by_id: null,
    created_at: "2026-08-01T10:00:00Z",
    updated_at: "2026-08-01T10:00:00Z",
    current_stage: null,
    cancelled_at: null,
    cancelled_by_id: null,
    resume_excerpts: null,
    resume_outdated: false,
    ...overrides,
  };
}

function mkEligibility(
  overrides: Partial<TopupEligibility> = {},
): TopupEligibility {
  return {
    eligible: false,
    reason: null,
    active_run_id: null,
    interview_id: null,
    transcribed_interview_id: null,
    age_days: null,
    window_days: null,
    stored_version: null,
    current_version: null,
    active_run_mode: "resume_only",
    resume_outdated: false,
    profile_outdated: false,
    analysis_expired: false,
    transcript_outdated: false,
    newer_transcribed_interview_id: null,
    ...overrides,
  };
}

async function render(
  hasParsedResume: boolean,
  onExcerptsChange?: (excerpts: ResumeExcerpt[]) => void,
) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <AiInsightsSection
          candidateId="cand-1"
          vacancyApplications={[APPLICATION]}
          hasParsedResume={hasParsedResume}
          onExcerptsChange={onExcerptsChange}
        />
      </NextIntlClientProvider>,
    );
  });
  // Flush the eligibility + runs fetches kicked off on mount.
  await act(async () => {
    await Promise.resolve();
  });
}

const byTestId = (id: string) =>
  container.querySelector(`[data-testid="${id}"]`);

describe("AI Insights — empty state (HRP-488)", () => {
  it("keeps Analyze disabled and asks for a resume when there is none", async () => {
    eligibility = mkEligibility();
    await render(false);

    const empty = byTestId("candidate-section-ai-insights-empty-state");
    expect(empty).not.toBeNull();
    expect(empty!.textContent).toContain("No analysis yet");
    expect(empty!.textContent).toContain("Upload or parse a resume");

    const trigger = byTestId(
      "candidate-section-ai-insights-analyze-menu-trigger",
    ) as HTMLButtonElement;
    // Visible but dead: the option stays discoverable, pressing it could
    // only 409.
    expect(trigger).not.toBeNull();
    expect(trigger.disabled).toBe(true);
  });

  it("enables Analyze and changes the hint once a resume is parsed", async () => {
    eligibility = mkEligibility();
    await render(true);

    const empty = byTestId("candidate-section-ai-insights-empty-state");
    expect(empty!.textContent).toContain("Click Analyze");
    expect(empty!.textContent).not.toContain("Upload or parse a resume");

    const trigger = byTestId(
      "candidate-section-ai-insights-analyze-menu-trigger",
    ) as HTMLButtonElement;
    expect(trigger.disabled).toBe(false);
  });

  it("keeps Analyze off and says why while the candidate has not consented", async () => {
    eligibility = mkEligibility();
    consent = null;
    try {
      await render(true);
      const trigger = byTestId(
        "candidate-section-ai-insights-analyze-menu-trigger",
      ) as HTMLButtonElement;
      expect(trigger.disabled).toBe(true);
      expect(
        byTestId("candidate-section-ai-insights-consent-hint")!.textContent,
      ).toContain("need the candidate's consent");
    } finally {
      consent = SIGNED;
    }
  });

  it("re-reads consent when the tab is shown again", async () => {
    eligibility = mkEligibility();
    consent = null;
    try {
      await render(true);
      const trigger = () =>
        byTestId(
          "candidate-section-ai-insights-analyze-menu-trigger",
        ) as HTMLButtonElement;
      expect(trigger().disabled).toBe(true);

      // The candidate signs in their mailbox; the recruiter comes back.
      consent = SIGNED;
      await act(async () => {
        document.dispatchEvent(new Event("visibilitychange"));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(trigger().disabled).toBe(false);
      expect(byTestId("candidate-section-ai-insights-consent-hint")).toBeNull();
    } finally {
      consent = SIGNED;
    }
  });

  it("names a withdrawn consent", async () => {
    eligibility = mkEligibility();
    consent = { status: "revoked", active: false };
    try {
      await render(true);
      expect(
        byTestId("candidate-section-ai-insights-consent-hint")!.textContent,
      ).toContain("withdrew consent");
    } finally {
      consent = SIGNED;
    }
  });

  it("puts the action inside the empty state, not in a footer", async () => {
    eligibility = mkEligibility();
    await render(true);

    const empty = byTestId("candidate-section-ai-insights-empty-state")!;
    expect(
      empty.querySelector(
        '[data-testid="candidate-section-ai-insights-analyze-menu-trigger"]',
      ),
    ).not.toBeNull();
    // Exactly one Analyze control on the whole section.
    expect(
      container.querySelectorAll(
        '[data-testid="candidate-section-ai-insights-analyze-menu-trigger"]',
      ),
    ).toHaveLength(1);
  });
});

describe("AI Insights — removed chrome (HRP-489, HRP-492)", () => {
  it("has no refresh control", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility();
    await render(true);

    const refresh = Array.from(container.querySelectorAll("button")).filter(
      (b) => /refresh/i.test(b.getAttribute("aria-label") ?? ""),
    );
    expect(refresh).toHaveLength(0);
  });

  it("has no data-completeness chip next to the mode badge", async () => {
    runs.push(mkRun({ data_completeness: "partial" }));
    eligibility = mkEligibility();
    await render(true);

    expect(byTestId("ai-analysis-mode-badge-resume_only")).not.toBeNull();
    expect(container.textContent).not.toContain("data: partial");
  });

  it("hides the history button until there is history", async () => {
    eligibility = mkEligibility();
    await render(true);
    expect(byTestId("ai-analysis-history-btn")).toBeNull();
  });

  it("shows the history button once a run exists", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility();
    await render(true);
    expect(byTestId("ai-analysis-history-btn")).not.toBeNull();
  });

  it("drops the Analyze control entirely from a settled full run", async () => {
    // HRP-492 case 1: nothing to re-run, so nothing is offered.
    runs.push(mkRun({ mode: "full", verdict: "recommended" }));
    eligibility = mkEligibility({ active_run_mode: "full" });
    await render(true);

    expect(
      byTestId("candidate-section-ai-insights-analyze-menu-trigger"),
    ).toBeNull();
    expect(byTestId("ai-analysis-outdated-banner")).toBeNull();
  });
});

describe("AI Insights — analysis basis chip (HRP-685)", () => {
  // The mode chip's tooltip promises "resume and interview transcript".
  // A full run made without a resume must not make that promise: the
  // backend derives ``readiness`` and the chip follows it.
  it("labels a full run made without a resume as transcript only", async () => {
    runs.push(
      mkRun({
        mode: "full",
        interview_id: "interview-1",
        readiness: "transcript_only",
        verdict: "recommended",
      }),
    );
    eligibility = mkEligibility({ active_run_mode: "full" });
    await render(false);

    const chip = byTestId("ai-analysis-mode-badge-transcript_only");
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toBe("transcript only");
    expect(byTestId("ai-analysis-mode-badge-full")).toBeNull();
  });

  it("keeps the full chip when the run had both inputs", async () => {
    runs.push(
      mkRun({
        mode: "full",
        interview_id: "interview-1",
        readiness: "resume_and_transcript",
      }),
    );
    eligibility = mkEligibility({ active_run_mode: "full" });
    await render(true);

    expect(byTestId("ai-analysis-mode-badge-full")).not.toBeNull();
    expect(byTestId("ai-analysis-mode-badge-transcript_only")).toBeNull();
  });

  it("names the basis in the history too", async () => {
    runs.push(
      mkRun({ mode: "full", interview_id: "interview-1", readiness: "transcript_only" }),
      mkRun({
        id: "run-0",
        mode: "resume_only",
        readiness: "resume_only",
        archived_at: "2026-08-02T10:00:00Z",
      }),
    );
    eligibility = mkEligibility({ active_run_mode: "full" });
    await render(false);
    await act(async () => {
      (byTestId("ai-analysis-history-btn") as HTMLButtonElement).click();
    });

    // The history is a dialog, portalled outside the section's container.
    const entry = (id: string) =>
      document.querySelector(`[data-testid="ai-analysis-history-entry-${id}"]`)!;
    expect(
      entry("run-1").querySelector(
        '[data-testid="ai-analysis-mode-badge-transcript_only"]',
      ),
    ).not.toBeNull();
    expect(
      entry("run-0").querySelector(
        '[data-testid="ai-analysis-mode-badge-resume_only"]',
      ),
    ).not.toBeNull();
  });
});

describe("AI Insights — staleness banners (HRP-489, HRP-492)", () => {
  it("offers the split-button for a re-parsed resume", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({ resume_outdated: true });
    await render(true);

    const banner = byTestId("ai-analysis-outdated-banner")!;
    expect(banner.getAttribute("data-staleness")).toBe("resume");
    expect(banner.textContent).toContain("Resume was updated");
    expect(
      banner.querySelector(
        '[data-testid="candidate-section-ai-insights-analyze-menu-trigger"]',
      ),
    ).not.toBeNull();
  });

  it("names edited vacancy competences", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({ profile_outdated: true });
    await render(true);

    const banner = byTestId("ai-analysis-outdated-banner")!;
    expect(banner.getAttribute("data-staleness")).toBe("profile");
    expect(banner.textContent).toContain("competences");
  });

  it("offers only a full re-run for a transcript the analysis never saw", async () => {
    // HRP-492 case 2 — a resume-only re-run would not consume the new
    // transcript, so the menu would be a trap here.
    runs.push(mkRun({ mode: "full" }));
    eligibility = mkEligibility({
      active_run_mode: "full",
      transcript_outdated: true,
      newer_transcribed_interview_id: "interview-2",
      transcribed_interview_id: "interview-2",
    });
    await render(true);

    const banner = byTestId("ai-analysis-outdated-banner")!;
    expect(banner.getAttribute("data-staleness")).toBe("transcript");
    expect(banner.textContent).toContain("Interview transcript was updated");
    expect(byTestId("ai-analysis-reanalyze-full-btn")).not.toBeNull();
    expect(
      banner.querySelector(
        '[data-testid="candidate-section-ai-insights-analyze-menu-trigger"]',
      ),
    ).toBeNull();
  });

  it("shows no banner while every signal is clear", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility();
    await render(true);
    expect(byTestId("ai-analysis-outdated-banner")).toBeNull();
  });
});

describe("AI Insights — top-up callout (HRP-489)", () => {
  it("disables the upgrade and explains why when no transcript exists", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({ reason: "no_transcribed_interview" });
    await render(true);

    const callout = byTestId("ai-analysis-topup-callout")!;
    expect(callout.getAttribute("data-eligible")).toBe("false");
    expect(callout.textContent).toContain(
      "Upload and transcribe an interview to enable full analysis",
    );

    const upgrade = byTestId(
      "ai-analysis-upgrade-to-full-btn",
    ) as HTMLButtonElement;
    expect(upgrade).not.toBeNull();
    expect(upgrade.disabled).toBe(true);
  });

  // HRP-489 REDO — QA rejected the block for stacking two amber
  // banners that restated each other. These pin the layering itself,
  // not just the predicate behind it.
  it("hides the callout entirely when the resume was re-parsed (case 3.1)", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({
      resume_outdated: true,
      reason: "resume_changed",
      transcribed_interview_id: "interview-1",
    });
    await render(true);

    expect(byTestId("ai-analysis-outdated-banner")).not.toBeNull();
    expect(byTestId("ai-analysis-topup-callout")).toBeNull();
    // The +20-cr scenario is closed, so its button must be gone too.
    expect(byTestId("ai-analysis-upgrade-to-full-btn")).toBeNull();
  });

  it("hides the callout when vacancy competences were edited (case 3.2)", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({
      profile_outdated: true,
      reason: "profile_changed",
      transcribed_interview_id: "interview-1",
    });
    await render(true);

    expect(byTestId("ai-analysis-outdated-banner")).not.toBeNull();
    expect(byTestId("ai-analysis-topup-callout")).toBeNull();
  });

  it("keeps both banners past the 30-day window with no transcript (case 3.3)", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({
      analysis_expired: true,
      reason: "no_transcribed_interview",
    });
    await render(true);

    const banner = byTestId("ai-analysis-outdated-banner")!;
    expect(banner.getAttribute("data-staleness")).toBe("expired");
    expect(banner.textContent).toContain("The current analysis is outdated");

    const callout = byTestId("ai-analysis-topup-callout")!;
    expect(callout.textContent).toContain(
      "Upload and transcribe an interview to enable full analysis",
    );
    const upgrade = byTestId(
      "ai-analysis-upgrade-to-full-btn",
    ) as HTMLButtonElement;
    expect(upgrade.disabled).toBe(true);
  });

  it("shows one banner when competences changed and the run expired (case 3.4)", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({
      profile_outdated: true,
      analysis_expired: true,
      reason: "profile_changed",
      transcribed_interview_id: "interview-1",
    });
    await render(true);

    const banner = byTestId("ai-analysis-outdated-banner")!;
    expect(banner.getAttribute("data-staleness")).toBe("profile");
    expect(byTestId("ai-analysis-topup-callout")).toBeNull();
  });

  it("enables the upgrade once a transcript makes it available", async () => {
    runs.push(mkRun());
    eligibility = mkEligibility({
      eligible: true,
      transcribed_interview_id: "interview-1",
      interview_id: "interview-1",
    });
    await render(true);

    const callout = byTestId("ai-analysis-topup-callout")!;
    expect(callout.getAttribute("data-eligible")).toBe("true");
    const upgrade = byTestId(
      "ai-analysis-upgrade-to-full-btn",
    ) as HTMLButtonElement;
    expect(upgrade.disabled).toBe(false);
    expect(upgrade.textContent).toContain("20");
  });
});

describe("AI Insights — resume citations (HRP-680)", () => {
  const EXCERPT: ResumeExcerpt = {
    section: "experience",
    excerpt_text: "Led the payments team",
    source_company: "Acme",
    source_period: "2022-2024",
  };

  it("publishes the citations of the run it is showing", async () => {
    runs.push(mkRun({ resume_excerpts: [EXCERPT] }));
    eligibility = mkEligibility();
    const onExcerptsChange = vi.fn();
    await render(true, onExcerptsChange);

    expect(onExcerptsChange).toHaveBeenLastCalledWith([EXCERPT]);
  });

  it("clears them while a new run is in flight", async () => {
    // The in-flight card replaces the one that owns the chips and the
    // citation-focus listener, so marks left on the resume would link
    // back to nothing.
    runs.push(
      mkRun({ resume_excerpts: [EXCERPT] }),
      mkRun({ id: "run-2", status: "processing", verdict: null }),
    );
    eligibility = mkEligibility();
    const onExcerptsChange = vi.fn();
    await render(true, onExcerptsChange);

    expect(byTestId("ai-analysis-inflight-card")).not.toBeNull();
    expect(onExcerptsChange).toHaveBeenLastCalledWith([]);
  });
});

describe("AI Insights — localized verdict and next step (HRP-550)", () => {
  it("renders the verdict wording the AI VERDICT column uses, not the code", async () => {
    runs.push(
      mkRun({
        verdict: "not_recommended",
        recommendation_for_next_step: "schedule_interview",
      }),
    );
    eligibility = mkEligibility();
    await render(true);

    const pill = byTestId("ai-analysis-verdict-pill")!;
    expect(pill.getAttribute("data-verdict")).toBe("not_recommended");
    expect(pill.textContent).toContain("Not recommended");
    // The de-slugged wire code ("not recommended") is exactly what HRP-550
    // replaced — assert the underscore-free raw form is gone too.
    expect(pill.textContent).not.toContain("not_recommended");
  });

  it("translates the next-step recommendation", async () => {
    runs.push(
      mkRun({
        verdict: "needs_check",
        recommendation_for_next_step: "second_interview",
      }),
    );
    eligibility = mkEligibility();
    await render(true);

    const nextStep = byTestId("ai-analysis-next-step")!;
    expect(nextStep.getAttribute("data-next-step")).toBe("second_interview");
    expect(nextStep.textContent).toBe("Second interview");
  });
});

describe("AI Insights — pre-check rejection (HRP-992)", () => {
  const CODE = "analysis_precheck_not_resume";
  const REASON =
    "The document does not look like a résumé, so the analysis was not run.";

  it("says why the newest run stopped, in the reader's language, above the analysis still on screen", async () => {
    runs.push(
      mkRun({
        id: "run-2",
        status: "failed",
        verdict: null,
        current_stage: "pre_check",
        rejection_code: CODE,
      }),
      mkRun(),
    );
    eligibility = mkEligibility();
    await render(true);

    expect(byTestId("ai-analysis-precheck-rejected")?.textContent).toBe(REASON);
    expect(container.textContent).toContain("Solid on paper.");
  });

  it("shows nothing for a failure of another kind or an older rejection", async () => {
    runs.push(
      mkRun({ id: "run-3", status: "failed", rejection_code: null }),
      mkRun({ id: "run-2", status: "failed", rejection_code: CODE }),
    );
    eligibility = mkEligibility();
    await render(true);

    expect(byTestId("ai-analysis-precheck-rejected")).toBeNull();
  });

  it("warns that a full run went on without the resume the gate rejected", async () => {
    runs.push(mkRun({ mode: "full", resume_skipped: true }));
    eligibility = mkEligibility();
    await render(true);

    expect(
      byTestId("ai-analysis-precheck-resume-skipped")?.textContent,
    ).toBe(
      "The résumé was not used in this analysis: the document does not look like a résumé.",
    );
    expect(byTestId("ai-analysis-precheck-rejected")).toBeNull();
    expect(container.textContent).toContain("Solid on paper.");
  });
});

describe("AI Insights — telling the page a run ended (HRP-1322)", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("says so once when the run in flight ends, never on a poll that changed nothing", async () => {
    vi.useFakeTimers();
    eligibility = mkEligibility();
    runs.push(mkRun({ id: "run-2", status: "processing", ai_score: null }));
    const settled = vi.fn();
    const excerpts = vi.fn();
    await act(async () => {
      root.render(
        <NextIntlClientProvider locale="en" messages={enMessages}>
          <AiInsightsSection
            candidateId="cand-1"
            vacancyApplications={[APPLICATION]}
            hasParsedResume
            onExcerptsChange={excerpts}
            onAnalysisSettled={settled}
          />
        </NextIntlClientProvider>,
      );
    });
    // Three polls of the run in flight, each with new run objects.
    for (let i = 0; i < 3; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3000);
      });
    }
    expect(settled).not.toHaveBeenCalled();

    runs[0] = mkRun({ id: "run-2", status: "completed", ai_score: 0.7 });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(settled).toHaveBeenCalledTimes(1);
    // Nothing is in flight any more: no further polls, no further calls.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(settled).toHaveBeenCalledTimes(1);
  });
});
