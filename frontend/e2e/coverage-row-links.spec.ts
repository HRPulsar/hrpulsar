import { test, expect } from "./fixtures";
import {
  API_BASE,
  createDivision,
  createEmployee,
  openCoverageStep,
  provisionTenantMember,
  registerUser,
  setAuthTokens,
} from "./helpers";

/**
 * HRP-864 — what a step lets the reader follow (HRP-1280: from its panel).
 *
 * The AI role says what an agent of that role does; the executor's name
 * opens the employee card; a link with `?step=` opens the step's panel. A
 * colleague with the plain employee role, who sees the process because a
 * step names them as accountable, follows the same link and gets the card
 * the employee module gives them - not an error.
 */
test.describe("Coverage — row links", () => {
  test("agent type popover, step link, employee links", async ({ page, browser }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const controller = await createEmployee(
      { page, accessToken: admin.accessToken },
      admin.userId,
      "Credit controller",
    );
    // An invitation makes the employee row only when it carries a division.
    const division = await createDivision({ page, accessToken: admin.accessToken }, `Finance ${Date.now()}`);
    const colleague = await provisionTenantMember(
      { page, accessToken: admin.accessToken },
      { roleCode: "employee", divisionId: division.id, firstName: "Col", lastName: "League" },
    );
    expect(colleague.employeeId).toBeTruthy();

    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: { type: "process", description: "E2E fixture", title: `Invoice run ${Date.now()}` },
      })
    ).json();
    const step = async (data: Record<string, unknown>) =>
      (
        await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, { headers, data })
      ).json();
    const extract = await step({ title: "Extract the invoice data", primitive_codes: ["P1"] });
    const signed = await step({ title: "Release the payment", primitive_codes: ["P6"] });
    const assigned = await page.request.patch(`${API_BASE}/work/steps/${signed.id}`, {
      headers,
      data: { executor_employee_ids: [controller.id], accountable_employee_id: colleague.employeeId },
    });
    expect(assigned.ok()).toBeTruthy();

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });

    // (c) The AI role says what it does.
    await openCoverageStep(page, extract.id);
    await page.getByTestId(`coverage-pack-chip-${extract.id}`).click();
    await expect(page.getByTestId(`coverage-pack-chip-${extract.id}-popover`)).toContainText(
      "structured fields",
    );
    await page.keyboard.press("Escape");

    // (b) The open step is in the address: the link opens its panel.
    await openCoverageStep(page, signed.id);
    await expect(page).toHaveURL(new RegExp(`step=${signed.id}`));
    await page.reload();
    await expect(page.getByTestId("coverage-step-panel")).toHaveAttribute("data-step", signed.id, {
      timeout: 10000,
    });

    // (a) The executor's name opens the card - a link once the card check
    // answers (HRP-829 REDO), text until then.
    const executor = page.getByTestId(`coverage-link-executor-${signed.id}`);
    await expect(executor).toHaveAttribute("href", `/employees/${controller.id}`);
    await executor.click();
    await expect(page).toHaveURL(new RegExp(`/employees/${controller.id}$`), { timeout: 15000 });
    await expect(page.getByTestId("employee-name")).toBeVisible({ timeout: 10000 });

    // The same link for a colleague who may not read the HR record.
    const context = await browser.newContext();
    try {
      const reader = await context.newPage();
      await setAuthTokens(reader, colleague.accessToken, colleague.refreshToken);
      await reader.goto(`/coverage/${container.id}`);
      await expect(reader.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
      await openCoverageStep(reader, signed.id);
      await expect(reader.getByTestId(`coverage-link-accountable-${signed.id}`)).toHaveAttribute(
        "href",
        `/employees/${colleague.employeeId}`,
      );
      // A reader sees who is on the step, with nothing to change.
      await expect(reader.getByTestId(`coverage-btn-assign-executor-${signed.id}`)).toHaveCount(0);
      await expect(reader.getByTestId(`coverage-btn-assign-accountable-${signed.id}`)).toHaveCount(0);
      const readerExecutor = reader.getByTestId(`coverage-link-executor-${signed.id}`);
      await expect(readerExecutor).toHaveAttribute("href", `/employees/${controller.id}`);
      await readerExecutor.click();
      await expect(reader).toHaveURL(new RegExp(`/employees/${controller.id}$`), { timeout: 15000 });
      // The directory card (HRP-623): who the person is, nothing to edit.
      await expect(reader.getByTestId("employee-name")).toBeVisible({ timeout: 10000 });
      await expect(reader.getByTestId("employee-btn-edit")).toHaveCount(0);
    } finally {
      await context.close();
    }
  });
});
