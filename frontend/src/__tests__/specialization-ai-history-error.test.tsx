// @vitest-environment jsdom
//
// HRP-1424 — the AI history of a specialization names what stopped a run with
// the title of the generation's error screen; it used to print the code.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
const { list } = vi.hoisted(() => ({ list: vi.fn() }));
vi.mock("@/lib/api/competence-generation", () => ({ competenceGenerationApi: { list } }));

const { AiHistoryTab } = await import("@/components/specialization/ai-history-tab");

const gen = enMessages.competences;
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

it.each([
  ["ai_no_allowed_processor", gen.genErrorNoProviderTitle],
  ["ai_model_unavailable", gen.genErrorModelUnavailableTitle],
  ["no_allowed_processor", gen.genErrorNoProcessorTitle],
  ["service_error", gen.genErrorServiceTitle],
  ["a_code_from_a_newer_worker", gen.genErrorFallbackTitle],
  [null, null],
])("shows the reason of %s in words", async (error_code, title) => {
  list.mockResolvedValue([
    {
      id: "s-1",
      user_full_name: "Ann",
      scope: "specialization_matrix",
      status: "error",
      error_code,
      summary: { with_indicators: true, file_count: 0 },
      counts: {},
      created_at: "2026-12-29T10:00:00Z",
    },
  ]);
  await act(async () =>
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <AiHistoryTab specializationId="sp-1" />
      </NextIntlClientProvider>,
    ),
  );
  const row = container.querySelector("tbody tr")!;
  const titles = Object.entries(gen).filter(([key]) => /^genError.*Title$/.test(key));
  expect(titles.filter(([, text]) => row.textContent!.includes(text)).map(([, text]) => text)).toEqual(
    title ? [title] : [],
  );
  if (error_code) expect(row.textContent).not.toContain(error_code);
});
