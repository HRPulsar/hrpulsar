import type { Locator, Page } from "@playwright/test";

import { test, expect } from "./fixtures";
import {
  apiSend,
  createDivision,
  provisionTenantMember,
  registerUser,
  setAuthTokens,
} from "./helpers";

test.describe("Company page", () => {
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

  test("company info card visible", async ({ page }) => {
    await page.goto("/company");
    await expect(page.getByTestId("company-card-info")).toBeVisible({
      timeout: 10000,
    });
    await expect(page.getByTestId("company-name")).toBeVisible({
      timeout: 10000,
    });
  });

  test("edit company button visible", async ({ page }) => {
    await page.goto("/company");
    await expect(page.getByTestId("company-btn-edit")).toBeVisible({
      timeout: 10000,
    });
  });

  test("edit company dialog opens", async ({ page }) => {
    await page.goto("/company");
    await page.getByTestId("company-btn-edit").click();
    await expect(page.getByTestId("company-modal-edit")).toBeVisible({
      timeout: 10000,
    });
    await expect(
      page.getByTestId("company-modal-edit-input-name"),
    ).toBeVisible({ timeout: 10000 });
    await expect(
      page.getByTestId("company-modal-edit-input-slug"),
    ).toBeVisible({ timeout: 10000 });
    await expect(
      page.getByTestId("company-modal-edit-btn-submit"),
    ).toBeVisible({ timeout: 10000 });
  });

  test("divisions card visible", async ({ page }) => {
    await page.goto("/company");
    await expect(page.getByTestId("company-divisions-card")).toBeVisible({
      timeout: 10000,
    });
  });

  test("add division button visible", async ({ page }) => {
    await page.goto("/company");
    await expect(page.getByTestId("company-divisions-btn-add")).toBeVisible({
      timeout: 10000,
    });
  });
});

test.describe("Division CRUD", () => {
  let accessToken: string;
  let refreshToken: string;
  let divisionId: string;

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage();
    const creds = await registerUser(page);
    accessToken = creds.accessToken;
    refreshToken = creds.refreshToken;
    const div = await createDivision(
      { page, accessToken },
      "Engineering",
    );
    divisionId = div.id;
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, accessToken, refreshToken);
  });

  test("division tree visible", async ({ page }) => {
    await page.goto("/company");
    await expect(page.getByTestId("company-divisions-tree")).toBeVisible({
      timeout: 10000,
    });
  });

  test("division node rendered", async ({ page }) => {
    await page.goto("/company");
    await expect(
      page.getByTestId(`company-division-${divisionId}`),
    ).toBeVisible({ timeout: 10000 });
    // HRP-942: the headcount and the menu show without a hover.
    await expect(
      page.getByTestId(`company-division-${divisionId}-employee-count`),
    ).toBeVisible();
    await expect(
      page.getByTestId(`company-division-${divisionId}-actions`),
    ).toBeVisible();
  });

  test("division actions dropdown", async ({ page }) => {
    await page.goto("/company");
    await page
      .getByTestId(`company-division-${divisionId}-actions`)
      .click();
    await expect(
      page.getByTestId(`company-division-${divisionId}-btn-edit`),
    ).toBeVisible({ timeout: 10000 });
    await expect(
      page.getByTestId(`company-division-${divisionId}-btn-delete`),
    ).toBeVisible({ timeout: 10000 });
    await expect(
      page.getByTestId(`company-division-${divisionId}-btn-add-child`),
    ).toBeVisible({ timeout: 10000 });
  });

  test("add division dialog opens", async ({ page }) => {
    await page.goto("/company");
    await page.getByTestId("company-divisions-btn-add").click();
    await expect(page.getByTestId("company-modal-division")).toBeVisible({
      timeout: 10000,
    });
    await expect(
      page.getByTestId("company-modal-division-input-name"),
    ).toBeVisible({ timeout: 10000 });
    await expect(
      page.getByTestId("company-modal-division-btn-submit"),
    ).toBeVisible({ timeout: 10000 });
  });

  test("edit division dialog opens from actions", async ({ page }) => {
    await page.goto("/company");
    await page
      .getByTestId(`company-division-${divisionId}-actions`)
      .click();
    await page
      .getByTestId(`company-division-${divisionId}-btn-edit`)
      .click();
    await expect(page.getByTestId("company-modal-division")).toBeVisible({
      timeout: 10000,
    });
    await expect(
      page.getByTestId("company-modal-division-input-name"),
    ).toHaveValue("Engineering", { timeout: 10000 });
  });

  test("a division keeps the subject area picked for it", async ({ page }) => {
    // HRP-1281: the area steers who is suggested for process steps.
    await page.goto("/company");
    await page.getByTestId("company-divisions-btn-add").click();
    await page.getByTestId("company-modal-division-input-name").fill("Sales EU");
    const area = page.getByTestId("company-modal-division-select-subject-area");
    await expect(area).toContainText("None");
    await area.click();
    await page.getByRole("option", { name: "Sales", exact: true }).click();
    const created = page.waitForResponse(
      (r) => r.url().endsWith("/divisions") && r.request().method() === "POST",
    );
    await page.getByTestId("company-modal-division-btn-submit").click();
    const { id } = await (await created).json();

    const reopen = async () => {
      await page.getByTestId(`company-division-${id}-actions`).click();
      await page.getByTestId(`company-division-${id}-btn-edit`).click();
      await expect(page.getByTestId("company-modal-division")).toBeVisible();
    };
    await reopen();
    await expect(area).toContainText("Sales");
    await area.click();
    await page.getByRole("option", { name: "None", exact: true }).click();
    await page.getByTestId("company-modal-division-btn-submit").click();
    await expect(page.getByTestId("company-modal-division")).toBeHidden();
    await reopen();
    await expect(area).toContainText("None");
  });

  test("delete division triggers confirm dialog", async ({ page }) => {
    await page.goto("/company");
    await page
      .getByTestId(`company-division-${divisionId}-actions`)
      .click();
    await page
      .getByTestId(`company-division-${divisionId}-btn-delete`)
      .click();
    await expect(page.getByTestId("confirm-dialog")).toBeVisible({
      timeout: 10000,
    });
    await expect(
      page.getByTestId("confirm-dialog-btn-confirm"),
    ).toBeVisible({ timeout: 10000 });
    await expect(
      page.getByTestId("confirm-dialog-btn-cancel"),
    ).toBeVisible({ timeout: 10000 });
  });
});

