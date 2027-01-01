import type { APIRequestContext } from "@playwright/test";
import { test, expect } from "./fixtures";
import { API_BASE, openCoverageStep, provisionTenantMember, registerUser, setAuthTokens } from "./helpers";

type Headers = Record<string, string>;

/** A process with one step a Drafting bot drafts and a person checks. */
async function draftingStep(request: APIRequestContext, headers: Headers, title: string) {
  const container = await (
    await request.post(`${API_BASE}/work/containers`, {
      headers,
      data: { type: "process", description: "E2E fixture", title: `${title} ${Date.now()}` },
    })
  ).json();
  const step = await (
    await request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
      headers,
      data: { title: "Draft the reply", primitive_codes: ["P1", "P5"], hours_per_run: 1, runs_per_year: 365 },
    })
  ).json();
  return { container, step };
}

/** Registers a bot of the Drafting role; returns its id. */
async function draftingBot(request: APIRequestContext, headers: Headers, name: string): Promise<string> {
  const packs: { id: string; code: string; tenant_id: string | null }[] = await (
    await request.get(`${API_BASE}/ai-workforce/packs`, { headers })
  ).json();
  const pack = packs.find((p) => p.code === "drafting" && p.tenant_id === null)!;
  const resp = await request.post(`${API_BASE}/ai-workforce/agents`, { headers, data: { name, pack_id: pack.id } });
  expect(resp.status()).toBe(201);
  return (await resp.json()).id;
}

/**
 * HRP-1291 — a bot of the step's AI role on one step. HRP-1325 — and only
 * the one the company put there: the role has one bot, Alpha, which the
 * panel offers ("Fits: …") until the editor puts it on the step; the editor
 * then adds Beta from the step bot's menu ("Add another bot…") - it is
 * registered under the role and put on this step - and takes it off again.
 */
