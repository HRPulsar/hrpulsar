// HRP-1121: with four tiles in a row a tile is some 160 px wide and its card
// clips what does not fit - the hint icon first. A longer word in a tile's
// title needs a soft hyphen to break at.

import { readFileSync, readdirSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const dir = resolve(__dirname, "../../messages");
const TILES = [
  "kpiTotalAssessments",
  "kpiAvgAssessmentScore",
  "kpiTotalPdps",
  "kpiAvgPdpProgress",
];

describe("analytics tile titles can wrap (HRP-1121)", () => {
  it.each(readdirSync(dir).filter((f) => f.endsWith(".json")))("%s", (file) => {
    const { analytics } = JSON.parse(readFileSync(resolve(dir, file), "utf8"));
    for (const key of TILES)
      for (const part of analytics[key].split(/[\s\u00ad]/))
        expect(part.length, `${key}: ${part}`).toBeLessThanOrEqual(17);
  });
});
