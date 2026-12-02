import { test, expect, type Page } from "./fixtures";
import { API_BASE, createEmployee, openCoverageStep, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-809 — a step names the people who do it (several since HRP-1197) and
 * the person who checks and signs it.
 *
 * A judgement step (P6) on a fresh tenant is a gap. Assigning someone with
 * no matching skills closes it: "Put people on their steps" empties, the
 * step's panel shows the person with "No matching skills", and the formal
 * step asks who answers for it until an accountable person is named.
 * Taking the executor off brings the gap back.
 */
const open = async (page: Page, key: string) =>
  page.getByTestId(`coverage-to-finish-${key}`).getAttribute("data-count");

test.describe("Coverage — step assignment", () => {
  test("assign executor and accountable, then unassign", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const employee = await createEmployee(
      { page, accessToken: admin.accessToken },
      admin.userId,
      "Credit controller",
    );

    const container = await (
      await page.request.post(`${API_BASE}/work/containers`, {
        headers,
        data: { type: "process", description: "E2E fixture", title: `Credit release ${Date.now()}` },
      })
    ).json();
    const step = await (
      await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
        headers,
        data: {
          title: "Decide on the credit hold",
          primitive_codes: ["P6"],
          responsibility: "formal",
        },
      })
    ).json();

    await page.goto(`/coverage/${container.id}`);
    const card = page.getByTestId(`coverage-match-row-${step.id}`);
    await expect(card).toHaveAttribute("data-verdict", "gap", { timeout: 10000 });
    await expect(card).toHaveAttribute("data-todo", "people checkers");
    // HRP-1206 / HRP-1280: the open work is counted before anything is opened.
    await expect(page.getByTestId("coverage-to-finish-people")).toHaveAttribute("data-count", "1");
    await expect(page.getByTestId("coverage-to-finish-checkers")).toHaveAttribute("data-count", "1");

    // The list's Next names the first open item in To finish's order - who
    // checks comes first - and comes back with it lit.
    await page.goto("/coverage");
    const next = page.getByTestId(`coverage-row-${container.id}-next`);
    await expect(next).toHaveAttribute("data-key", "checkers", { timeout: 10000 });
    await next.getByRole("link").click();
    await expect(page).toHaveURL(/focus=checkers/, { timeout: 15000 });
    await expect(page.getByTestId("coverage-to-finish-checkers")).toHaveAttribute("aria-pressed", "true", {
      timeout: 10000,
    });

    // The map opens the step's panel ...
    await openCoverageStep(page, step.id);
    await page.getByTestId("coverage-step-panel-close").click();
    await expect(page.getByTestId("coverage-step-panel")).toHaveCount(0);
    // ... and so does the table's one next action; the rest runs on the
    // table, whose rows carry the same lane, verdict and open items.
    await page.getByTestId("coverage-tab-table").click();
    await expect(page.getByTestId("coverage-process-table")).toBeVisible({ timeout: 10000 });
    const nextAction = page.getByTestId(`coverage-btn-next-${step.id}`);
    await expect(nextAction).toHaveAttribute("data-action", "assign_or_hire");
    await nextAction.click();
    await expect(page.getByTestId("coverage-step-panel")).toHaveAttribute("data-step", step.id);

    // The executor, from the step's panel.
    await page.getByTestId(`coverage-btn-assign-executor-${step.id}`).click();
    await expect(page.getByTestId("coverage-modal-assign")).toBeVisible();
    // HRP-1197: the people who do a step are picked together, then saved.
    await page.getByTestId(`coverage-modal-assign-option-${employee.id}`).click();
    await page.getByTestId("coverage-modal-assign-btn-save").click();
    await expect(page.getByTestId("coverage-modal-assign")).toBeHidden();
    await expect(card).toHaveAttribute("data-verdict", "human", { timeout: 10000 });
    await expect.poll(() => open(page, "people")).toBe("0");
    await expect(page.getByTestId(`coverage-executor-${step.id}`)).toBeVisible();
    await expect(page.getByTestId(`coverage-executor-unmatched-${step.id}`)).toBeVisible();
    await expect(page.getByTestId(`coverage-btn-hire-${step.id}`)).toHaveCount(0);

    // The accountable: asked for on a formal step until someone is named.
    await expect(card).toHaveAttribute("data-todo", "checkers");
    await expect(nextAction).toHaveAttribute("data-action", "name_owner");
    await expect(page.getByTestId(`coverage-accountable-${step.id}`)).toHaveCount(0);
    await page.getByTestId(`coverage-btn-assign-accountable-${step.id}`).click();
    await page.getByTestId(`coverage-modal-assign-option-${employee.id}`).click();
    await expect(page.getByTestId(`coverage-accountable-${step.id}`)).toBeVisible({ timeout: 10000 });
    await expect(card).toHaveAttribute("data-todo", "");
    await expect(nextAction).toHaveCount(0);
    await expect.poll(() => open(page, "checkers")).toBe("0");

    // Taking the executor off brings the gap back.
    await page.getByTestId(`coverage-btn-assign-executor-${step.id}`).click();
    await page.getByTestId("coverage-modal-assign-btn-clear").click();
    await expect(card).toHaveAttribute("data-verdict", "gap", { timeout: 10000 });
    await expect(page.getByTestId(`coverage-executor-${step.id}`)).toHaveCount(0);
    await expect(card).toHaveAttribute("data-todo", "people");
    await expect.poll(() => open(page, "people")).toBe("1");
  });
});
