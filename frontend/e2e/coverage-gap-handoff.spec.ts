import { test, expect } from "./fixtures";
import { API_BASE, openCoverageStep, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-762 — a gap handed to Recruitment (REFACTOR_PLAN §6, §7.6).
 *
 * A step that needs a judgement (P6) fits no agent pack and, on a fresh
 * tenant, no person: a gap. Its panel opens a hire need for it, then links
 * to the draft vacancy, and the vacancy is listed in Recruitment.
 *
 * W6 (§5.10): the work an AI role could take that nobody has automated is a
 * bot instruction to write, not a person to hire - its panel offers no hire
 * route.
 *
 * HRP-801 (QA 23.10): the vacancy names the process it was opened from.
 */
test.describe("Coverage — gap to hire need", () => {
  test("gap step → hire need → draft vacancy in Recruitment", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };

    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: {
          type: "process",
          title: `Credit release ${Date.now()}`,
          description: "The credit manager decides whether to release an order on credit hold.",
        },
      })
    ).json();
    const step = await (
      await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
        headers,
        data: { title: "Decide on the credit hold", primitive_codes: ["P6"] },
      })
    ).json();
    // Covered by an AI role, automated by nobody.
    const extraction = await (
      await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
        headers,
        data: { title: "Record the hold in the ledger", primitive_codes: ["P1"] },
      })
    ).json();

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });

    // The automatable step: a bot instruction to write, no hire route.
    await expect(page.getByTestId(`coverage-match-row-${extraction.id}`)).not.toHaveAttribute(
      "data-todo",
      /\bpeople\b/,
    );
    await openCoverageStep(page, extraction.id);
    await expect(page.getByTestId(`coverage-btn-get-skill-${extraction.id}`)).toBeVisible();
    await expect(page.getByTestId(`coverage-btn-hire-${extraction.id}`)).toHaveCount(0);

    // The gap: nobody on it, and the hire window with the three routes the
    // question actually has (W6 §5.9).
    const card = page.getByTestId(`coverage-match-row-${step.id}`);
    await expect(card).toHaveAttribute("data-verdict", "gap");
    await expect(card).not.toHaveAttribute("data-hire-need");
    await openCoverageStep(page, step.id);
    await expect(page.getByTestId(`coverage-nobody-${step.id}`)).toBeVisible();
    await page.getByTestId(`coverage-btn-hire-${step.id}`).click();
    await expect(page.getByTestId("coverage-modal-hire")).toBeVisible();
    await expect(page.getByTestId("coverage-hire-route-internal_first")).toBeVisible();
    await expect(page.getByTestId("coverage-hire-route-external")).toBeVisible();
    await expect(page.getByTestId("coverage-hire-route-agency")).toBeVisible();
    // Straight outside: the draft stays in Recruitment whatever the library
    // holds ("look inside first" would land on the talent market).
    await page.getByTestId("coverage-hire-route-external").click();
    await page.getByTestId("coverage-btn-hire-submit").click();
    await expect(page.getByTestId("coverage-modal-hire")).toBeHidden({ timeout: 10000 });

    const link = page.getByTestId(`coverage-link-vacancy-${step.id}`);
    await expect(link).toBeVisible({ timeout: 15000 });
    // Handed over once: the panel no longer offers a second hire need.
    await expect(page.getByTestId(`coverage-btn-hire-${step.id}`)).toHaveCount(0);
    await expect(card).toHaveAttribute("data-hire-need");
    const href = await link.getAttribute("href");
    expect(href).toMatch(/\/recruitment\/requisitions\/[0-9a-f-]+$/);
    const vacancyId = href!.split("/").pop()!;

    // The draft vacancy exists in Recruitment, titled after the breakdown.
    await page.goto("/recruitment/requisitions");
    await expect(page.getByTestId(`vacancy-list-row-${vacancyId}`)).toBeVisible({
      timeout: 10000,
    });
    await expect(page.getByTestId(`vacancy-list-row-${vacancyId}`)).toContainText(
      container.title,
    );

    await page.goto(`/recruitment/requisitions/${vacancyId}`);
    const origin = page.getByTestId("hire-need-origin-link");
    await expect(origin).toHaveText(container.title, { timeout: 10000 });
    await expect(origin).toHaveAttribute("href", `/coverage/${container.id}`);
  });
});