// HRP-1281: the area field of a division window follows the parent select.
// A parent with an area puts it in; a parent without one, the top level and,
// when editing, the saved parent give back what the form had put in; an area
// picked by hand stays until a parent with an area replaces it. One test per
// window, each on divisions of its own.
test.describe("Division subject area follows the parent", () => {
  let accessToken: string;
  let refreshToken: string;
  let salesEuId: string;
  let legalId: string;
  let officeId: string;
  let treeDeskId: string;
  let cardDeskId: string;

  test.beforeAll(async ({ browser }) => {
    const page = await browser.newPage();
    const creds = await registerUser(page);
    accessToken = creds.accessToken;
    refreshToken = creds.refreshToken;
    const api = { page, accessToken };
    const post = (data: Record<string, unknown>) =>
      apiSend(api, "post", "/divisions", data);
    const sales = await post({ name: "Sales branch", subject_area: "sales" });
    // No area of its own: it works under Sales, inherited.
    salesEuId = (await createDivision(api, "Sales branch EU", sales.id)).id;
    legalId = (await post({ name: "Legal branch", subject_area: "legal" })).id;
    // No area anywhere up this branch.
    officeId = (await createDivision(api, "Office branch")).id;
    treeDeskId = (
      await post({ name: "Tree desk", parent_id: officeId, subject_area: "finance" })
    ).id;
    // Inherits Sales: no area of its own.
    cardDeskId = (await createDivision(api, "Card desk", sales.id)).id;
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, accessToken, refreshToken);
  });

  const pick = async (page: Page, select: Locator, name: string) => {
    await select.click();
    await page.getByRole("option", { name, exact: true }).click();
  };
  const saved = (page: Page, method: string) =>
    page.waitForResponse(
      (r) => r.url().includes("/divisions") && r.request().method() === method,
    );

  test("the create window of the tree", async ({ page }) => {
    await page.goto("/company");
    const area = page.getByTestId("company-modal-division-select-subject-area");
    const parent = page.getByTestId("company-modal-division-select-parent");
    await page.getByTestId(`company-division-${salesEuId}-actions`).click();
    await page.getByTestId(`company-division-${salesEuId}-btn-add-child`).click();
    // The parent's area, inherited from its own parent.
    await expect(area).toContainText("Sales");
    await pick(page, parent, "Legal branch");
    await expect(area).toContainText("Legal & compliance");
    // A parent with no area, and the top level, take back the form's value.
    await pick(page, parent, "Office branch");
    await expect(area).toContainText("None");
    await pick(page, parent, "— Sales branch EU");
    await expect(area).toContainText("Sales");
    await pick(page, parent, "None (top level)");
    await expect(area).toContainText("None");
    // A hand pick is not the form's to take back.
    await pick(page, area, "Finance & accounting");
    await pick(page, parent, "Office branch");
    await expect(area).toContainText("Finance & accounting");
    await page.getByTestId("company-modal-division-input-name").fill("New desk");
    const created = saved(page, "POST");
    await page.getByTestId("company-modal-division-btn-submit").click();
    const body = await (await created).json();
    expect(body.subject_area).toBe("finance");
    expect(body.parent_id).toBe(officeId);
  });

  test("the edit window of the tree", async ({ page }) => {
    await page.goto("/company");
    const area = page.getByTestId("company-modal-division-select-subject-area");
    const parent = page.getByTestId("company-modal-division-select-parent");
    await page.getByTestId(`company-division-${treeDeskId}-actions`).click();
    await page.getByTestId(`company-division-${treeDeskId}-btn-edit`).click();
    await expect(area).toContainText("Finance & accounting");
    await pick(page, parent, "— Sales branch EU");
    await expect(area).toContainText("Sales");
    // Back under the saved parent the saved area returns.
    await pick(page, parent, "Office branch");
    await expect(area).toContainText("Finance & accounting");
    // A hand pick outlives a parent without an area...
    await pick(page, area, "People (HR)");
    await pick(page, parent, "None (top level)");
    await expect(area).toContainText("People (HR)");
    // ...and a parent with one replaces it.
    await pick(page, parent, "Legal branch");
    await expect(area).toContainText("Legal & compliance");
    await pick(page, area, "People (HR)");
    await pick(page, parent, "None (top level)");
    await expect(area).toContainText("People (HR)");
    const updated = saved(page, "PUT");
    await page.getByTestId("company-modal-division-btn-submit").click();
    const body = await (await updated).json();
    expect(body.subject_area).toBe("hr");
    expect(body.parent_id).toBeNull();
  });

  test("the edit window of the division's card", async ({ page }) => {
    await page.goto(`/company/divisions/${cardDeskId}`);
    await page.getByTestId("division-detail-btn-edit").click();
    const area = page.getByTestId("division-detail-modal-edit-select-subject-area");
    const parent = page.getByTestId("division-detail-modal-edit-select-parent");
    // It inherits: no area of its own, and opening the window puts none in.
    await expect(area).toContainText("None");
    await pick(page, parent, "Legal branch");
    await expect(area).toContainText("Legal & compliance");
    // Back under the saved parent: no copy of that parent's area.
    await pick(page, parent, "Sales branch");
    await expect(area).toContainText("None");
    // A hand pick outlives a parent without an area...
    await pick(page, area, "Finance & accounting");
    await pick(page, parent, "Office branch");
    await expect(area).toContainText("Finance & accounting");
    // ...and a parent with one replaces it.
    await pick(page, parent, "Legal branch");
    await expect(area).toContainText("Legal & compliance");
    const moved = saved(page, "PUT");
    await page.getByTestId("division-detail-modal-edit-btn-submit").click();
    const body = await (await moved).json();
    expect(body.subject_area).toBe("legal");
    expect(body.parent_id).toBe(legalId);
  });
});