test.describe("Coverage — the step's own bot", () => {
  test("put the bot that fits, add the role's second from the panel, then take it off", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const { container, step } = await draftingStep(page.request, headers, "Customer replies");
    const alpha = await draftingBot(page.request, headers, "Alpha writer");

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
    await openCoverageStep(page, step.id);
    const bot = page.getByTestId(`coverage-step-bot-${step.id}`);
    const fitting = page.getByTestId(`coverage-fitting-bots-${step.id}`);
    // Registered is not on the step: the bot that fits is offered.
    await expect(fitting).toContainText("Fits: Alpha writer");
    await expect(bot).toHaveCount(0);
    await page.getByTestId(`coverage-btn-put-bot-${step.id}-${alpha}`).click();
    await expect(bot).toContainText("Bot for this step: Alpha writer", { timeout: 10000 });
    await expect(fitting).toHaveCount(0);

    const change = page.getByTestId(`coverage-btn-change-bot-${step.id}`);
    await change.click();
    await expect(page.getByTestId(`coverage-btn-change-bot-${step.id}-option-${alpha}`)).toBeVisible();
    await page.getByTestId(`coverage-btn-change-bot-${step.id}-option-add`).click();
    const add = `coverage-btn-add-bot-${step.id}`;
    await expect(page.getByTestId(`${add}-input`)).toBeFocused();
    // Closed, it gives the keyboard back to the menu it was opened from.
    await page.keyboard.press("Escape");
    await expect(page.getByTestId(`${add}-dialog`)).toHaveCount(0);
    await expect(change).toBeFocused();
    await change.click();
    await page.getByTestId(`coverage-btn-change-bot-${step.id}-option-add`).click();
    await expect(page.getByTestId(`${add}-dialog`)).toBeVisible();
    await page.getByTestId(`${add}-input`).fill("Beta writer");
    await page.getByTestId(`${add}-save`).click();
    await expect(page.getByTestId(`${add}-dialog`)).toHaveCount(0);
    await expect(bot).toContainText("Bot for this step: Beta writer", { timeout: 10000 });
    const coverage = await (
      await page.request.get(`${API_BASE}/work/containers/${container.id}/coverage`, { headers })
    ).json();
    const beta = coverage.bots.find((b: { name: string }) => b.name === "Beta writer");
    expect(beta.pack_id).toBe(coverage.bots.find((b: { agent_id: string }) => b.agent_id === alpha).pack_id);
    const saved = await (await page.request.get(`${API_BASE}/work/containers/${container.id}/steps`, { headers })).json();
    expect(saved[0].manual_agent_id).toBe(beta.agent_id);

    await change.click();
    await expect(page.getByTestId(`coverage-btn-change-bot-${step.id}-option-${beta.agent_id}`)).toBeVisible();
    await page.getByTestId(`coverage-btn-change-bot-${step.id}-reset`).click();
    // Off the step: no bot again, both of the role offered.
    await expect(bot).toHaveCount(0, { timeout: 10000 });
    await expect(fitting).toContainText("Fits: Beta writer");
  });

  // HRP-1407: the process has more steps of the bot's role without a bot.
  test("put a bot on this step only, then name a new one for the rest of the role", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const { container, step: first } = await draftingStep(page.request, headers, "Letters to customers");
    const [second, third] = await Promise.all(
      ["Draft the reminder", "Draft the farewell"].map(async (title) =>
        (
          await page.request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
            headers,
            data: { title, primitive_codes: ["P1", "P5"], hours_per_run: 1, runs_per_year: 12 },
          })
        ).json(),
      ),
    );
    const alpha = await draftingBot(page.request, headers, "Alpha writer");
    const stored = async () => {
      const url = `${API_BASE}/work/containers/${container.id}/steps`;
      const steps: { id: string; manual_agent_id: string | null }[] = await (
        await page.request.get(url, { headers })
      ).json();
      return [first, second, third].map(({ id }) => steps.find((s) => s.id === id)!.manual_agent_id);
    };

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
    await openCoverageStep(page, first.id);
    const ask = page.getByTestId("coverage-bot-series-ask");
    await page.getByTestId(`coverage-btn-put-bot-${first.id}-${alpha}`).click();
    await expect(ask).toContainText("2 more steps without a bot");
    // The keyboard is on the question, not on the page under it.
    await expect(ask.getByRole("heading")).toBeFocused();
    // Closed: nothing done.
    await page.keyboard.press("Escape");
    await expect(ask).toHaveCount(0);
    // The keyboard is back on the button that opened it.
    await expect(page.getByTestId(`coverage-btn-put-bot-${first.id}-${alpha}`)).toBeFocused();
    expect(await stored()).toEqual([null, null, null]);

    await page.getByTestId(`coverage-btn-put-bot-${first.id}-${alpha}`).click();
    await page.getByTestId("coverage-bot-series-one").click();
    await expect(page.getByTestId(`coverage-step-bot-${first.id}`)).toContainText("Alpha writer", { timeout: 10000 });
    await expect(ask).toHaveCount(0);
    expect(await stored()).toEqual([alpha, null, null]);

    // A new bot for the second: asked before it is registered, and Alpha's
    // step is not among the others.
    await openCoverageStep(page, second.id);
    const use = `coverage-btn-use-agent-${second.id}`;
    await page.getByTestId(use).click();
    await expect(page.getByTestId(`${use}-input`)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId(use)).toBeFocused();
    await page.keyboard.press("Enter");
    await page.getByTestId(`${use}-input`).fill("Beta writer");
    await page.getByTestId(`${use}-save`).click();
    await expect(ask).toContainText("1 more step without a bot");
    // The form it was named in went away with its button; closed, the question
    // gives it back.
    await expect(ask.getByRole("heading")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId(`${use}-input`)).toBeFocused();
    await page.getByTestId(`${use}-save`).click();
    await page.getByTestId("coverage-bot-series-all").click();
    await expect(page.getByTestId(`coverage-step-bot-${second.id}`)).toContainText("Beta writer", { timeout: 10000 });
    await expect(page.getByTestId(`${use}-dialog`)).toHaveCount(0);
    const [one, two, three] = await stored();
    expect(one).toBe(alpha);
    expect(two).toBeTruthy();
    expect(two).not.toBe(alpha);
    expect(three).toBe(two);
  });
});

/**
 * HRP-1295 — a bot reports its runs. Who manages the bots connects run
 * reports: the key is shown once, in a window; with it the bot posts a run
 * to /api/v1/runs, and the panel, the map's card and the hours card show
 * it. A reader of the process reads the state and connects nothing.
 */
