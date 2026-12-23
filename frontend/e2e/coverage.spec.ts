import { test, expect } from "./fixtures";
import { API_BASE, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-762 — Coverage, the manual path (REFACTOR_PLAN §7.6).
 *
 * Fresh tenant: empty state → describe a process → add a step by hand → set
 * its capabilities → the Coverage tab names an agent type for it → Accept
 * all closes the breakdown. No LLM anywhere on this path.
 *
 * W6 (§5.4): the page opens on Coverage, not on Steps - the answer first,
 * the list of steps second.
 */
test.describe("Coverage — manual breakdown", () => {
  test("empty state → new process → step → capabilities → verdict → accept all", async ({
    page,
  }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);

    await page.goto("/coverage");
    await expect(page.getByTestId("coverage-empty")).toBeVisible({ timeout: 10000 });
    await page.getByTestId("coverage-btn-create-process").click();
    await expect(page).toHaveURL(/\/coverage\/new/, { timeout: 10000 });

    const title = `Contract review ${Date.now()}`;
    await page.getByTestId("coverage-input-title").fill(title);
    await page
      .getByTestId("coverage-textarea-description")
      .fill("Legal reviews every counterparty contract before signature.");
    await page.getByTestId("coverage-btn-submit").click();
    await expect(page).toHaveURL(/\/coverage\/[0-9a-f-]+$/, { timeout: 10000 });
    await expect(page.getByTestId("coverage-detail-title")).toContainText(title);
    // Coverage is the tab that opens, and it says there is nothing to cover.
    await expect(page.getByTestId("coverage-coverage-empty")).toBeVisible();

    // A step by hand, then its capabilities through the picker.
    await page.getByTestId("coverage-tab-steps").click();
    await expect(page.getByTestId("coverage-steps-empty")).toBeVisible();
    await page.getByTestId("coverage-step-input-new").fill("Check the draft against the playbook");
    await page.getByTestId("coverage-step-btn-add").click();
    const row = page.locator('li[data-testid^="coverage-step-row-"]').first();
    await expect(row).toBeVisible({ timeout: 10000 });
    await expect(row.locator('[data-testid$="-state"]')).toBeVisible();
    await row.locator('[data-testid$="-btn-capabilities"]').click();
    await expect(page.getByTestId("coverage-modal-capabilities")).toBeVisible();
    await page.getByTestId("coverage-capability-option-P1").click();
    await page.getByTestId("coverage-capability-option-P2").click();
    await page.getByTestId("coverage-btn-capabilities-save").click();
    await expect(page.getByTestId("coverage-modal-capabilities")).toBeHidden();
    await expect(row.locator('[data-testid$="-capability-P1"]')).toBeVisible();
    await expect(row.locator('[data-testid$="-capability-P2"]')).toBeVisible();

    // Coverage tab: P1 + P2 fit the compliance_check pack → an agent covers
    // the step; the verdict is preliminary until the breakdown is accepted.
    // HRP-1280: the map is the first tab; the step's card carries the verdict,
    // its panel the details.
    await page.getByTestId("coverage-tab-map").click();
    const verdict = page.locator('[data-testid^="coverage-match-row-"]').first();
    await expect(verdict).toHaveAttribute("data-verdict", "agent", { timeout: 10000 });
    await expect(verdict).toHaveAttribute("data-lane", "ai");
    await verdict.click();
    await expect(page.getByTestId("coverage-step-panel")).toBeVisible();
    await expect(page.locator('[data-testid^="coverage-tentative-"]').first()).toBeVisible();
    await expect(page.locator('[data-testid^="coverage-agent-"]').first()).toBeVisible();

    // W6 (§5.3): the quality sits in the step's panel. P1 is strong, P2
    // better than a person, and a step is only as good as its weakest
    // capability.
    await expect(page.locator('[data-testid^="coverage-quality-"]').first()).toHaveAttribute(
      "data-quality",
      "strong",
    );

    // W6 (§5.1): hours instead of the ordinal scales; HRP-1280: people's
    // time before and after reads on top as soon as one step has hours.
    await expect(page.getByTestId("coverage-hours")).toHaveAttribute("data-before", "0");
    await page.getByTestId("coverage-btn-weights").click();
    const hoursEditor = page.getByTestId("coverage-weights-wizard");
    await expect(hoursEditor).toBeVisible();
    await hoursEditor.locator('[data-testid$="-input-hours"]').fill("2");
    await hoursEditor.locator('[data-testid$="-input-runs"]').fill("50");
    await page.getByTestId("coverage-btn-weights-save").click();
    await expect(hoursEditor).toBeHidden();
    await expect(page.getByTestId("coverage-hours")).toHaveAttribute("data-before", "100", {
      timeout: 10000,
    });
    // HRP-861: an automatable step is freed whole - nothing stays with people.
    await expect(page.getByTestId("coverage-hours")).toHaveAttribute("data-after", "0");
    // No rate set: hours only, with a link to where the rate lives (§5.2).
    await expect(page.getByTestId("coverage-roi-rate")).toBeVisible();

    // Accept all: the container is active, nothing is preliminary any more.
    await page.getByTestId("coverage-tab-steps").click();
    await page.getByTestId("coverage-btn-accept-all").click();
    // The badge text is translated; the status is not.
    await expect(page.getByTestId("coverage-detail-status")).toHaveAttribute(
      "data-status",
      "active",
      { timeout: 10000 },
    );
    await expect(page.getByTestId("coverage-btn-accept-all")).toBeHidden();
    await page.getByTestId("coverage-tab-map").click();
    await expect(verdict).toHaveAttribute("data-verdict", "agent", { timeout: 10000 });
    await expect(page.locator('[data-testid^="coverage-tentative-"]')).toHaveCount(0);

    // HRP-1234: the open tab is in the address. A click writes it, a reload
    // opens the same tab, and To finish is there though the map never mounted.
    await page.getByTestId("coverage-tab-steps").click();
    await expect(page).toHaveURL(/tab=steps/);
    await page.reload();
    await expect(page.getByTestId("coverage-tab-steps")).toHaveAttribute("data-state", "active", {
      timeout: 10000,
    });
    await expect(page.getByTestId("coverage-to-finish")).toBeVisible({ timeout: 10000 });
    // HRP-1280: the To do tab is gone - its old address opens the map.
    await page.goto(page.url().replace(/tab=steps/, "tab=gaps"));
    await expect(page.getByTestId("coverage-tab-map")).toHaveAttribute("data-state", "active", {
      timeout: 10000,
    });

    // The list page shows the breakdown; the empty state is gone.
    await page.goto("/coverage");
    await expect(page.getByTestId("coverage-table")).toBeVisible({ timeout: 10000 });
    await expect(page.getByText(title)).toBeVisible();
    await expect(page.getByTestId("coverage-empty")).toBeHidden();
  });
});

