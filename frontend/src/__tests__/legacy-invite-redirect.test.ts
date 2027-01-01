import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

// HRP-1431: evaluator links mailed in the old form must land on the public
// form, and the redirect must stay temporary - a cached 308 cannot be undone.
describe("the old evaluator link", () => {
  const config = readFileSync(
    path.resolve(__dirname, "../../next.config.ts"),
    "utf-8",
  );

  it("redirects to the public assessment form, temporarily", () => {
    expect(config).toMatch(
      /source: "\/recruitment\/invite\/:token",\s*destination: "\/public\/assessments\/:token",\s*permanent: false,/,
    );
  });
});
