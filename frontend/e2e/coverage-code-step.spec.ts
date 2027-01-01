import { test, expect } from "./fixtures";
import { API_BASE, openCoverageStep, registerUser, setAuthTokens } from "./helpers";

/**
 * HRP-1324 - a step done by code: a bot registered under the category Code
 * stands on the step. The step's panel shows the role and the code's name -
 * the bot's as the field's hint; a name typed and saved by Enter is the
 * card's on the map; "Not done by code" makes it an AI step again.
 */
test("a step a code bot does: role, the code's name, Not done by code", async ({ page }) => {
  const admin = await registerUser(page);
  await setAuthTokens(page, admin.accessToken, admin.refreshToken);
  const headers = { Authorization: `Bearer ${admin.accessToken}` };
  const request = page.request;

  const container = await (
    await request.post(`${API_BASE}/work/containers`, {
      headers,
      data: { type: "process", description: "E2E fixture", title: `Monthly export ${Date.now()}` },
    })
  ).json();
  const step = await (
    await request.post(`${API_BASE}/work/containers/${container.id}/steps`, {
      headers,
      data: { title: "Export the figures", primitive_codes: ["P1", "P5"], hours_per_run: 1, runs_per_year: 12 },
    })
  ).json();
  const packs: { id: string; code: string; tenant_id: string | null }[] = await (
    await request.get(`${API_BASE}/ai-workforce/packs`, { headers })
  ).json();
  const pack = packs.find((p) => p.code === "drafting" && p.tenant_id === null)!;
  const created = await request.post(`${API_BASE}/ai-workforce/agents`, {
    headers,
    data: { name: "export.py", category: "code", pack_id: pack.id },
  });
  expect(created.status()).toBe(201);
  const bot = (await created.json()).id;
  const put = await request.patch(`${API_BASE}/work/steps/${step.id}`, { headers, data: { manual_agent_id: bot } });
  expect(put.ok(), `PATCH step: ${put.status()}`).toBeTruthy();

  await page.goto(`/coverage/${container.id}`);
  await expect(page.getByTestId("coverage-map")).toBeVisible({ timeout: 10000 });
  await openCoverageStep(page, step.id);

  // The role, and the code's name field with the code bot as its hint; no
  // bot to pick, no bot instruction.
  await expect(page.getByTestId(`coverage-pack-chip-${step.id}`)).toBeVisible();
  const field = page.getByTestId(`coverage-code-name-${step.id}`);
  await expect(field).toHaveValue("");
  await expect(field).toHaveAttribute("placeholder", "export.py");
  await expect(page.getByTestId(`coverage-step-bot-${step.id}`)).toHaveCount(0);
  await expect(page.getByTestId(`coverage-btn-get-skill-${step.id}`)).toHaveCount(0);

  // A name typed and saved by Enter is the card's on the map.
  await field.fill("Python");
  await field.press("Enter");
  await expect(page.getByTestId(`coverage-match-row-${step.id}`).first()).toContainText("Python", { timeout: 10000 });
  await expect(field).toHaveValue("Python");

  // "Not done by code": an AI step again - the instruction is asked for, the
  // code's name field and the name are gone, the bot is offered back.
  // Pressed with another name typed and not left: the first press counts, and
  // that name is not saved - paid for - on the way (HRP-1417).
  const patches: unknown[] = [];
  page.on("request", (r) => {
    if (r.method() === "PATCH" && r.url().endsWith(`/work/steps/${step.id}`)) patches.push(r.postDataJSON());
  });
  await field.fill("Go");
  await page.getByTestId(`coverage-btn-not-code-${step.id}`).click();
  await expect(page.getByTestId(`coverage-btn-get-skill-${step.id}`)).toBeVisible({ timeout: 10000 });
  await expect(page.getByTestId(`coverage-code-name-${step.id}`)).toHaveCount(0);
  expect(patches).toEqual([{ by_code: false, code_name: null, manual_agent_id: null }]);
  await expect(page.getByTestId(`coverage-match-row-${step.id}`).first()).not.toContainText("Python");
  await expect(page.getByTestId(`coverage-btn-put-bot-${step.id}-${bot}`)).toBeVisible();
});