/**
 * HRP-1294: the step panel sits over the map at every width - the map keeps
 * its width, another card opens with the panel open, Esc closes it and gives
 * the keyboard back to the card.
 */
test.describe("Coverage — the step panel over the map", () => {
  test("the map keeps its width; another card, Esc", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: { type: "process", description: "E2E fixture", title: `Invoice intake ${Date.now()}` },
      })
    ).json();
    const step = async (title: string, codes: string[]) =>
      (
        await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
          headers,
          data: { title, primitive_codes: codes },
        })
      ).json();
    const extract = await step("Extract the invoice data", ["P1"]);
    const draft = await step("Draft the summary", ["P1", "P5"]);

    for (const width of [1280, 1600]) {
      await page.setViewportSize({ width, height: 800 });
      await page.goto(`/coverage/${container.id}`);
      const map = page.getByTestId("coverage-map");
      await expect(map).toBeVisible({ timeout: 10000 });
      const before = (await map.boundingBox())!.width;

      const first = page.getByTestId(`coverage-match-row-${extract.id}`);
      await first.click();
      const panel = page.getByTestId("coverage-step-panel");
      await expect(panel).toHaveAttribute("data-step", extract.id);
      expect((await map.boundingBox())!.width).toBe(before);
      // It starts where the page's content does: the app's header stays in view.
      const content = (await page.locator("main").boundingBox())!;
      expect(content.y).toBeGreaterThan(0);
      expect((await panel.boundingBox())!.y).toBe(content.y);

      // The map stays live under the panel: another card opens in place.
      await page.getByTestId(`coverage-match-row-${draft.id}`).click();
      await expect(panel).toHaveAttribute("data-step", draft.id);

      await page.keyboard.press("Escape");
      await expect(panel).toHaveCount(0);
      await expect(page.getByTestId(`coverage-match-row-${draft.id}`)).toBeFocused();

      // A second click on the open step closes it.
      await first.click();
      await expect(panel).toHaveAttribute("data-step", extract.id);
      await first.click();
      await expect(panel).toHaveCount(0);
    }
  });
});

