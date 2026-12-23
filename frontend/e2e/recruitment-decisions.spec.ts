/**
 * HRP-1322 — vacancy first, then the decision.
 *
 * The path of the ticket, one test a step so a failure early on does not
 * hide the rest: the vacancy list (open before drafts, a draft says what
 * blocks it) → a vacancy opens on its people and the queue status follows
 * the resume → the manager's score is a dialog and Pipeline shows the same
 * status → the search finds a vacancy and a resume fragment → the resume is
 * a page, with the same status and the short actions on its right → Back
 * returns to the vacancy in the view that was left.
 *
 * Each test sets up its own workspace through the API.
 *
 * Requires E2E_MODE=true on the backend (registerUser and the
 * ``_test/seed-verdict`` shortcut for the AI score).
 */
import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures";
import { API_BASE, registerUser, setAuthTokens, uniqueEmail } from "./helpers";

/** A workspace with a draft nobody touched and a role with one candidate:
 * the first candidate opens it (HRP-427), so the role is the open one. */
async function setUp(page: Page) {
  const admin = await registerUser(page);
  const headers = { Authorization: `Bearer ${admin.accessToken}` };
  const stamp = Date.now();

  async function call(method: "post" | "patch", path: string, data: unknown) {
    const resp = await page.request[method](`${API_BASE}${path}`, { headers, data });
    expect(resp.ok(), `${path}: ${await resp.text()}`).toBeTruthy();
    return resp.json();
  }

  const role = await call("post", "/recruitment/vacancies", {
    title: `Path role ${stamp}`,
  });
  const draft = await call("post", "/recruitment/vacancies", {
    title: `Path draft ${stamp}`,
  });
  const added = await call("post", `/recruitment/vacancies/${role.id}/candidates`, {
    full_name: "Queue Alpha",
    email: uniqueEmail(),
  });
  const candidateId: string = added.id;
  const cvId: string = added.candidate_vacancy_id;

  await setAuthTokens(page, admin.accessToken, admin.refreshToken);

  return {
    stamp,
    role,
    draft,
    candidateId,
    cvId,
    /** A resume typed in and an AI score of 0.5 (mid-scale) arrive. */
    async giveResumeAndAiScore() {
      await call("patch", `/recruitment/candidates/${candidateId}`, {
        parsed_resume_jsonb: {
          summary: "Backend engineer, author of a Kubernetes operator.",
          experience: [{ position: "Backend engineer", company: "Acme" }],
        },
      });
      await call("post", "/recruitment/_test/seed-verdict", {
        candidate_vacancy_id: cvId,
        ai_verdict: "needs_check",
        ai_readiness: "resume_only",
        ai_score: 0.5,
      });
    },
    /** The manager's score, saved the way the dialog saves it. */
    async scoreAs(score: number) {
      await call("patch", `/recruitment/candidate-vacancies/${cvId}`, {
        manager_score: score,
      });
    },
  };
}

