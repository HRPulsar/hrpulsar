// @vitest-environment jsdom
//
// HRP-1322 — Back from the canvas returns where the canvas was opened: the
// candidate page when the candidate page's rail opened it, the vacancy's
// people from a chip there, the Assessments tab otherwise. The candidate
// page is built from the matrix's own candidate, never from the query.

import { NextIntlClientProvider } from "next-intl";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

let query = "";

vi.mock("next/navigation", () => ({
  useParams: () => ({ id: "vac-1" }),
  useSearchParams: () => new URLSearchParams(query),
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

const MATRIX = {
  vacancy_id: "vac-1",
  divergence_threshold: 1,
  min_score: 1,
  max_score: 4,
  scale_name: null,
  total_competences: 0,
  round_slots: [],
  round: "latest",
  competences: [],
  candidates: [
    {
      candidate_vacancy_id: "cv-a",
      candidate_id: "cand-a",
      name: "Person A",
      status: "new",
      stage_id: null,
      manager_percent: null,
      ai_percent: null,
      divergence_count: 0,
      manager_scored_competences: 0,
      ai_scored_competences: 0,
      ai_not_covered_competences: 0,
      cells: [],
    },
  ],
};

vi.mock("@/lib/api", () => ({
  ApiError: Error,
  api: {
    get: vi.fn((url: string) =>
      Promise.resolve(
        url.includes("/assessment-matrix")
          ? MATRIX
          : { id: "vac-1", title: "Engineer" },
      ),
    ),
  },
}));

const { default: CanvasPage } = await import(
  "@/app/(fullscreen)/recruitment/requisitions/[id]/assessments/canvas/page"
);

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

async function backFrom(search: string) {
  query = search;
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <CanvasPage />
      </NextIntlClientProvider>,
    );
  });
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      await Promise.resolve();
    });
  }
  return container
    .querySelector('[data-testid="canvas-back-link"]')!
    .getAttribute("href");
}

describe("Back from the canvas (HRP-1322)", () => {
  it("goes to the candidate page when the candidate page opened it", async () => {
    expect(
      await backFrom("filter=divergences&candidates=cv-a&back=candidate"),
    ).toBe("/recruitment/candidates/cand-a?vacancyId=vac-1");
  });

  it("goes to the vacancy's people from a chip there", async () => {
    expect(await backFrom("filter=divergences&candidates=cv-a")).toBe(
      "/recruitment/requisitions/vac-1",
    );
  });

  it("goes to the Assessments tab otherwise", async () => {
    expect(await backFrom("")).toBe(
      "/recruitment/requisitions/vac-1?tab=assessments",
    );
  });

  it("takes no page from the query", async () => {
    // A candidacy the matrix does not hold names no candidate page.
    expect(await backFrom("candidates=cv-x&back=candidate")).toBe(
      "/recruitment/requisitions/vac-1",
    );
    // A back target is a word, not an address.
    expect(await backFrom("candidates=cv-a&back=https://example.com")).toBe(
      "/recruitment/requisitions/vac-1",
    );
  });
});
