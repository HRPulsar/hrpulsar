// @vitest-environment jsdom
//
// HRP-1133 (review 26.11): a consent link replaced by a newer one - a
// corrected address or a new consent text - must not offer "Sign" on the
// old page only to answer "the link has expired" on the click. It says the
// link was replaced and points to the newest email.
import { NextIntlClientProvider } from "next-intl";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import enMessages from "../../messages/en.json";
import ConsentSignPage from "@/app/(invite)/recruitment/consent/[token]/page";

vi.mock("next/navigation", () => ({ useParams: () => ({ token: "tok" }) }));

let container: HTMLDivElement;
let root: Root;

function view(status: string) {
  return {
    candidate_id: "cand-1",
    candidate_name: "Ada Lovelace",
    template_name: "Recording consent",
    template_body: "First consent text.",
    template_language: "en",
    status,
    expires_at: new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString(),
    signed_at: null,
  };
}

async function render(status: string) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(view(status)), { status: 200 })),
  );
  await act(async () => {
    root.render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <ConsentSignPage />
      </NextIntlClientProvider>,
    );
  });
  await act(async () => {
    await Promise.resolve();
  });
}

const byTestId = (id: string) => container.querySelector(`[data-testid="${id}"]`);

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

describe("Consent page — a replaced link (HRP-1133)", () => {
  it("offers no signature and points to the newest email", async () => {
    await render("superseded");

    expect(byTestId("consent-page-btn-sign")).toBeNull();
    expect(byTestId("consent-page-link-closed")?.textContent).toBe(
      enMessages.auth.consentLinkSuperseded,
    );
  });

  it("still offers the signature on a live link", async () => {
    await render("pending");

    expect(byTestId("consent-page-btn-sign")).not.toBeNull();
    expect(byTestId("consent-page-link-closed")).toBeNull();
  });
});
