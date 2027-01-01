import type { Locator } from "@playwright/test";
import { test, expect, type Page } from "./fixtures";
import { API_BASE, openCoverageStep, provisionTenantMember, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-863 — the company overrules the computed mode and agent type of a
 * step, from the step's panel (HRP-1280: every per-step action lives there).
 *
 * Five estimated steps, 900 h a year. Moving a judgement step (200 h) to
 * "AI does it" by hand moves its card to the AI lane; its hours leave
 * people's time after AI once the company names an AI role for it (HRP-1416),
 * which also makes it a step a bot instruction can be written for. "Return to
 * computed" takes the card and the hours back. A step no single AI role
 * covers (100 h) is people's time too until the role is named - a test of its
 * own, so that neither runs near the time limit.
 */
const hours = async (page: Page, side: "before" | "after") =>
  Number(await page.getByTestId("coverage-hours").getAttribute(`data-${side}`));
const count = async (page: Page, key: string) =>
  Number(await page.getByTestId(`coverage-to-finish-${key}`).getAttribute("data-count"));

/** The process of five steps, open on the screen by its admin. */
async function openMonthEndClose(page: Page) {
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
  return { judged, uncovered, afterComputed: await hours(page, "after") };
}

test.describe("Coverage — manual mode and agent type", () => {
  test("override the mode, name the role, return to computed", async ({ page }) => {
    const { judged, afterComputed } = await openMonthEndClose(page);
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
    // HRP-1416: no AI role takes it yet, so its 200 h stay people's time.
    const stepHours = page.getByTestId(`coverage-step-hours-${judged.id}`);
    await expect(stepHours).toHaveText("200 h a year");
    expect(await hours(page, "after")).toBe(afterComputed);
    await expect(page.getByTestId("coverage-hours")).toHaveAttribute("data-before", "900");
    // No AI role covers P6: the step waits for one (HRP-863). The panel does
    // not argue with the company meanwhile - no quality light on an AI nobody
    // picked (decision 2026-09-21), no instruction before a role - and asks
    // for the role right there.
    await expect(page.getByTestId(`coverage-quality-${judged.id}`)).toHaveCount(0);
    await expect(page.getByTestId(`coverage-btn-get-skill-${judged.id}`)).toHaveCount(0);
    await expect(card).toHaveAttribute("data-todo", /\bbots\b/);
    await page.getByTestId(`coverage-btn-change-pack-${judged.id}`).click();
    await page.getByTestId(`coverage-btn-change-pack-${judged.id}-option-drafting`).click();
    // An automatable step a role takes is freed whole.
    await expect.poll(() => hours(page, "after"), { timeout: 10000 }).toBe(afterComputed - 200);
    await expect(stepHours).toHaveText("200 h → 0 h a year");
    await expect(card).toHaveAttribute("data-lane", "ai");

    // Back to what the catalog says.
    await changeMode.click();
    await page.getByTestId(`coverage-btn-change-mode-${judged.id}-reset`).click();
    await expect(card).toHaveAttribute("data-lane", "people", { timeout: 10000 });
    await expect.poll(() => hours(page, "after")).toBe(afterComputed);
    await expect(page.getByTestId(`coverage-btn-get-skill-${judged.id}`)).toHaveCount(0);
    await expect(page.getByTestId(`coverage-quality-${judged.id}`)).toHaveAttribute("data-quality", "no");
  });

  test("name the AI role of a step no single one covers", async ({ page }) => {
    const { uncovered, afterComputed } = await openMonthEndClose(page);
    const uncoveredCard = page.getByTestId(`coverage-match-row-${uncovered.id}`);
    await expect(uncoveredCard).toHaveAttribute("data-verdict", "gap");
    await expect(uncoveredCard).toHaveAttribute("data-todo", /\bpeople\b/);
    const peopleOpen = await count(page, "people");
    await openCoverageStep(page, uncovered.id);
    await page.getByTestId(`coverage-btn-change-pack-${uncovered.id}`).click();
    await page.getByTestId(`coverage-btn-change-pack-${uncovered.id}-option-drafting`).click();
    await expect(uncoveredCard).toHaveAttribute("data-verdict", "agent", { timeout: 10000 });
    // HRP-1416: its 100 h go to review with the role, half of them the checker's.
    await expect.poll(() => hours(page, "after")).toBe(afterComputed - 50);
    // Set by hand: its menu offers the computed value back.
    await page.getByTestId(`coverage-btn-change-pack-${uncovered.id}`).click();
    await expect(page.getByTestId(`coverage-btn-change-pack-${uncovered.id}-reset`)).toBeVisible();
    await page.keyboard.press("Escape");
    // HRP-1294: Esc closes the menu, not the panel under it.
    await expect(page.getByTestId(`coverage-btn-change-pack-${uncovered.id}-reset`)).toHaveCount(0);
    await expect(page.getByTestId("coverage-step-panel")).toHaveAttribute("data-step", uncovered.id);

    // To finish re-reads: the step left "Put people on their steps" for
    // the bot's work.
    await expect(uncoveredCard).not.toHaveAttribute("data-todo", /\bpeople\b/);
    await expect(uncoveredCard).toHaveAttribute("data-todo", /\binstructions\b/);
    await expect.poll(() => count(page, "people")).toBe(peopleOpen - 1);
  });
});

/** HRP-1287: drags a map card along its row to another lane's head column. */
async function dragTo(page: Page, card: Locator, lane: "ai" | "review" | "people") {
  await card.scrollIntoViewIfNeeded();
  const from = (await card.boundingBox())!;
  const to = (await page.getByTestId(`coverage-lane-${lane}`).boundingBox())!;
  const x = from.x + from.width / 2;
  const y = from.y + from.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 12, y, { steps: 3 });
  await page.mouse.move(to.x + to.width / 2, y, { steps: 10 });
  await page.mouse.up();
}

