// HRP-1331: recruitment scores follow the interface language ("2,5 / 4" in
// ru, as the credits next to them already did), and the candidacy status
// labels (the canvas header) never fall back to the raw code. The
// applications card is rendered in vacancy-applications-card.test.tsx.

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { createTranslator } from "next-intl";
import { describe, expect, it } from "vitest";

import { formatOnScale } from "@/components/recruitment/candidacy-actions";
import { formatScore } from "@/lib/recruitment-helpers";
import { candidateVacancyStatusLabel } from "@/lib/types";

describe("formatScore", () => {
  it("keeps one decimal in the reader's locale", () => {
    expect(formatScore(2.5, "en")).toBe("2.5");
    expect(formatScore(2.5, "ru")).toBe("2,5");
    expect(formatScore(4, "en")).toBe("4.0");
    expect(formatScore(4, "ru")).toBe("4,0");
    expect(formatScore(3.25, "de")).toBe("3,3");
  });

  it("takes another precision where the scale needs it", () => {
    expect(formatScore(0.5, "en", 2)).toBe("0.50");
    expect(formatScore(0.5, "ru", 2)).toBe("0,50");
    expect(formatScore(3, "ru", 0)).toBe("3");
  });

  it("shows a dash for no score", () => {
    expect(formatScore(null, "ru")).toBe("—");
    expect(formatScore(undefined, "en")).toBe("—");
  });
});

describe("formatOnScale", () => {
  it("puts the score next to the top of the scale, on one line", () => {
    expect(formatOnScale(2.5, 4, "ru")).toBe("2,5\u00a0/\u00a04");
    expect(formatOnScale(4, 4, "en")).toBe("4.0\u00a0/\u00a04");
    expect(formatOnScale(3.5, null, "ru")).toBe("3,5");
    expect(formatOnScale(null, 4, "en")).toBe("—");
  });
});

describe("candidacy status label (HRP-1331)", () => {
  const MESSAGES = resolve(__dirname, "../../messages");
  // Escaped: the public tree carries no Cyrillic (sync guard).
  const NEW: Record<string, string> = { en: "New", de: "Neu", ru: "\u041d\u043e\u0432\u044b\u0439" };

  for (const file of readdirSync(MESSAGES).filter((f) => f.endsWith(".json"))) {
    const locale = basename(file, ".json");
    it(`names the status in ${locale}`, () => {
      const messages = JSON.parse(readFileSync(resolve(MESSAGES, file), "utf8"));
      const t = createTranslator({ locale, messages, namespace: "recruitment" }) as unknown as (
        key: string,
        values?: Record<string, string>,
      ) => string;
      const status = candidateVacancyStatusLabel(t, "new");
      if (NEW[locale]) expect(status).toBe(NEW[locale]);
      expect(status).not.toBe("new");
    });
  }
});
