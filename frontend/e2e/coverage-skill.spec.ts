import { test, expect } from "./fixtures";
import { API_BASE, openCoverageStep, registerUser, setAuthTokens } from "./helpers";

/** The generation is one live LLM call (30 credits); opt in locally with
 * E2E_LLM=1 against a backend that has a key. CI runs the negative case and
 * the button states only. */
const LIVE_LLM = process.env.E2E_LLM === "1";

/**
 * HRP-762 — SKILL.md of a step (REFACTOR_PLAN §4.4, §7.6): the button is
 * there for a step an agent can perform and absent for a step blocked by
 * judgement; with a live model the file is generated, previewed and
 * downloaded as SKILL.md.
 *
 * W6 (§5.12): the generation runs in a Celery task. HRP-1202: starting it
 * closes the dialog, and the page polls until the row reads ready.
 */
test.describe("Coverage — agent skill", () => {
  let accessToken: string;
  let refreshToken: string;
  let containerId: string;
  let agentStepId: string;
  let blockedStepId: string;

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage();
    const admin = await registerUser(page);
    accessToken = admin.accessToken;
    refreshToken = admin.refreshToken;
    const headers = { Authorization: `Bearer ${accessToken}` };
    containerId = (
      await (
        await page.request.post(`${API_BASE}/work/containers`, {
          headers,
          data: {
            type: "process",
            title: "Invoice intake",
            description:
              "Supplier invoices arrive by email; the fields are extracted into the ledger and a manager approves the exceptions.",
          },
        })
      ).json()
    ).id;
    agentStepId = (
      await (
        await page.request.post(`${API_BASE}/work/containers/${containerId}/steps`, {
          headers,
          data: { title: "Extract the invoice fields", primitive_codes: ["P1"] },
        })
      ).json()
    ).id;
    blockedStepId = (
      await (
        await page.request.post(`${API_BASE}/work/containers/${containerId}/steps`, {
          headers,
          data: { title: "Approve the exceptions", primitive_codes: ["P6"] },
        })
      ).json()
    ).id;
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, accessToken, refreshToken);
    await page.goto(`/coverage/${containerId}`);
    await expect(page.getByTestId("coverage-detail")).toBeVisible({ timeout: 10000 });
    await page.getByTestId("coverage-tab-map").click();
    await expect(page.getByTestId("coverage-match-list")).toBeVisible({ timeout: 10000 });
  });

  test("Get the skill only where an agent can perform the step", async ({ page }) => {
    await expect(page.getByTestId(`coverage-match-row-${agentStepId}`)).toHaveAttribute(
      "data-verdict",
      "agent",
    );
    await openCoverageStep(page, agentStepId);
    await expect(page.getByTestId(`coverage-btn-get-skill-${agentStepId}`)).toBeVisible();
    await expect(page.getByTestId(`coverage-skill-status-${agentStepId}`)).toHaveAttribute(
      "data-status",
      "none",
    );
    // HRP-1363: nothing written yet - nothing in the library to open.
    await expect(page.getByTestId(`coverage-link-bot-skill-${agentStepId}`)).toHaveCount(0);
    // Blocked by judgement: People do it, no button - no AI role performs it.
    await expect(page.getByTestId(`coverage-match-row-${blockedStepId}`)).toHaveAttribute(
      "data-lane",
      "people",
    );
    await openCoverageStep(page, blockedStepId);
    await expect(page.getByTestId(`coverage-btn-get-skill-${blockedStepId}`)).toHaveCount(0);
  });

  test("Get the skill asks first; Cancel starts nothing (HRP-960)", async ({ page }) => {
    await openCoverageStep(page, agentStepId);
    await page.getByTestId(`coverage-btn-get-skill-${agentStepId}`).click();
    await expect(page.getByTestId("coverage-skill-confirm-btn-confirm")).toBeVisible();
    await expect(page.getByTestId("coverage-modal-skill")).toHaveCount(0);
    await page.getByTestId("coverage-skill-confirm-btn-cancel").click();
    await expect(page.getByTestId("coverage-skill-confirm-btn-confirm")).toHaveCount(0);
    await expect(page.getByTestId("coverage-modal-skill")).toHaveCount(0);
    await expect(page.getByTestId(`coverage-skill-status-${agentStepId}`)).toHaveAttribute(
      "data-status",
      "none",
    );
  });

  test("live: generate, preview and download SKILL.md", async ({ page }) => {
    test.skip(!LIVE_LLM, "needs a live model: run with E2E_LLM=1");
    await openCoverageStep(page, agentStepId);
    await page.getByTestId(`coverage-btn-get-skill-${agentStepId}`).click();
    // HRP-960: the generation is a charge - it starts once confirmed.
    await page.getByTestId("coverage-skill-confirm-btn-confirm").click();
    // Queued, not awaited: no modal holds the reader, the row says it is
    // being written and turns ready by itself - no reload.
    await expect(page.getByTestId("coverage-modal-skill")).toHaveCount(0);
    const status = page.getByTestId(`coverage-skill-status-${agentStepId}`);
    await expect(status).toHaveAttribute("data-status", "generating", { timeout: 15000 });
    await expect(status).toHaveAttribute("data-status", "ready", { timeout: 120000 });
    await page.getByTestId(`coverage-btn-get-skill-${agentStepId}`).click();
    await expect(page.getByTestId("coverage-modal-skill")).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId("coverage-skill-preview")).toContainText("---", {
      timeout: 10000,
    });
    await expect(page.getByTestId("coverage-skill-preview")).toContainText(/name:/);
    const downloadPromise = page.waitForEvent("download");
    await page.getByTestId("coverage-btn-skill-download").click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toBe("SKILL.md");
    // HRP-1363: the file is version 1 of a skill in the library.
    await page.keyboard.press("Escape");
    await page.getByTestId(`coverage-link-bot-skill-${agentStepId}`).click();
    await expect(page).toHaveURL(/\/bot-skills\/[0-9a-f-]{36}$/);
    await expect(page.getByTestId("bot-skill-heading")).toBeVisible({ timeout: 10000 });
  });
});
