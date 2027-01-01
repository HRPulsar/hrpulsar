// HRP-192 REDO: the disabled "In progress" option inside the Change status
// modals has a (i) hint. QA reported that hovering it didn't surface the
// tooltip "Manual transition is not allowed" — the previous attempt used
// the native HTML `title` attribute on a SelectItem whose CSS sets
// pointer-events: none, so the cursor never landed on a hover target.
//
// The fix renders the hint through the project Tooltip primitive with a
// `pointer-events-auto` span that swallows pointer/click so Radix Select
// doesn't treat the icon as a re-select. We can't easily mount the full
// page under vitest (no jsdom), so we pin the rule by source-grep.

import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { createTranslator } from "next-intl";
import { describe, expect, it } from "vitest";

const SOURCE = readFileSync(
  resolve(__dirname, "../app/(dashboard)/assessments/page.tsx"),
  "utf8",
);

describe("Change status modal — Manual forbidden hint (HRP-192 REDO)", () => {
  it("imports Tooltip primitives", () => {
    expect(SOURCE).toMatch(/from "@\/components\/ui\/tooltip"/);
    expect(SOURCE).toMatch(/Tooltip,\s*TooltipContent,\s*TooltipTrigger/);
  });

  it("renders a ManualForbiddenHint instead of the bare native title attribute", () => {
    expect(SOURCE).toMatch(/function ManualForbiddenHint\(/);
    expect(SOURCE).toMatch(/<ManualForbiddenHint/);
    // Make sure no stale title="Manual transition is not allowed" sneaks back.
    expect(SOURCE).not.toMatch(/title=\{forbidden\s*\?/);
  });

  it("makes the hint hoverable by overriding pointer-events on the icon", () => {
    expect(SOURCE).toMatch(/pointer-events-auto/);
  });

  it("uses the shared tooltip copy and stops propagation to the SelectItem", () => {
    // HRP-476: the copy is resolved through the `assessments` namespace from
    // the shared key, then rendered in both the aria-label and the tooltip.
    expect(SOURCE).toMatch(
      /const tooltip = t\(ASSESSMENT_MANUAL_FORBIDDEN_TOOLTIP_KEY\);/,
    );
    expect(SOURCE).toMatch(/TooltipContent>\{tooltip\}<\/TooltipContent/);
    expect(SOURCE).toMatch(/onPointerDown=\{\(e\) => e\.stopPropagation\(\)\}/);
    expect(SOURCE).toMatch(/onClick=\{\(e\) => e\.stopPropagation\(\)\}/);
  });
});

// HRP-1149: Single employee's Create stays inactive until both a title and an
// employee are set, and the inactive button says which one is missing.
describe("Create assessment - Single employee needs a title and an employee (HRP-1149)", () => {
  it("derives the missing part from the trimmed title and the picked employee", () => {
    expect(SOURCE).toContain(
      'const createSingleMissing = createPending ? null : !form.title.trim()\n    ? createEmployee ? "title" : "both"\n    : createEmployee ? null : "employee";',
    );
  });

  it("renders a disabled Create with the reason while something is missing", () => {
    const blocked = SOURCE.slice(SOURCE.indexOf("{createSingleMissing ? ("));
    const enabled = blocked.indexOf(") : (");
    const branch = blocked.slice(0, enabled);
    expect(branch).toMatch(/<Button\s+disabled\s/);
    expect(branch).toContain('data-testid="assessments-modal-create-btn-submit"');
    expect(branch).toContain('data-testid="assessments-modal-create-btn-submit-hint"');
    expect(branch).toContain('t("createSingleMissing", { missing: createSingleMissing })');
    expect(branch).not.toContain("onClick={handleCreateSingle}");
    expect(blocked.slice(enabled, enabled + 300)).toContain("onClick={handleCreateSingle}");
  });

  it("words every missing part in every catalog", () => {
    const dir = resolve(__dirname, "../../messages");
    for (const file of readdirSync(dir).filter((f) => f.endsWith(".json"))) {
      const messages = JSON.parse(readFileSync(resolve(dir, file), "utf8"));
      const t = createTranslator({ locale: file.replace(".json", ""), messages, namespace: "assessments" }) as unknown as (
        key: string,
        values: { missing: string },
      ) => string;
      const texts = ["title", "employee", "both"].map((missing) => t("createSingleMissing", { missing }));
      expect(new Set(texts).size, file).toBe(3);
    }
  });
});
