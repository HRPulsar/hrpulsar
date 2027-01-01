import { expect, test } from "./fixtures";
import {
  apiSend,
  createDivision,
  createPosition,
  provisionTenantMember,
  registerUser,
  setAuthTokens,
  setDivisionManager,
} from "./helpers";

// HRP-1409: the employee of a new assessment and of a new development plan is
// found by typing, on the server.
const ANNA = "Anna-Konstantina-Alexandrina-Wilhelmina-Theodora";

test.describe("Employee combobox", () => {
  let creds: { accessToken: string; refreshToken: string };
  const ids: Record<string, string> = {};

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(90000);
    const page = await browser.newPage();
    creds = await registerUser(page);
    const opts = { page, accessToken: creds.accessToken };
    const division = await createDivision(opts, "Workshop");
    const position = await createPosition(opts, "Welder");
    for (const firstName of [ANNA, "Boris"]) {
      const member = await provisionTenantMember(opts, {
        roleCode: "employee",
        divisionId: division.id,
        positionId: firstName === "Boris" ? position.id : undefined,
        firstName,
        lastName: "Combo",
      });
      ids[firstName.split("-")[0]] = member.employeeId!;
    }
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, creds.accessToken, creds.refreshToken);
  });

  test("a new assessment finds its employee by name and by position", async ({ page }) => {
    const field = "assessments-modal-create-select-employee";
    await page.setViewportSize({ width: 375, height: 667 });
    await page.goto("/assessments");
    await page.getByTestId("assessments-btn-create").click();
    await page.getByTestId("assessments-modal-mode-btn-single").click();
    await page.getByTestId(field).click();
    // Opening puts the cursor in the search.
    await expect(page.getByTestId(`${field}-search`)).toBeFocused();
    await expect(page.getByTestId(`${field}-option-${ids.Boris}`)).toBeVisible();
    await page.keyboard.type("combo anna");
    await expect(page.getByTestId(`${field}-option-${ids.Boris}`)).toHaveCount(0);
    await expect(page.getByTestId(`${field}-option-${ids.Anna}`)).toBeVisible();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId(field)).toHaveText(`${ANNA} Combo`);
    const dialog = page.getByTestId("assessments-modal-create");
    expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
    await expect(page.getByTestId("assessments-modal-create-input-title")).toHaveValue(new RegExp(ANNA));

    await page.getByTestId(field).click();
    await page.getByTestId(`${field}-search`).fill("welder");
    await expect(page.getByTestId(`${field}-option-${ids.Anna}`)).toHaveCount(0);
    await page.getByTestId(`${field}-option-${ids.Boris}`).click();
    await expect(page.getByTestId("assessments-modal-create-input-title")).toHaveValue(/Boris Combo$/);
    await page.getByTestId("assessments-modal-create-btn-submit").click();
    await page.waitForURL(/\/assessments\/[0-9a-f-]{36}/);
    await expect(page.getByText("Boris Combo").first()).toBeVisible();
  });

  test("a new development plan finds its employee; Escape closes the list alone", async ({ page }) => {
    const field = "development-create-employee";
    await page.goto("/development");
    await page.getByTestId("development-btn-create").click();
    await page.getByTestId(field).click();
    await page.getByTestId(`${field}-search`).fill("nobody like that");
    await expect(page.getByText("No results")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId(`${field}-search`)).toHaveCount(0);
    await page.getByTestId(field).click();
    await expect(page.getByTestId(`${field}-search`)).toHaveValue("");
    await page.getByTestId(`${field}-search`).fill("boris");
    await page.getByTestId(`${field}-option-${ids.Boris}`).click();
    await expect(page.getByTestId(field)).toHaveText("Boris Combo");
  });

  test("deep links open for a manager whose employees section is closed", async ({ page }) => {
    const opts = { page, accessToken: creds.accessToken };
    const division = await createDivision(opts, "Closed records");
    const add = (roleCode: string, firstName: string) =>
      provisionTenantMember(opts, { roleCode, divisionId: division.id, firstName, lastName: "Closed" });
    const manager = await add("manager", "Mary");
    const report = await add("employee", "Rob");
    await setDivisionManager(opts, division.id, manager.employeeId!);
    // Everybody holds the employee role too, and the strongest level wins.
    await apiSend(opts, "put", "/settings/section-access", {
      sections: [{ code: "employees", levels: { manager: "none", employee: "none" } }],
    });
    await setAuthTokens(page, manager.accessToken, manager.refreshToken);
    const card = page.waitForResponse(
      (r) => r.request().method() === "GET" && r.url().endsWith(`/employees/${report.employeeId}`),
    );
    await page.goto(`/development?create=1&employee_id=${report.employeeId}`);
    expect((await card).status()).toBe(404);
    await expect(page.getByTestId("development-create-employee")).toHaveText("Rob Closed");
    await page.getByTestId("development-create-submit").click();
    await page.waitForURL(/\/development\/[0-9a-f-]{36}/);
    await page.goto(`/assessments?create=1&employee_id=${report.employeeId}`);
    await expect(page.getByTestId("assessments-modal-create-select-employee")).toHaveText("Rob Closed");
  });
});
