import { expect, test } from "./fixtures";
import {
  createAssessment,
  createDivision,
  createExam,
  createPosition,
  provisionTenantMember,
  registerUser,
  setAuthTokens,
} from "./helpers";

// HRP-1409: one employee list - search, filters, select-all - behind the mass
// assessment, "Add participant" on a 360 and a test's assignment.
const LONG = "Department of Interregional Coordination and Long-Term Partner Programmes";

test.describe("Employee multi picker", () => {
  let creds: { accessToken: string; refreshToken: string };
  let assessmentId: string;
  let examId: string;
  const ids: Record<string, string> = {};

  test.beforeAll(async ({ browser }) => {
    test.setTimeout(90000);
    const page = await browser.newPage();
    creds = await registerUser(page);
    const opts = { page, accessToken: creds.accessToken };
    const division = await createDivision(opts, LONG);
    const position = await createPosition(opts, `Leading ${LONG} Specialist`);
    for (const firstName of ["Anna", "Boris", "Clara"]) {
      const member = await provisionTenantMember(opts, {
        roleCode: "employee",
        divisionId: division.id,
        positionId: firstName === "Clara" ? undefined : position.id,
        firstName,
        lastName: "Picker",
      });
      ids[firstName] = member.employeeId!;
    }
    assessmentId = (await createAssessment(opts, ids.Anna, "Picker 360", "360")).id;
    examId = (await createExam(opts, "Picker exam")).id;
    await page.close();
  });

  test.beforeEach(async ({ page }) => {
    await setAuthTokens(page, creds.accessToken, creds.refreshToken);
  });

  for (const width of [375, 1280]) {
    test(`mass assessment step 2 fits ${width}px and searches`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.goto("/assessments");
      await page.getByTestId("assessments-btn-create").click();
      await page.getByTestId("assessments-modal-mode-btn-mass").click();
      await page.getByTestId("assessments-mass-input-title").fill("Mass");
      await page.getByTestId("assessments-mass-btn-next-1").click();
      await expect(page.getByTestId(`assessments-mass-row-${ids.Anna}`)).toBeVisible();

      await page.getByTestId("assessments-mass-select-division").click();
      await page.getByRole("option", { name: LONG }).click();
      await page.getByTestId("assessments-mass-select-position").click();
      await page.getByRole("option", { name: LONG }).click();
      await expect(page.getByTestId(`assessments-mass-row-${ids.Clara}`)).toHaveCount(0);
      const dialog = page.getByTestId("assessments-modal-mass-create");
      expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);

      await page.getByTestId("assessments-mass-input-search").fill("boris");
      await page.getByTestId("assessments-mass-checkbox-select-all").click();
      await expect(page.getByTestId("assessments-mass-selected-count")).toHaveText("1 selected");
      await page.getByTestId("assessments-mass-input-search").fill("interregional");
      await expect(page.getByTestId(`assessments-mass-row-${ids.Anna}`)).toBeVisible();
      await expect(page.getByTestId(`assessments-mass-row-${ids.Boris}`)).toBeChecked();
    });
  }

  test("a click on a name leaves the window where it was scrolled to", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 420 });
    await page.goto("/assessments");
    await page.getByTestId("assessments-btn-create").click();
    await page.getByTestId("assessments-modal-mode-btn-mass").click();
    await page.getByTestId("assessments-mass-input-title").fill("Mass");
    await page.getByTestId("assessments-mass-btn-next-1").click();
    const dialog = page.getByTestId("assessments-modal-mass-create");
    const name = dialog.getByText("Clara Picker");
    await name.scrollIntoViewIfNeeded();
    const before = await dialog.evaluate((el) => el.scrollTop);
    expect(before).toBeGreaterThan(0);
    await name.click();
    await expect(page.getByTestId(`assessments-mass-row-${ids.Clara}`)).toBeFocused();
    await expect(page.getByTestId(`assessments-mass-row-${ids.Clara}`)).toBeChecked();
    expect(await dialog.evaluate((el) => el.scrollTop)).toBe(before);
  });

  test("adds two participants to a 360 at once", async ({ page }) => {
    await page.goto(`/assessments/${assessmentId}`);
    await page.getByTestId("assessment-participants-btn-add").click();
    // The assessee is not on offer.
    await expect(page.getByTestId(`assessment-participant-row-${ids.Boris}`)).toBeVisible();
    await expect(page.getByTestId(`assessment-participant-row-${ids.Anna}`)).toHaveCount(0);
    await expect(page.getByTestId("assessment-participant-btn-submit")).toBeDisabled();
    // The whole row picks, and reads out who it is, not the name alone.
    const list = page.getByTestId("assessment-participant-select-employee");
    await list.getByText("Boris Picker").click();
    const boris = page.getByTestId(`assessment-participant-row-${ids.Boris}`);
    await expect(boris).toBeChecked();
    await expect(boris).toHaveAccessibleName(new RegExp(`^Boris Picker.*${LONG}`));
    await page.getByTestId("assessment-participant-input-search").fill("picker clara");
    await page.getByTestId(`assessment-participant-row-${ids.Clara}`).click();
    // One Tab from the list to what follows it, however many rows there are.
    await page.keyboard.press("Tab");
    await expect(page.getByTestId("assessment-participant-select-role")).toBeFocused();
    await expect(page.getByTestId("assessment-participant-btn-submit")).toHaveText("Add (2)");
    await page.getByTestId("assessment-participant-btn-submit").click();
    await expect(page.getByText("Added 2 of 2")).toBeVisible();
    await expect(page.getByTestId("assessment-participant-btn-submit")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Boris Picker" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Clara Picker" })).toBeVisible();
  });

  test("the test's assignment searches by position", async ({ page }) => {
    await page.goto(`/exams/${examId}`);
    await page.getByRole("button", { name: "Assign employees" }).click();
    await page.getByPlaceholder("Search by name, email, position, division...").fill("leading");
    await expect(page.getByTestId(`exam-assign-row-${ids.Boris}`)).toBeVisible();
    await expect(page.getByTestId(`exam-assign-row-${ids.Clara}`)).toHaveCount(0);
    await page.getByTestId("exam-assign-checkbox-select-all").click();
    await page.getByRole("button", { name: "Assign", exact: true }).click();
    await page.getByRole("button", { name: "Assign employees" }).click();
    await expect(page.getByTestId("exam-assign-select-employee")).toContainText("already assigned");
  });
});
