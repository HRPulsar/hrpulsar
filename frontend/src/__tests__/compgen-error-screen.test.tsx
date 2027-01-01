// @vitest-environment jsdom
//
// HRP-1424 — a competence generation the AI settings refused says which of the
// two it was, and offers no retry: nothing changes until the settings do. The
// old shared code stays readable on sessions from before.

import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import { ErrorScreen } from "@/components/competence-generation/ErrorScreen";

const t = enMessages.competences as Record<string, string>;

let container: HTMLDivElement;
let root: Root;

async function render(errorCode: string | null) {
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ErrorScreen errorCode={errorCode} errorMessage="stored text" onRetry={vi.fn()} />
      </NextIntlClientProvider>,
    );
  });
  return {
    text: container.textContent,
    retry: container.querySelector('[data-testid="compgen-error-btn-retry"]') !== null,
  };
}

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("ErrorScreen of a competence generation", () => {
  it.each([
    ["ai_no_allowed_processor", "genErrorNoProvider"],
    ["ai_model_unavailable", "genErrorModelUnavailable"],
    ["no_allowed_processor", "genErrorNoProcessor"],
    ["output_truncated", "genErrorTruncated"],
  ])("says why and hides the retry: %s", async (code, key) => {
    expect(await render(code)).toEqual({ text: t[`${key}Title`] + t[`${key}Body`], retry: false });
  });

  it.each([
    ["service_error", "genErrorService"],
    ["overload", "genErrorOverload"],
    ["parse_error", "genErrorParse"],
  ])("keeps the retry of an ordinary failure: %s", async (code, key) => {
    const shown = await render(code);
    expect(shown.text).toContain(t[`${key}Body`]);
    expect(shown.retry).toBe(true);
  });

  it("falls back to the stored text of a session without a code", async () => {
    const shown = await render(null);
    expect(shown.text).toContain("stored text");
    expect(shown.retry).toBe(true);
  });
});