test.describe("Recruitment: vacancy first, then the decision (HRP-1322)", () => {
  test("the list puts open vacancies first and says what keeps a draft out", async ({
    page,
  }) => {
    const { role, draft } = await setUp(page);
    await page.goto("/recruitment/requisitions");
    const roleRow = page.getByTestId(`vacancy-list-row-${role.id}`);
    await expect(roleRow).toBeVisible({ timeout: 15000 });
    await expect(page.getByTestId(`vacancy-list-row-${draft.id}`)).toBeVisible();
    const order = await page
      .locator('tr[data-testid^="vacancy-list-row-"]')
      .evaluateAll((rows) => rows.map((r) => r.getAttribute("data-testid")));
    expect(order.indexOf(`vacancy-list-row-${role.id}`)).toBeLessThan(
      order.indexOf(`vacancy-list-row-${draft.id}`),
    );
    await expect(
      page.getByTestId(`vacancy-list-row-${draft.id}-blocker`),
    ).toHaveAttribute("data-blocker", "no_competences");

    // A vacancy opens on its people.
    await page.getByTestId(`recruitment-vacancy-row-${role.id}-title`).click();
    await expect(page).toHaveURL(
      new RegExp(`/recruitment/requisitions/${role.id}(\\?.*)?$`),
    );
    await expect(page.getByTestId("vacancy-candidates-table")).toBeVisible({
      timeout: 15000,
    });
  });

  test("an old or odd tab link still lands on a tab of the vacancy", async ({
    page,
  }) => {
    const { role } = await setUp(page);
    // Not a tab, and no key of the legacy map either.
    await page.goto(`/recruitment/requisitions/${role.id}?tab=constructor`);
    await expect(page.getByTestId("vacancy-candidates-table")).toBeVisible({
      timeout: 15000,
    });
    await expect(page.getByTestId("recruitment-vacancy-detail")).toBeVisible();
    // A bookmark from before the tabs: the competences, on Overview.
    await page.goto(`/recruitment/requisitions/${role.id}#competences`);
    await expect(page.getByTestId("vacancy-section-competences")).toBeVisible({
      timeout: 15000,
    });
    await expect(page).toHaveURL(/\?tab=overview#competences$/);
  });

  test("the queue status follows the resume", async ({ page }) => {
    const { role, cvId, giveResumeAndAiScore } = await setUp(page);
    await page.goto(`/recruitment/requisitions/${role.id}`);
    const status = page.getByTestId(`vacancy-candidates-row-${cvId}-status`);
    await expect(status).toHaveAttribute("data-status", "needs_evidence", {
      timeout: 15000,
    });
    // HRP-1331: the table's Candidate column is the name and the chip only;
    // on a desktop the board card names what is missing.
    await page.getByTestId("vacancy-candidates-view-pipeline").click();
    const missing = page.getByTestId(`kanban-card-${cvId}-missing`);
    await expect(missing).toBeVisible({ timeout: 15000 });
    await expect(missing).toHaveAttribute("data-missing", "resume");
    // The view is remembered: back to Decisions before the reload.
    await page.getByTestId("vacancy-candidates-view-decisions").click();

    await giveResumeAndAiScore();
    await page.reload();
    await expect(status).toHaveAttribute("data-status", "needs_decision", {
      timeout: 15000,
    });
  });

  test("the manager's score is a dialog, and Pipeline shows the same status", async ({
    page,
  }) => {
    const { role, cvId, giveResumeAndAiScore } = await setUp(page);
    await giveResumeAndAiScore();
    await page.goto(`/recruitment/requisitions/${role.id}`);
    const status = page.getByTestId(`vacancy-candidates-row-${cvId}-status`);
    await expect(status).toHaveAttribute("data-status", "needs_decision", {
      timeout: 15000,
    });

    await page.getByTestId(`vacancy-candidates-row-${cvId}-score-btn`).click();
    await expect(page.getByTestId("manager-score-dialog")).toBeVisible();
    await page.getByTestId("manager-score-dialog-input").fill("4");
    await page.getByTestId("manager-score-dialog-save").click();
    await expect(page.getByTestId("manager-score-dialog")).toBeHidden();
    // 0.5 from the AI sits in the middle of the scale, a 4 at its top.
    await expect(status).toHaveAttribute("data-status", "scores_diverge");

    await page.getByTestId("vacancy-candidates-view-pipeline").click();
    await expect(page.getByTestId("recruitment-kanban")).toBeVisible();
    await expect(page.getByTestId(`kanban-card-${cvId}-status`)).toHaveAttribute(
      "data-status",
      "scores_diverge",
    );
  });

  test("the search finds a vacancy and a resume fragment", async ({ page }) => {
    const { stamp, role, draft, candidateId, giveResumeAndAiScore } =
      await setUp(page);
    await giveResumeAndAiScore();
    await page.goto("/recruitment/requisitions");
    const search = page.getByTestId("recruitment-search-input");
    await expect(search).toBeVisible({ timeout: 15000 });
    await search.fill(`path draft ${stamp}`);
    await expect(
      page.getByTestId(`recruitment-search-vacancy-${draft.id}`),
    ).toBeVisible({ timeout: 10000 });
    await search.fill("kubernetes");
    const snippet = page.getByTestId(
      `recruitment-search-person-${candidateId}-snippet`,
    );
    await expect(snippet).toContainText("Kubernetes operator", { timeout: 10000 });

    // Escape puts the results away and keeps the query.
    await search.press("Escape");
    await expect(page.getByTestId("recruitment-search-results")).toBeHidden();
    await expect(search).toHaveValue("kubernetes");

    // A person opens as their page, in the vacancy of the match - a real
    // click, through the mousedown and blur the results listen to.
    await search.fill("kubernetes operator");
    const person = page
      .getByTestId(`recruitment-search-person-${candidateId}`)
      .getByRole("link");
    await expect(person).toBeVisible({ timeout: 10000 });
    await person.click();
    await expect(page).toHaveURL(
      new RegExp(`/recruitment/candidates/${candidateId}\\?vacancyId=${role.id}`),
      { timeout: 15000 },
    );
  });

  test("the resume is a page with the queue's status and actions; Back returns to the view", async ({
    page,
  }) => {
    const { role, candidateId, cvId, giveResumeAndAiScore, scoreAs } =
      await setUp(page);
    await giveResumeAndAiScore();
    await scoreAs(4);
    await page.goto(`/recruitment/requisitions/${role.id}`);
    await page.getByTestId("vacancy-candidates-view-pipeline").click();
    const card = page.getByTestId(`kanban-card-${cvId}-status`);
    await expect(card).toHaveAttribute("data-status", "scores_diverge", {
      timeout: 15000,
    });

    // The stage select spans the card; nothing stands beside it.
    const selectBox = await page
      .getByTestId(`kanban-card-${cvId}-stage-select`)
      .boundingBox();
    const cardBox = await page.getByTestId(`kanban-card-${cvId}`).boundingBox();
    expect(selectBox!.width).toBeGreaterThan(cardBox!.width - 40);

    // The name on a card is the candidate page, not a dialog.
    await page.getByTestId(`kanban-card-${cvId}-open`).click();
    await expect(page).toHaveURL(
      new RegExp(`/recruitment/candidates/${candidateId}\\?vacancyId=${role.id}$`),
    );
    await expect(page.getByTestId("candidate-card-section-resume")).toBeVisible({
      timeout: 15000,
    });
    const railStatus = page.getByTestId("candidate-decision-rail-status");
    await expect(railStatus).toHaveAttribute("data-status", "scores_diverge");

    // Reject from the rail: confirmed, then the same card says so.
    await page.getByTestId("candidate-decision-rail-reject-btn").click();
    await page.getByTestId("vacancy-stage-terminal-confirm-modal-confirm").click();
    await expect(railStatus).toHaveAttribute("data-status", "rejected");

    // Back: the vacancy, in the view that was left.
    await page.getByTestId("candidate-card-back").click();
    await expect(page).toHaveURL(
      new RegExp(`/recruitment/requisitions/${role.id}(\\?.*)?$`),
    );
    await expect(page.getByTestId("recruitment-kanban")).toBeVisible({
      timeout: 15000,
    });
    await expect(card).toHaveAttribute("data-status", "rejected");
    // The board opens at its first column with someone in it - Rejected, far
    // to the right - and a status filter brings it there again.
    const board = page.getByTestId("recruitment-kanban");
    await expect.poll(() => board.evaluate((e) => e.scrollLeft)).toBeGreaterThan(0);
    await board.evaluate((e) => e.scrollTo({ left: 0, behavior: "instant" }));
    // The glide's end is the board's `scrollend`, armed before the click -
    // not a position, so no column width matters. Once it has ended, the
    // repeat click below is the only thing that can move the board after
    // the next reset.
    type Gliding = HTMLElement & { glided?: Promise<void> };
    await board.evaluate((e) => {
      (e as Gliding).glided = new Promise((done) =>
        e.addEventListener("scrollend", () => done(), { once: true }),
      );
    });
    await page.getByTestId("vacancy-candidates-status-filter-closed").click();
    await board.evaluate((e) => (e as Gliding).glided);
    expect(await board.evaluate((e) => e.scrollLeft)).toBeGreaterThan(0);
    // QA's case: the filter already on, clicked again, brings it back too.
    await board.evaluate((e) => e.scrollTo({ left: 0, behavior: "instant" }));
    await page.getByTestId("vacancy-candidates-status-filter-closed").click();
    await expect.poll(() => board.evaluate((e) => e.scrollLeft)).toBeGreaterThan(0);
    await page.getByTestId("vacancy-candidates-view-decisions").click();
    await expect(
      page.getByTestId(`vacancy-candidates-row-${cvId}-status`),
    ).toHaveAttribute("data-status", "rejected");
  });
});