/**
 * HRP-622 — the admin-only controls on /company (tenant edit, import, the
 * per-division action menu) used to render for everyone; the form opened
 * and the save came back 403.
 */
test.describe("Company page permission gates (HRP-622)", () => {
  test("an employee sees the org chart without any action control", async ({
    page,
  }) => {
    const admin = await registerUser(page);
    const opts = { page, accessToken: admin.accessToken };
    const division = await createDivision(opts, `Gated ${Date.now()}`);
    const member = await provisionTenantMember(opts, {
      roleCode: "employee",
      divisionId: division.id,
      firstName: "Gated",
      lastName: "Employee",
    });

    await setAuthTokens(page, member.accessToken, member.refreshToken);
    await page.goto("/company");
    await expect(page.getByTestId("company-divisions-card")).toBeVisible({
      timeout: 15000,
    });

    await expect(page.getByTestId("company-btn-edit")).toHaveCount(0);
    await expect(page.getByTestId("company-btn-import")).toHaveCount(0);
    await expect(
      page.getByTestId(`company-division-${division.id}-actions`),
    ).toHaveCount(0);
    await expect(page.getByTestId("company-divisions-btn-add")).toHaveCount(0);
  });

  test("an admin keeps all of them", async ({ page }) => {
    const admin = await registerUser(page);
    const division = await createDivision(
      { page, accessToken: admin.accessToken },
      `Gated ${Date.now()}`,
    );

    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    await page.goto("/company");
    await expect(page.getByTestId("company-btn-edit")).toBeVisible({
      timeout: 15000,
    });
    await expect(page.getByTestId("company-btn-import")).toBeVisible();
    await expect(
      page.getByTestId(`company-division-${division.id}-actions`),
    ).toHaveCount(1);
  });
});
