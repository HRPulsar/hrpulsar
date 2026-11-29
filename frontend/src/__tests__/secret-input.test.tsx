// @vitest-environment jsdom
//
/*
 * HRP-1135: an API key field must not look like a login to the browser.
 * A `type="password"` input made Chromium fill the saved password into the
 * key field and the saved login into the header search (checked in a real
 * Chromium profile with a saved login; see the ticket).
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { NextIntlClientProvider } from "next-intl";
import { afterEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";

import { SecretInput } from "@/components/ui/secret-input";

function mount(supportsMask: boolean): HTMLInputElement {
  vi.stubGlobal("CSS", { supports: () => supportsMask });
  const container = document.createElement("div");
  const root = createRoot(container);
  act(() =>
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <SecretInput defaultValue="sk-123" data-testid="key" />
      </NextIntlClientProvider>,
    ),
  );
  return container.querySelector("input")!;
}

describe("SecretInput (HRP-1135)", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is a masked text field that password managers leave alone", () => {
    const input = mount(true);

    expect(input.type).toBe("text");
    expect(input.getAttribute("autocomplete")).toBe("off");
    expect(input.hasAttribute("data-1p-ignore")).toBe(true);
    expect(input.getAttribute("data-lpignore")).toBe("true");
    expect(input.className).toContain("[-webkit-text-security:disc]");
    expect(input.getAttribute("aria-description")).toBe("Hidden value");
    expect(input.value).toBe("sk-123");
  });

  it("falls back to a new-password field where the mask is not supported", () => {
    // A visible key is worse than a login the browser offers.
    const input = mount(false);

    expect(input.type).toBe("password");
    expect(input.getAttribute("autocomplete")).toBe("new-password");
    expect(input.hasAttribute("data-1p-ignore")).toBe(true);
    expect(input.value).toBe("sk-123");
  });

  it.each([
    "src/app/(dashboard)/recruitment/settings/llm-providers/page.tsx",
    "src/app/(dashboard)/recruitment/settings/transcription-providers/page.tsx",
  ])("%s takes the key in a SecretInput, with no password field", (path) => {
    const source = readFileSync(join(process.cwd(), path), "utf8");
    expect(source).toContain("<SecretInput");
    expect(source).not.toContain('type="password"');
  });
});
