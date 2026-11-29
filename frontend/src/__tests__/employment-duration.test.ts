// HRP-1132: the Experience tab's duration chip is worded per locale - it
// arrived as an English string ("2 years 2 months") on ru and de too.
// Catalogs are discovered, not named: ru.json is enterprise-only.

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { createTranslator } from "next-intl";
import { describe, expect, it } from "vitest";

import { formatEmploymentDuration } from "@/lib/employment-duration";

const MESSAGES = resolve(__dirname, "../../messages");

const EXPECTED: Record<string, [string, string, string, string]> = {
  en: ["2 years 2 months", "6 days", "1 year", "5 months 21 days"],
  de: ["2 Jahre 2 Monate", "6 Tage", "1 Jahr", "5 Monate 21 Tage"],
  // Escaped: the public tree carries no Cyrillic (sync guard).
  ru: ["2 \u0433\u043e\u0434\u0430 2 \u043c\u0435\u0441\u044f\u0446\u0430", "6 \u0434\u043d\u0435\u0439", "1 \u0433\u043e\u0434", "5 \u043c\u0435\u0441\u044f\u0446\u0435\u0432 21 \u0434\u0435\u043d\u044c"],
};

describe("employment duration chip (HRP-1132)", () => {
  for (const file of readdirSync(MESSAGES).filter((f) => f.endsWith(".json"))) {
    const locale = basename(file, ".json");
    it(`reads in ${locale}`, () => {
      const messages = JSON.parse(readFileSync(resolve(MESSAGES, file), "utf8"));
      // Untyped: the catalog is read at run time, not the app's typed one.
      const t = createTranslator({ locale, messages, namespace: "employees" }) as unknown as (
        key: string,
        values: { count: number },
      ) => string;
      const fmt = (years: number, months: number, days: number) =>
        formatEmploymentDuration(t, { years, months, days });
      const got = [fmt(2, 2, 0), fmt(0, 0, 6), fmt(1, 0, 0), fmt(0, 5, 21)];
      if (EXPECTED[locale]) expect(got).toEqual(EXPECTED[locale]);
      else for (const s of got) expect(s).toMatch(/^\d/);
    });
  }
});
