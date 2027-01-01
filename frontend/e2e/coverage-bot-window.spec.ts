import type { Locator, Page } from "@playwright/test";

import { test, expect } from "./fixtures";
import { API_BASE, openCoverageStep, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-1378 - "I have a bot for this" on a phone: bots with names as long as
 * the field takes, of another role, wrap inside their buttons - the window
 * and its questions never scroll sideways, nor does the step panel the bot
 * lands in, nor the window of its key.
 */
test("the bot window holds long names without a sideways scroll", async ({ page }) => {
  const admin = await registerUser(page);
  await setAuthTokens(page, admin.accessToken, admin.refreshToken);
  const headers = { Authorization: `Bearer ${admin.accessToken}` };
  const request = page.request;

  const container = await (
    await request.post(`${API_BASE}/work/containers`, {
      headers,
      data: { type: "process", description: "E2E fixture", title: `Bot window ${Date.now()}` },
    })
  ).json();
  const addStep = async (title: string, primitive_codes: string[]) =>
    (
      await (
        await request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
          headers,
          data: { title, primitive_codes },
        })
      ).json()
    ).id as string;
  // P1 + P5 is drafting's.
  const step = await addStep("W".repeat(120), ["P1", "P5"]);
  const other = await addStep("Draft the summary", ["P1", "P5"]);
  const packs: { id: string; code: string; tenant_id: string | null }[] = await (
    await request.get(`${API_BASE}/ai-workforce/packs`, { headers })
  ).json();
  const roleId = (code: string) => packs.find((p) => p.code === code && p.tenant_id === null)!.id;
  const addBot = async (name: string, code: string) => {
    const made = await request.post(`${API_BASE}/ai-workforce/agents`, {
      headers,
      data: { name, pack_id: roleId(code) },
    });
    expect(made.status()).toBe(201);
    return (await made.json()).id as string;
  };
  const foreign = await addBot("W".repeat(200), "triage_router");
  const own = await addBot("M".repeat(200), "drafting");
  for (let i = 0; i < 12; i++) await addBot(`Support assistant ${i}`, "triage_router");

  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto(`/coverage/${container.id}`);
  await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
  await openCoverageStep(page, step);
  const link = `coverage-btn-use-agent-${step}`;
  await page.getByTestId(link).click();

  await expect(page.getByTestId(`${link}-agent-${foreign}`)).toBeVisible();
  await expectNoSidewaysScroll(page, link);
  // Several lines, all of them inside the button.
  const badge = page.getByTestId(`${link}-agent-${foreign}`);
  expect((await badge.boundingBox())!.height).toBeGreaterThan(60);
  expect(await badge.evaluate((el) => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBe(true);

  // The question of a bot of another role.
  await badge.click();
  await expect(page.getByTestId(`${link}-role-change`)).toBeVisible();
  await expectNoSidewaysScroll(page, link);
  await page.getByTestId(`${link}-role-change`).getByRole("button").first().click();

  // The question about the role's other steps.
  await page.getByTestId(`${link}-agent-${own}`).click();
  await expect(page.getByTestId("coverage-bot-series-ask")).toBeVisible();
  await expectNoSidewaysScroll(page, link);
  await expect(page.getByTestId(`coverage-match-row-${other}`)).toBeAttached();

  // The bot on the step: the panel names it.
  await page.getByTestId("coverage-bot-series-one").click();
  await expect(page.getByTestId(`coverage-step-bot-${step}`)).toContainText("MMMM", { timeout: 10000 });
  const panel = page.locator("aside", { has: page.getByTestId("coverage-step-panel") });
  await expectFits(panel);

  // Its key, the bot in the title.
  await page.getByTestId(`coverage-btn-runs-connect-${step}`).click();
  await expect(page.getByTestId("coverage-runs-key-dialog")).toBeVisible();
  await expectFits(page.getByTestId("coverage-runs-key-dialog"));
});

const expectNoSidewaysScroll = (page: Page, link: string) => expectFits(page.getByTestId(`${link}-dialog`));

async function expectFits(target: Locator) {
  const [content, box] = await target.evaluate((el) => [el.scrollWidth, el.clientWidth]);
  expect(content).toBeLessThanOrEqual(box);
}
