// @vitest-environment jsdom
// HRP-1249: the AI content-language options (Settings -> AI and onboarding)
// offer an enterprise-only language only where the installation lists it in
// AVAILABLE_LOCALES - HRPulsar ("de,en") has no Russian, a Russian
// white-label installation ("ru,en") does. In the public repo
// EE_CONTENT_LANGUAGES is empty, so the "ru,en" case reads as the core set
// there.
import { afterEach, describe, expect, it } from "vitest";

import { getContentLanguages } from "@/lib/api/ai-settings";
import { EE_CONTENT_LANGUAGES } from "@/lib/locale-ee";

afterEach(() => {
  delete window.__ENV__;
});

describe("getContentLanguages", () => {
  it("offers only the core languages without ru in AVAILABLE_LOCALES", () => {
    window.__ENV__ = { NEXT_PUBLIC_AVAILABLE_LOCALES: "de,en" };
    expect(getContentLanguages()).toEqual(["en", "de"]);
  });

  it("keeps German on an English-only interface", () => {
    window.__ENV__ = { NEXT_PUBLIC_AVAILABLE_LOCALES: "en" };
    expect(getContentLanguages()).toEqual(["en", "de"]);
  });

  it("adds the enterprise languages the installation lists", () => {
    window.__ENV__ = { NEXT_PUBLIC_AVAILABLE_LOCALES: "ru,en" };
    expect(getContentLanguages()).toEqual(["en", "de", ...EE_CONTENT_LANGUAGES]);
  });
});
