import { test, expect } from "./fixtures";
import { registerUser, setAuthTokens, completeOnboarding } from "./helpers";

test.describe("Sidebar navigation", () => {
  let accessToken: string;
  let refreshToken: string;

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage();
    const creds = await registerUser(page);
    accessToken = creds.accessToken;
    refreshToken = creds.refreshToken;
    await completeOnboarding({ page, accessToken });
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, accessToken, refreshToken);
  });

  test("sidebar renders navigation links", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("sidebar-nav")).toBeVisible({
      timeout: 10000,
    });
    await expect(page.getByTestId("sidebar-link-dashboard")).toBeVisible();
    await expect(page.getByTestId("sidebar-link-employees")).toBeVisible();
    await expect(page.getByTestId("sidebar-link-company")).toBeVisible();
    await expect(page.getByTestId("sidebar-link-assessments")).toBeVisible();
    await expect(page.getByTestId("sidebar-link-development")).toBeVisible();
    await expect(page.getByTestId("sidebar-link-exams")).toBeVisible();
    await expect(page.getByTestId("sidebar-link-competences")).toBeVisible();
    // HRP-756: the work-design surface, for admin / hr / manager.
    await expect(page.getByTestId("sidebar-link-coverage")).toBeVisible();
    // HRP-1361: the admin has it before there is a single skill.
    await expect(page.getByTestId("sidebar-link-bot-skills")).toBeVisible();
  });

  test("navigate via sidebar links", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("sidebar-nav")).toBeVisible({
      timeout: 10000,
    });

    await page.getByTestId("sidebar-link-employees").click();
    await expect(page).toHaveURL(/\/employees/);

    await page.getByTestId("sidebar-link-assessments").click();
    await expect(page).toHaveURL(/\/assessments/);

    await page.getByTestId("sidebar-link-exams").click();
    await expect(page).toHaveURL(/\/exams/);

    await page.getByTestId("sidebar-link-company").click();
    await expect(page).toHaveURL(/\/company/);

    await page.getByTestId("sidebar-link-coverage").click();
    await expect(page).toHaveURL(/\/coverage/, { timeout: 10000 });
    await expect(page.getByTestId("coverage-heading")).toBeVisible({ timeout: 10000 });

    await page.getByTestId("sidebar-link-bot-skills").click();
    await expect(page).toHaveURL(/\/bot-skills$/, { timeout: 10000 });
    await expect(page.getByTestId("bot-skills-heading")).toBeVisible({ timeout: 10000 });
  });

  test("dashboard development loop renders", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("dashboard-title")).toBeVisible({
      timeout: 10000,
    });
    await expect(page.getByTestId("dashboard-loop-stage-assessed")).toBeVisible();
    await expect(page.getByTestId("dashboard-loop-stage-gaps")).toBeVisible();
    await expect(page.getByTestId("dashboard-loop-stage-developing")).toBeVisible();
    await expect(page.getByTestId("dashboard-loop-stage-closed")).toBeVisible();
  });
});

test.describe("Header", () => {
  let accessToken: string;
  let refreshToken: string;

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage();
    const creds = await registerUser(page);
    accessToken = creds.accessToken;
    refreshToken = creds.refreshToken;
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, accessToken, refreshToken);
  });

  test("user menu opens", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("header-btn-user-menu")).toBeVisible({
      timeout: 10000,
    });
    await page.getByTestId("header-btn-user-menu").click();
    await expect(page.getByTestId("header-menu-settings")).toBeVisible({
      timeout: 3000,
    });
    await expect(page.getByTestId("header-menu-signout")).toBeVisible();
  });

  test("settings link from user menu", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("header-btn-user-menu")).toBeVisible({
      timeout: 10000,
    });
    await page.getByTestId("header-btn-user-menu").click();
    await expect(page.getByTestId("header-menu-settings")).toBeVisible({
      timeout: 3000,
    });
    await page.getByTestId("header-menu-settings").click();
    await expect(page).toHaveURL(/\/settings\/profile/);
  });

  test("sign out redirects to login", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("header-btn-user-menu")).toBeVisible({
      timeout: 10000,
    });
    await page.getByTestId("header-btn-user-menu").click();
    await expect(page.getByTestId("header-menu-signout")).toBeVisible({
      timeout: 3000,
    });
    await page.getByTestId("header-menu-signout").click();
    await expect(page).toHaveURL(/\/login/, { timeout: 10000 });
  });

  test("theme toggle works", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page.getByTestId("header-btn-theme")).toBeVisible({
      timeout: 10000,
    });

    const htmlBefore = await page.locator("html").getAttribute("class");
    await page.getByTestId("header-btn-theme").click();
    await page.waitForTimeout(500);
    const htmlAfter = await page.locator("html").getAttribute("class");

    expect(htmlAfter).not.toBe(htmlBefore);
  });
});
