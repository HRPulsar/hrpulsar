import { test, expect } from "./fixtures";
import { API_BASE, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-1364 - Admin → API keys: a key is shown once, opens the skill library,
 * and stops opening it once revoked.
 */
test.describe("API keys", () => {
  test("create → the key is shown → reload → it is gone → revoke", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    // Not /dashboard: it sends a new admin to /onboarding, over the click.
    await page.goto("/bot-skills");
    await page.getByTestId("sidebar-link-api-keys").click();
    await expect(page).toHaveURL(/\/settings\/api-keys$/, { timeout: 15000 });
    await expect(page.getByTestId("api-keys-empty")).toBeVisible({ timeout: 15000 });
    // The short address is a route of our own proxy, so only the cloud shows it.
    const me = await page.request.get(`${API_BASE}/auth/me`, {
      headers: { Authorization: `Bearer ${admin.accessToken}` },
    });
    const saas = (await me.json()).deployment_mode === "saas";
    await expect(page.getByTestId("api-keys-mcp-url")).toHaveText(
      saas ? /^https?:\/\/[^/]+\/mcp$/ : /\/api\/mcp$/,
    );

    await page.getByTestId("api-keys-btn-create").click();
    await expect(page.getByTestId("api-keys-btn-submit")).toBeDisabled();
    await page.getByTestId("api-keys-input-name").fill("Sales assistant");
    await page.getByTestId("api-keys-btn-submit").click();
    const secret = page.getByTestId("api-keys-secret");
    await expect(secret).toHaveText(/^hrps_/, { timeout: 10000 });
    const key = (await secret.textContent())!;

    // Neither Esc nor a click outside loses the only copy.
    await page.keyboard.press("Escape");
    await page.mouse.click(5, 5);
    await expect(secret).toBeVisible();
    // The address and the header the page gives are the ones that open it.
    const address = (await page.getByTestId("api-keys-rest-url").textContent())!;
    expect(address).toMatch(/\/api\/v1\/skills$/);
    await expect(page.getByTestId("api-keys-rest-header")).toHaveText("X-API-Key: YOUR_KEY");
    const read = () =>
      page.request.get(`${API_BASE}/v1/skills`, { headers: { "X-API-Key": key } });
    expect((await read()).status()).toBe(200);

    await page.getByTestId("api-keys-btn-done").click();
    await page.reload();
    const table = page.getByTestId("api-keys-table");
    await expect(table).toContainText("Sales assistant", { timeout: 15000 });
    await expect(table).toContainText(key.slice(0, 10));
    expect(await page.content()).not.toContain(key);
    // A new company has no skill open to everyone.
    await expect(page.getByTestId("api-keys-nothing-to-read")).toBeVisible();

    const revoke = table.locator('[data-testid^="api-keys-btn-revoke-"]');
    await revoke.click();
    await page.getByTestId("api-keys-btn-revoke-confirm").click();
    await expect(revoke).toHaveCount(0, { timeout: 10000 });
    await expect(table).toContainText("Sales assistant");
    expect((await read()).status()).toBe(401);
  });
});
