// @vitest-environment jsdom
// HRP-1331 (item 13): why a draft is not in live hiring yet is a hint on its
// status chip - opened by hover, keyboard focus and a tap - not a line in the
// cell with an "Add competences" link that the narrow column cut off.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/recruitment/requisitions",
}));
vi.mock("@/hooks/use-permissions", () => ({
  usePermissions: () => ({ canManageSection: () => true }),
}));
vi.mock("@/components/recruitment", () => ({
  RecruitmentBreadcrumbs: () => null,
  RecruitmentTabs: () => null,
}));
vi.mock("@/components/recruitment/recruitment-search", () => ({ RecruitmentSearch: () => null }));
vi.mock("@/app/(dashboard)/recruitment/requisitions/_components/VacancyActionsMenu", () => ({
  VacancyActionsMenu: () => null,
}));
const get = vi.fn();
vi.mock("@/lib/api", () => ({ api: { get: (...args: unknown[]) => get(...args) } }));

const { default: VacancyListPage } = await import("@/app/(dashboard)/recruitment/requisitions/page");

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const en = JSON.parse(readFileSync(resolve(__dirname, "../../messages/en.json"), "utf8"));

const vacancy = (id: string, status: string, publish_blocker: string | null) => ({
  id,
  title: `Vacancy ${id}`,
  status,
  publish_blocker,
  position_title: null,
  division_name: null,
  owner_name: null,
  candidates_count: 0,
  created_at: "2026-12-01T09:00:00Z",
  archived_at: null,
});

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  get.mockResolvedValue({
    items: [vacancy("open", "open", null), vacancy("d1", "draft", "no_competences"), vacancy("d2", "draft", null)],
    total: 3,
    page: 1,
    page_size: 25,
    archived_count: 0,
  });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function mount() {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={en}>
        <VacancyListPage />
      </NextIntlClientProvider>,
    );
  });
  for (let i = 0; i < 4; i++) await act(async () => Promise.resolve());
}
const q = (id: string) => container.querySelector<HTMLElement>(`[data-testid="${id}"]`);

describe("a draft's publish hint (HRP-1331)", () => {
  it("sits on the status chip as a hint, and the list links to no competences", async () => {
    await mount();
    for (const [id, text, blocker] of [
      ["d1", en.recruitment.vacancyBlockerNoCompetences, "no_competences"],
      ["d2", en.recruitment.vacancyReadyToPublish, "none"],
    ]) {
      const hint = q(`vacancy-list-row-${id}-blocker`)!;
      expect(hint.dataset.blocker).toBe(blocker);
      // A button next to the chip, in one inline group with it; the reason
      // is its accessible name, not text in the cell.
      const button = hint.querySelector("button")!;
      expect(button.getAttribute("aria-label")).toBe(text);
      expect(hint.parentElement!.querySelector('[data-slot="badge"]')!.textContent).toBe("draft");
      const cell = hint.closest("td")!;
      expect(cell.textContent).toBe("draft");
      expect(cell.querySelector("a")).toBeNull();
    }
    // No link to the competences anywhere in the list.
    expect(container.querySelector('a[href*="competences"]')).toBeNull();
    // An open vacancy has no hint.
    expect(q("vacancy-list-row-open-blocker")).toBeNull();
  });
});
