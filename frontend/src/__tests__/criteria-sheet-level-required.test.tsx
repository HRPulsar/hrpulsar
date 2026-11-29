// @vitest-environment jsdom
//
// HRP-1171: with "individual competences" the questionnaire is cut at each
// competence's level, so Save stays off — and says why — until every
// selected competence has its minimum level.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import type { AssessmentCompetence } from "@/lib/types";

vi.mock("@/lib/api", () => ({ api: { get: vi.fn(() => Promise.resolve([])) } }));
vi.mock("@/hooks/use-competence-tree", () => ({
  useCompetenceTree: () => ({ tree: [] }),
}));
vi.mock("@/components/assessment/competence-tree-sheet", () => ({
  CompetenceTreeSheet: () => null,
}));

const { CriteriaSheet } = await import("@/components/assessment/criteria-sheet");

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

const byId = (id: string) =>
  document.querySelector<HTMLElement>(`[data-testid="${id}"]`);

function competence(id: string, level: string | null): AssessmentCompetence {
  return {
    competence_id: id,
    competence_title: `Competence ${id}`,
    skill_level_id: level,
    skill_level_title: level ? "Advanced" : null,
  } as AssessmentCompetence;
}

async function mount(competences: AssessmentCompetence[]) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CriteriaSheet
          open
          onOpenChange={() => {}}
          onSave={async () => {}}
          initial={{
            criteria_type: "competences",
            specialization_id: null,
            grade_id: null,
            competences,
            passing_score: null,
          }}
        />
      </NextIntlClientProvider>,
    );
  });
}

it("keeps Save off with the reason while a competence has no level", async () => {
  await mount([competence("a", "sl-3"), competence("b", null)]);
  expect((byId("criteria-save") as HTMLButtonElement).disabled).toBe(true);
  expect(byId("criteria-save-hint")?.getAttribute("aria-label")).toBe(
    enMessages.assessments.criteriaLevelRequired,
  );
});

it("lets Save through once every competence has a level", async () => {
  await mount([competence("a", "sl-3"), competence("b", "sl-3")]);
  expect((byId("criteria-save") as HTMLButtonElement).disabled).toBe(false);
  expect(byId("criteria-save-hint")).toBeNull();
});