/**
 * HRP-1255 / HRP-1286: the archive stays out of the list until asked for, and
 * Restore brings a process back to the status it was archived from - an
 * accepted one comes back accepted. A fresh tenant and its own process; no
 * LLM on this path.
 */
test.describe("Coverage — archive and restore", () => {
  test("archive → Show archived → Restore → the status chip", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: { type: "process", description: "E2E fixture", title: `Month-end close ${Date.now()}` },
      })
    ).json();
    const step = await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
      headers,
      data: { title: "Reconcile the accounts", primitive_codes: ["P2"] },
    });
    // Without its step the process cannot be accepted, and the scenario
    // would end on a draft that proves nothing about the restore.
    expect(step.ok(), await step.text()).toBeTruthy();
    const accepted = await page.request.post(
      `${API_BASE}/work/containers/${container.id}/accept`,
      { headers },
    );
    expect(accepted.ok()).toBeTruthy();

    await page.goto("/coverage");
    const row = page.getByTestId(`coverage-row-${container.id}`);
    // The chip's text is translated; the status is not.
    const chip = page.getByTestId(`coverage-row-${container.id}-status`);
    const kebab = page.getByTestId(`coverage-row-${container.id}-btn-actions`);
    await expect(chip).toHaveAttribute("data-status", "active", { timeout: 10000 });

    // Archived from its row, the process leaves the list at once.
    await kebab.click();
    await page.getByTestId(`coverage-row-${container.id}-btn-archive`).click();
    await expect(row).toHaveCount(0, { timeout: 10000 });

    // "Show archived (1)" brings it back, marked as archived.
    const toggle = page.getByTestId("coverage-show-archived");
    await expect(toggle).toContainText("(1)");
    await toggle.getByRole("checkbox").click();
    await expect(chip).toHaveAttribute("data-status", "archived");

    // The archive is read-only: Restore where Archive was. The menu is on
    // screen first - before it opens, none of its items is there to miss.
    await kebab.click();
    const restore = page.getByTestId(`coverage-row-${container.id}-btn-restore`);
    await expect(restore).toBeVisible();
    await expect(page.getByTestId(`coverage-row-${container.id}-btn-access`)).toBeVisible();
    await expect(page.getByTestId(`coverage-row-${container.id}-btn-archive`)).toHaveCount(0);
    await expect(page.getByTestId(`coverage-row-${container.id}-btn-edit`)).toHaveCount(0);
    await restore.click();

    // Back to the status it was archived from, with no reload - in the list
    // and on its page.
    await expect(chip).toHaveAttribute("data-status", "active", { timeout: 10000 });
    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-detail-status")).toHaveAttribute(
      "data-status",
      "active",
      { timeout: 10000 },
    );
  });
});