test.describe("Coverage — run reports", () => {
  test("connect, the key once, a report, then panel, card and header; a reader sees no Connect", async ({
    page,
    browser,
  }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const headers = { Authorization: `Bearer ${admin.accessToken}` };
    const { container, step } = await draftingStep(page.request, headers, "Support replies");
    const writer = await draftingBot(page.request, headers, "Reply writer");
    // HRP-1325: the bot reports for the step the company put it on.
    const put = await page.request.patch(`${API_BASE}/work/steps/${step.id}`, {
      headers,
      data: { manual_agent_id: writer },
    });
    expect(put.ok()).toBeTruthy();

    await page.goto(`/coverage/${container.id}`);
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId("coverage-hours-fact")).toHaveCount(0);
    // The bot stands and has reported nothing: its instruction is asked for.
    const instructions = page.getByTestId("coverage-to-finish-instructions");
    await expect(instructions).toHaveAttribute("data-count", "1");
    await expect(page.getByTestId("coverage-to-finish-create-all")).toBeVisible();
    await openCoverageStep(page, step.id);
    const status = page.getByTestId(`coverage-runs-status-${step.id}`);
    await expect(status).toHaveText("Not connected");

    // The key, once.
    await page.getByTestId(`coverage-btn-runs-connect-${step.id}`).click();
    const dialog = page.getByTestId("coverage-runs-key-dialog");
    await expect(dialog).toContainText("cannot be shown again");
    const key = (await page.getByTestId("coverage-runs-key").textContent())!;
    expect(key).toMatch(/^hrpr_/);
    await expect(page.getByTestId("coverage-runs-key-example")).toContainText(step.id);
    await expect(page.getByTestId("coverage-runs-key-example")).not.toContainText(key);
    await page.getByTestId("coverage-runs-key-done").click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByText(key)).toHaveCount(0);
    await expect(status).toHaveText("Waiting for the first report", { timeout: 10000 });
    await expect(page.getByTestId(`coverage-btn-runs-connect-${step.id}`)).toHaveCount(0);
    await expect(page.getByTestId(`coverage-btn-runs-rotate-${step.id}`)).toBeVisible();

    // The bot reports with the key alone - no session, no other header.
    const report = await page.request.post(`${API_BASE}/v1/runs`, {
      headers: { "X-API-Key": key },
      data: { runs: [{ step_id: step.id, status: "handed_over", count: 3, ref: "e2e-run-1" }] },
    });
    expect(report.status()).toBe(200);
    expect(await report.json()).toEqual({ accepted: 1, duplicates: 0 });

    await page.reload();
    await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId("coverage-hours-fact")).toContainText("Last 30 days:");
    await expect(page.getByTestId("coverage-hours-fact")).toContainText("1 of 1 step reporting");
    // HRP-1293 (QA 14.12): the card keeps who drafts the step on its first
    // line; the checker nobody named yet is the second line's to say.
    await expect(page.getByTestId(`coverage-match-row-${step.id}`)).toContainText("Your bot: Reply writer");
    await expect(page.getByTestId(`coverage-step-second-${step.id}`)).toHaveText(
      "Checker not set · 3 runs in 30 days",
    );
    // HRP-1323: the bot works already - no instruction is asked of its step.
    await expect(instructions).toHaveAttribute("data-count", "0");
    await expect(page.getByTestId("coverage-to-finish-create-all")).toHaveCount(0);
    await openCoverageStep(page, step.id);
    await expect(status).toContainText("3 runs in 30 days · plan ≈ 30 · last");
    await expect(page.getByTestId(`coverage-skill-status-${step.id}`)).toHaveText(
      "Optional: your bot already reports its runs",
    );

    // A reader of the process: the state, nothing to press.
    const access = await page.request.put(`${API_BASE}/work/containers/${container.id}/access`, {
      headers,
      data: { visibility: "company", rules: [] },
    });
    expect(access.ok()).toBeTruthy();
    const readerTokens = await provisionTenantMember(
      { page, accessToken: admin.accessToken },
      { roleCode: "employee", firstName: "Rea", lastName: "Der" },
    );
    const readerContext = await browser.newContext();
    try {
      const reader = await readerContext.newPage();
      await setAuthTokens(reader, readerTokens.accessToken, readerTokens.refreshToken);
      await reader.goto(`/coverage/${container.id}`);
      await expect(reader.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
      await openCoverageStep(reader, step.id);
      await expect(reader.getByTestId(`coverage-runs-status-${step.id}`)).toContainText("3 runs in 30 days");
      await expect(reader.getByTestId(`coverage-btn-runs-connect-${step.id}`)).toHaveCount(0);
      await expect(reader.getByTestId(`coverage-btn-runs-rotate-${step.id}`)).toHaveCount(0);
      await expect(reader.getByTestId(`coverage-btn-runs-revoke-${step.id}`)).toHaveCount(0);
      await expect(reader.getByTestId(`coverage-btn-change-bot-${step.id}`)).toHaveCount(0);
    } finally {
      await readerContext.close();
    }
  });
});
