// HRP-243, HRP-1226: whether the caller sees the results is the API's
// answer (`can_view_results`); the page derives nothing from the role, the
// status or the participants. What each flag draws is rendered in
// assessment-own-flags.test.tsx; this pins the source of the flags.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const SOURCE = readFileSync(
  resolve(__dirname, "../app/(dashboard)/assessments/[id]/page.tsx"),
  "utf8",
);

describe("Assessment detail — Results visibility (HRP-243)", () => {
  it("reads the flags off the assessment", () => {
    expect(SOURCE).toContain("const canViewResults = assessment?.can_view_results ?? false;");
    expect(SOURCE).toContain(
      "const canViewDetailedResults = assessment?.can_view_detailed_results ?? false;",
    );
    expect(SOURCE).not.toMatch(/isSelfParticipant|isPrivileged|readsSectionList/);
  });

  it("gates the Results card render on canViewResults", () => {
    expect(SOURCE).toMatch(
      /\{canViewResults && assessment\.results\.length > 0 && \(/,
    );
  });
});
