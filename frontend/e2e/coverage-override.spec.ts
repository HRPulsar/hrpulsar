import { test, expect, type Page } from "./fixtures";
import { API_BASE, openCoverageStep, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-863 — the company overrules the computed mode and agent type of a
 * step, from the step's panel (HRP-1280: every per-step action lives there).
 *
 * Five estimated steps, 900 h a year. Moving a judgement step (200 h) to
 * "AI does it" by hand moves its card to the AI lane and takes its hours off
 * people's time after AI, and makes it a step a bot instruction can be
 * written for; "Return to computed" undoes all of it. A step no single AI
 * role covers becomes an agent's once the company names the role.
 */
const hours = async (page: Page, side: "before" | "after") =>
  Number(await page.getByTestId("coverage-hours").getAttribute(`data-${side}`));
const count = async (page: Page, key: string) =>
  Number(await page.getByTestId(`coverage-to-finish-${key}`).getAttribute("data-count"));

test.describe("Coverage — manual mode and agent type", () => {
  test("override, return to computed, name an agent type", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };

    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: { type: "process", description: "E2E fixture", title: `Month-end close ${Date.now()}` },
      })
    ).json();
    const step = async (title: string, codes: string[], hours: number, runs: number) =>
      (
        await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
          headers,
          data: { title, primitive_codes: codes, hours_per_run: hours, runs_per_year: runs },
        })
      ).json();
    await step("Extract the invoice data", ["P1"], 8, 50);
    await step("Draft the summary", ["P1", "P5"], 2, 50);
    const judged = await step("Decide on the exceptions", ["P6"], 4, 50);
    await step("Approve the payment", ["P6"], 2, 50);
    const uncovered = await step("Build and word the report", ["P5", "P9"], 1, 100);

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId("coverage-hours")).toHaveAttribute("data-before", "900");
    const afterComputed = await hours(page, "after");
    await expect(page.getByTestId("coverage-lane-ai")).toHaveAttribute("data-steps", "1");
    const card = page.getByTestId(`coverage-match-row-${judged.id}`);
    await expect(card).toHaveAttribute("data-lane", "people");
    await openCoverageStep(page, judged.id);
    await expect(page.getByTestId(`coverage-btn-get-skill-${judged.id}`)).toHaveCount(0);

    // The mode, from the folded "Change the split by hand".
    const changeMode = page.getByTestId(`coverage-btn-change-mode-${judged.id}`);
    await page
      .getByTestId("coverage-step-panel")
      .locator("details", { has: changeMode })
      .locator("summary")
      .click();
    await changeMode.click();
    await page.getByTestId(`coverage-btn-change-mode-${judged.id}-option-automatable`).click();
    await expect(card).toHaveAttribute("data-lane", "ai", { timeout: 10000 });
    await expect(page.getByTestId("coverage-lane-ai")).toHaveAttribute("data-steps", "2");
    // An automatable step is freed whole: its 200 h leave people's time.
    await expect.poll(() => hours(page, "after")).toBe(afterComputed - 200);
    await expect(page.getByTestId("coverage-hours")).toHaveAttribute("data-before", "900");
    // No AI role covers P6: the step waits for one (HRP-863). The panel does
    // not argue with the company meanwhile - no quality light on an AI nobody
    // picked (decision 2026-09-21), no instruction before a role - and asks
    // for the role right there.
    await expect(page.getByTestId(`coverage-quality-${judged.id}`)).toHaveCount(0);
    await expect(page.getByTestId(`coverage-btn-get-skill-${judged.id}`)).toHaveCount(0);
    await expect(card).toHaveAttribute("data-todo", /\bbots\b/);
    await expect(page.getByTestId(`coverage-btn-change-pack-${judged.id}`)).toBeVisible();

    // Back to what the catalog says.
    await changeMode.click();
    await page.getByTestId(`coverage-btn-change-mode-${judged.id}-reset`).click();
    await expect(card).toHaveAttribute("data-lane", "people", { timeout: 10000 });
    await expect.poll(() => hours(page, "after")).toBe(afterComputed);
    await expect(page.getByTestId(`coverage-btn-get-skill-${judged.id}`)).toHaveCount(0);
    await expect(page.getByTestId(`coverage-quality-${judged.id}`)).toHaveAttribute("data-quality", "no");

    // The AI role, where no single one covered the step.
    const uncoveredCard = page.getByTestId(`coverage-match-row-${uncovered.id}`);
    await expect(uncoveredCard).toHaveAttribute("data-verdict", "gap");
    await expect(uncoveredCard).toHaveAttribute("data-todo", /\bpeople\b/);
    const peopleOpen = await count(page, "people");
    await openCoverageStep(page, uncovered.id);
    await page.getByTestId(`coverage-btn-change-pack-${uncovered.id}`).click();
    await page.getByTestId(`coverage-btn-change-pack-${uncovered.id}-option-drafting`).click();
    await expect(uncoveredCard).toHaveAttribute("data-verdict", "agent", { timeout: 10000 });
    // Set by hand: its menu offers the computed value back.
    await page.getByTestId(`coverage-btn-change-pack-${uncovered.id}`).click();
    await expect(page.getByTestId(`coverage-btn-change-pack-${uncovered.id}-reset`)).toBeVisible();
    await page.keyboard.press("Escape");

    // To finish re-reads: the step left "Put people on their steps" for
    // the bot's work.
    await expect(uncoveredCard).not.toHaveAttribute("data-todo", /\bpeople\b/);
    await expect(uncoveredCard).toHaveAttribute("data-todo", /\binstructions\b/);
    await expect.poll(() => count(page, "people")).toBe(peopleOpen - 1);
  });
});
