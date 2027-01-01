// @vitest-environment jsdom
//
// HRP-1415 — the audit log's type filter offers evaluator invitations: a
// refused link or saved notes are found without knowing the action's code.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

const get = vi.fn();

vi.mock("@/lib/api", () => ({ api: { get } }));
vi.mock("@/components/recruitment", () => ({
  RecruitmentBreadcrumbs: () => null,
  RecruitmentTabs: () => null,
}));

const { default: AuditLogPage } = await import(
  "@/app/(dashboard)/recruitment/audit-log/page"
);

let root: Root;
let container: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  get.mockReset().mockResolvedValue({ items: [], total: 0 });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

it("filters by evaluator invitations, named in words, sent as the wire code", async () => {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <AuditLogPage />
      </NextIntlClientProvider>,
    );
  });
  const select = container.querySelector<HTMLSelectElement>(
    '[data-testid="audit-filter-entity-type"]',
  )!;
  const option = [...select.options].find((o) => o.value === "assessment_invite");
  expect(option?.textContent).toBe("Evaluator invitation");

  await act(async () => {
    select.value = "assessment_invite";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(get).toHaveBeenLastCalledWith(
    expect.stringMatching(/^\/recruitment\/audit-log\?.*entity_type=assessment_invite/),
  );
});
