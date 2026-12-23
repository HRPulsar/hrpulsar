// @vitest-environment jsdom
// HRP-1331 (item 6): the candidate's applications card writes the stage and
// the date for every stage - a terminal stage's name is the tenant's own
// word for the outcome, a status next to it only repeated it ("Rejected ·
// Rejected") - and the manager's score in the interface language's numbers.
// The date stays ISO (HRP-152).

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import type { ReactNode } from "react";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

const { VacancyApplicationsCard } = await import("@/components/recruitment/vacancy-applications-card");
import type { CandidateCanonicalCard, CandidateVacancyApplication } from "@/lib/recruitment-types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const MESSAGES = resolve(__dirname, "../../messages");
const catalogs = Object.fromEntries(
  readdirSync(MESSAGES)
    .filter((f) => f.endsWith(".json"))
    .map((f) => [basename(f, ".json"), JSON.parse(readFileSync(resolve(MESSAGES, f), "utf8"))]),
);

function app(id: string, over: Partial<CandidateVacancyApplication>): CandidateVacancyApplication {
  return {
    cv_id: id,
    vacancy_id: `vac-${id}`,
    vacancy_title: `Vacancy ${id}`,
    stage_id: "s",
    stage_name: "Screening",
    stage_type: "active",
    status: "new",
    manager_score: null,
    ai_score: null,
    ai_verdict: "pending",
    ai_verdict_summary: null,
    added_at: "2026-12-01T09:00:00Z",
    ...over,
  } as CandidateVacancyApplication;
}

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

function render(locale: string, apps: CandidateVacancyApplication[]) {
  act(() => {
    root.render(
      <NextIntlClientProvider locale={locale} messages={catalogs[locale]}>
        <VacancyApplicationsCard card={{ vacancy_applications: apps } as unknown as CandidateCanonicalCard} />
      </NextIntlClientProvider>,
    );
  });
}
const meta = (id: string) =>
  container.querySelector(`[data-testid="candidate-card-application-${id}"] p`)!.textContent;
const score = (id: string) =>
  container.querySelector(`[data-testid="candidate-card-application-${id}-manager-score"]`)!.textContent;

describe("the applications card (HRP-1331)", () => {
  it("writes an open stage and the date, with the manager's score", () => {
    render("en", [app("a", { stage_name: "New", manager_score: 4 })]);
    expect(meta("a")).toBe("New · added 2026-12-01");
    expect(score("a")).toBe("Mgr 4.0");
  });

  it("writes a terminal stage by its own name, with no outcome next to it", () => {
    render("en", [
      // A default terminal stage, and a renamed one: the name is the outcome.
      app("w", { stage_name: "Withdrew", stage_type: "terminal_neutral" }),
      app("r", { stage_name: "Not a fit", stage_type: "terminal_negative" }),
      app("h", { stage_name: "Probation completed", stage_type: "terminal_positive" }),
    ]);
    expect(meta("w")).toBe("Withdrew · added 2026-12-01");
    expect(meta("r")).toBe("Not a fit · added 2026-12-01");
    expect(meta("h")).toBe("Probation completed · added 2026-12-01");
  });

  it("adds nothing for the legacy status, not even a final one", () => {
    render("en", [app("a", { stage_name: "Offer", status: "hired" })]);
    expect(meta("a")).toBe("Offer · added 2026-12-01");
  });

  it("writes two parts in every language, with the score in its numbers", () => {
    for (const locale of Object.keys(catalogs)) {
      render(locale, [
        app("a", { manager_score: 2.5 }),
        app("r", { stage_name: "Not a fit", stage_type: "terminal_negative" }),
      ]);
      expect(meta("a")).toMatch(/^Screening · \D+ 2026-12-01$/);
      expect(meta("r")).toMatch(/^Not a fit · \D+ 2026-12-01$/);
      expect(meta("r").split(" · ")).toHaveLength(2);
      expect(score("a")).toContain(locale === "en" ? "2.5" : "2,5");
    }
  });
});
