// HRP-507: the DIVERGENCE badge on the vacancy Candidates block gets a
// real hover tooltip (up to 5 competences, then "and N more"), and
// clicking it opens Canvas already filtered to the divergent cells.
//
// Component mounting needs the whole table's data layer, so the contract
// is pinned by source-grep, as with the sibling structural tests.

import { readdirSync, readFileSync } from "node:fs";
import { basename, resolve } from "node:path";
import { describe, expect, it } from "vitest";

const TABLE = readFileSync(
  resolve(__dirname, "../components/recruitment/vacancy-candidates-table.tsx"),
  "utf8",
).replace(/\s+/g, " ");

const CANVAS = readFileSync(
  resolve(
    __dirname,
    "../app/(fullscreen)/recruitment/requisitions/[id]/assessments/canvas/page.tsx",
  ),
  "utf8",
).replace(/\s+/g, " ");

// Catalogs are discovered rather than hardcoded: ru.json is enterprise-only
// and absent from the public repo, where a fixed readFileSync would fail
// collection with ENOENT. Same approach as i18n-catalog-parity.test.ts.
const MESSAGES_DIR = resolve(__dirname, "../../messages");

const CATALOGS: [string, { recruitment: Record<string, string> }][] =
  readdirSync(MESSAGES_DIR)
    .filter((file) => file.endsWith(".json"))
    .sort()
    .map((file) => [
      basename(file, ".json"),
      JSON.parse(readFileSync(resolve(MESSAGES_DIR, file), "utf8")),
    ]);

const EN = CATALOGS.find(([locale]) => locale === "en")![1];

describe("Divergence badge tooltip (HRP-507)", () => {
  it("renders a Tooltip instead of the bare title attribute", () => {
    expect(TABLE).toContain("<TooltipContent");
    expect(TABLE).toContain("-divergence-tooltip`}");
    expect(TABLE).not.toContain("title={tooltipText}");
  });

  it("shows N divergent of M profile competences on a chip that is not a link", () => {
    expect(TABLE).toContain("const ratio = total > 0 ? `${count}/${total}` : String(count);");
    expect(TABLE).toContain("const total = row.profile_competence_count ?? 0;");
    // The badge sits directly under the trigger; no Link wraps it any more.
    expect(TABLE).toContain(
      "data-testid={`vacancy-candidates-row-${row.id}-divergence-trigger`} > <Badge",
    );
    // The trigger is reachable from the keyboard and names the ratio.
    expect(TABLE).toContain(
      '<span className="inline-flex" tabIndex={0} aria-label={t("candidatesTableDivergenceAria", { count, total })} />',
    );
  });

  it("links into the full-screen canvas from the tooltip, filtered to divergences and to this candidate", () => {
    expect(TABLE).toContain(
      "const canvasHref = `/recruitment/requisitions/${vacancyId}/assessments/canvas?filter=divergences&candidates=${row.id}`;",
    );
    expect(TABLE).toContain("-divergence-canvas-link`}");
    expect(TABLE).toContain('<Link href={canvasHref}');
  });

  it("summarises the competences beyond the previewed five", () => {
    expect(TABLE).toContain("const remaining = count - lines.length;");
    expect(TABLE).toContain(
      '{remaining > 0 && ( <p className="mt-0.5"> {t("candidatesTableDivergenceMore", { count: remaining })}',
    );
  });

  it("tells the user the badge opens Canvas", () => {
    expect(TABLE).toContain('t("candidatesTableDivergenceCanvasHint")');
    expect(EN.recruitment.candidatesTableDivergenceCanvasHint).toBe(
      "Click to view in Canvas",
    );
    for (const [locale, catalog] of CATALOGS) {
      expect(
        catalog.recruitment.candidatesTableDivergenceCanvasHint,
        locale,
      ).toBeTruthy();
    }
  });

  it("keeps the em dash for candidates with no divergence", () => {
    expect(TABLE).toContain("-divergence-empty`}");
  });

  // HRP-1044: the tooltip's link is hover-only — unreachable on touch and
  // from the keyboard — so the canvas is also a plain link under the chip.
  it("offers the canvas as a visible link next to the chip (HRP-1044)", () => {
    expect(TABLE).toContain(
      '<Link href={canvasHref} className="text-[11px] underline underline-offset-2 hover:opacity-80" data-testid={`vacancy-candidates-row-${row.id}-divergence-open-canvas`} >',
    );
    expect(TABLE).toContain('{t("candidatesTableDivergenceOpenCanvas")}');
    // The tooltip (and its own link) stays.
    expect(TABLE).toContain("-divergence-canvas-link`}");
  });

  it("renders the badge — chip plus visible link — on both surfaces", () => {
    // The desktop row's divergence cell.
    expect(TABLE).toContain(
      "-divergence`} > <DivergenceBadge row={row} vacancyId={vacancyId} /> </td>",
    );
    // The mobile card, only when the row diverges at all (HRP-1322: on a
    // competence or on the overall scores - one flag for both).
    expect(TABLE).toContain(
      '{row.score_divergence && ( <div className="mt-2"> <DivergenceBadge row={row} vacancyId={vacancyId} /> </div> )}',
    );
  });

  // HRP-1322: a manager score typed into the short dialog reaches no
  // competence cell, so the row can diverge with a count of zero. The chip
  // then says "Overall" instead of leaving a dash next to a "Scores
  // diverge" status.
  it("shows an Overall chip when only the two overall scores diverge", () => {
    expect(TABLE).toContain("if (count === 0 && row.score_divergence) {");
    expect(TABLE).toContain("-divergence-overall`}");
    expect(TABLE).toContain('{t("candidatesTableDivergenceOverall")}');
    for (const [locale, catalog] of CATALOGS) {
      expect(
        catalog.recruitment.candidatesTableDivergenceOverallHint,
        locale,
      ).toContain("{manager}");
    }
  });

  it("translates the visible link in every catalog", () => {
    expect(EN.recruitment.candidatesTableDivergenceOpenCanvas).toBe(
      "Open canvas",
    );
    for (const [locale, catalog] of CATALOGS) {
      expect(
        catalog.recruitment.candidatesTableDivergenceOpenCanvas,
        locale,
      ).toBeTruthy();
    }
  });

  it("makes Canvas honour ?filter=divergences on first render", () => {
    expect(CANVAS).toContain("const searchParams = useSearchParams();");
    expect(CANVAS).toContain(
      'useState( () => searchParams.get("filter") === "divergences", )',
    );
  });

  it("makes Canvas honour ?candidates= once the matrix has landed", () => {
    expect(CANVAS).toContain('searchParams.get("candidates")');
    expect(CANVAS).toContain(
      ".filter((c) => !wanted.has(c.candidate_vacancy_id))",
    );
  });
});