/**
 * HRP-1287 — a step dragged to another lane is the same manual mode as the
 * panel's menu, after a confirmation: Cancel leaves it, Confirm moves it and
 * the hours follow from the backend. A step out of scope does not move, and
 * a reader moves nothing.
 */
test.describe("Coverage — drag a step to another lane", () => {
  test("cancel, confirm, out of scope, reader", async ({ page, browser }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: { type: "process", description: "E2E fixture", title: `Supplier onboarding ${Date.now()}` },
      })
    ).json();
    const step = async (title: string, codes: string[]) =>
      (
        await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
          headers,
          data: { title, primitive_codes: codes, hours_per_run: 2, runs_per_year: 50 },
        })
      ).json();
    const extracted = await step("Extract the invoice data", ["P1"]);
    const drafted = await step("Draft the summary", ["P1", "P5"]);
    const onSite = await step("Unload the delivery", ["B2"]);

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
    const card = page.getByTestId(`coverage-match-row-${drafted.id}`);
    await expect(card).toHaveAttribute("data-lane", "review");
    await expect(page.getByTestId("coverage-lane-ai")).toHaveAttribute("data-steps", "1");
    const after = await hours(page, "after");
    const dialog = page.getByTestId("coverage-move-dialog");

    // Cancel: the step stays where it was.
    await dragTo(page, card, "ai");
    await expect(dialog).toContainText("Are you sure an AI agent can do “Draft the summary” on its own?");
    await page.getByTestId("coverage-move-cancel").click();
    await expect(dialog).toHaveCount(0);
    await expect(card).toHaveAttribute("data-lane", "review");
    await expect(page.getByTestId("coverage-step-panel")).toHaveCount(0);

    // Confirm: the same manual mode as the menu; the hours are the backend's.
    await dragTo(page, card, "ai");
    await page.getByTestId("coverage-move-confirm").click();
    await expect(card).toHaveAttribute("data-lane", "ai", { timeout: 10000 });
    await expect(page.getByTestId("coverage-lane-ai")).toHaveAttribute("data-steps", "2");
    // 100 h a year, half of it checked by a person in the review lane.
    await expect.poll(() => hours(page, "after")).toBe(after - 50);

    // The keyboard. Esc during a drag cancels the drag, not the open panel.
    await openCoverageStep(page, drafted.id);
    const extractCard = page.getByTestId(`coverage-match-row-${extracted.id}`);
    const live = page.locator('[id^="DndLiveRegion"]');
    // dnd-kit's keyboard sensor listens for keys a tick after the pick-up,
    // and works out the lane under the card a render after a move: a quick
    // runner loses a key, or drops before the card is over the new lane. So
    // each key waits for what it announces, and a key the sensor missed is
    // pressed again - one too many would go a lane too far and fail.
    const pickUp = async () => {
      await extractCard.focus();
      await page.keyboard.press("Space");
      await expect(live).toContainText("“Extract the invoice data” is over the lane “AI does it”.");
    };
    const pressUntil = (key: string, said: string) =>
      expect(async () => {
        await page.keyboard.press(key);
        await expect(live).toContainText(said, { timeout: 1000 });
      }).toPass({ timeout: 10000 });
    const toReview = () => pressUntil("ArrowRight", "is over the lane “AI drafts, a person checks”");
    await pickUp();
    await toReview();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("coverage-step-panel")).toHaveAttribute("data-step", drafted.id);
    await expect(extractCard).toHaveAttribute("data-lane", "ai");
    await expect(dialog).toHaveCount(0);
    // Put back in its own lane: nothing to confirm.
    await pickUp();
    await pressUntil("Space", "“Extract the invoice data” stays where it was.");
    await expect(dialog).toHaveCount(0);
    // Space, one arrow - one lane - Space, Confirm: the card moves and keeps the keyboard.
    await pickUp();
    await toReview();
    await page.keyboard.press("Space");
    await expect(dialog).toContainText("Are you sure AI does “Extract the invoice data” with a person checking?");
    await page.getByTestId("coverage-move-confirm").press("Enter");
    await expect(extractCard).toHaveAttribute("data-lane", "review", { timeout: 10000 });
    await expect(extractCard).toBeFocused();
    await expect(page.getByTestId("coverage-step-panel")).toHaveAttribute("data-step", drafted.id);
    await page.getByTestId("coverage-step-panel-close").click();

    // Out of scope: only people can do it, so it does not move.
    const onSiteCard = page.getByTestId(`coverage-match-row-${onSite.id}`);
    await expect(onSiteCard).toHaveAttribute("title", "Only people can do this step");
    await dragTo(page, onSiteCard, "ai");
    await expect(dialog).toHaveCount(0);
    await expect(onSiteCard).toHaveAttribute("data-lane", "people");

    // A reader of the process moves nothing.
    const access = await page.request.put(`${API_BASE}/work/containers/${container.id}/access`, {
      headers,
      data: { visibility: "company", rules: [] },
    });
    expect(access.ok()).toBeTruthy();
    const readerTokens = await provisionTenantMember(
      { page, accessToken: admin.accessToken },
      { roleCode: "employee", firstName: "Rea", lastName: "Der" },
    );
    const readerContext = await browser.newContext();
    try {
      const reader = await readerContext.newPage();
      await setAuthTokens(reader, readerTokens.accessToken, readerTokens.refreshToken);
      await reader.goto(`/coverage/${container.id}`);
      const readerCard = reader.getByTestId(`coverage-match-row-${drafted.id}`);
      await expect(readerCard).toHaveAttribute("data-lane", "ai", { timeout: 10000 });
      await dragTo(reader, readerCard, "people");
      await expect(reader.getByTestId("coverage-move-dialog")).toHaveCount(0);
      await expect(readerCard).toHaveAttribute("data-lane", "ai");
      await expect(readerCard).not.toHaveAttribute("title", /./);
    } finally {
      await readerContext.close();
    }
  });
});
