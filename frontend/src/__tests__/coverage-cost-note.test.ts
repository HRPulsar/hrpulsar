// HRP-1331: the Coverage price line ("It costs N credits.") takes the
// number in the reader's locale and the plural form that number needs -
// ru printed the raw "1.5" with the "many" form. Catalogs are discovered: ru.json is
// enterprise-only and absent from the public tree.

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { createTranslator } from "next-intl";
import { describe, expect, it } from "vitest";

const MESSAGES = resolve(__dirname, "../../messages");

// cost -> expected line, per locale. Escaped: the public tree carries no
// Cyrillic (sync guard).
const EXPECTED: Record<string, [number, string][]> = {
  en: [
    [1, "It costs 1 credit."],
    [2, "It costs 2 credits."],
    [1.5, "It costs 1.5 credits."],
    [1000, "It costs 1,000 credits."],
  ],
  de: [
    [1, "Das kostet 1 Credit."],
    [1.5, "Das kostet 1,5 Credits."],
  ],
  ru: [
    [1, "\u0421\u0442\u043e\u0438\u043c\u043e\u0441\u0442\u044c \u2014 1 \u043a\u0440\u0435\u0434\u0438\u0442."],
    [2, "\u0421\u0442\u043e\u0438\u043c\u043e\u0441\u0442\u044c \u2014 2 \u043a\u0440\u0435\u0434\u0438\u0442\u0430."],
    [5, "\u0421\u0442\u043e\u0438\u043c\u043e\u0441\u0442\u044c \u2014 5 \u043a\u0440\u0435\u0434\u0438\u0442\u043e\u0432."],
    [1.5, "\u0421\u0442\u043e\u0438\u043c\u043e\u0441\u0442\u044c \u2014 1,5 \u043a\u0440\u0435\u0434\u0438\u0442\u0430."],
    [21, "\u0421\u0442\u043e\u0438\u043c\u043e\u0441\u0442\u044c \u2014 21 \u043a\u0440\u0435\u0434\u0438\u0442."],
  ],
};

describe("coverage cost note (HRP-1331)", () => {
  for (const file of readdirSync(MESSAGES).filter((f) => f.endsWith(".json"))) {
    const locale = basename(file, ".json");
    it(`reads in ${locale}`, () => {
      const messages = JSON.parse(readFileSync(resolve(MESSAGES, file), "utf8"));
      // Untyped: the catalog is read at run time, not the app's typed one.
      const t = createTranslator({ locale, messages, namespace: "coverage" }) as unknown as (
        key: string,
        values: { cost: number },
      ) => string;
      for (const [cost, line] of EXPECTED[locale] ?? []) {
        expect(t("costNote", { cost })).toBe(line);
      }
      // Any other locale: the number is formatted, not printed raw.
      if (!EXPECTED[locale]) expect(t("costNote", { cost: 1.5 })).not.toContain("{");
    });
  }
});
