import { readFile } from "node:fs/promises";

import type { Page } from "@playwright/test";

import { test, expect } from "./fixtures";
import { API_BASE, apiSend, provisionTenantMember, registerUser, setAuthTokens } from "./helpers";

/** Uploads a skill as `token`'s user; `text` is what stands below the title. */
async function uploadSkill(page: Page, token: string, name: string, text = ""): Promise<string> {
  const res = await page.request.post(`${API_BASE}/bot-skills/upload`, {
    headers: { Authorization: `Bearer ${token}` },
    multipart: {
      file: {
        name: "SKILL.md",
        mimeType: "text/markdown",
        buffer: Buffer.from(`---\nname: ${name}\n---\n# ${name}\n\n${text}\n`),
      },
    },
  });
  if (!res.ok()) throw new Error(`upload failed: ${await res.text()}`);
  return (await res.json()).id;
}

/**
 * HRP-1361 - the skill library: a fresh company has none, an uploaded
 * SKILL.md becomes a row and its page, a second upload is the next version,
 * and the search is the server's.
 */
test.describe("Bot skills", () => {
  test("empty library → upload → skill page → row → search", async ({ page }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const file = (body: string) => ({
      name: "SKILL.md",
      mimeType: "text/markdown",
      buffer: Buffer.from(body),
    });

    await page.goto("/bot-skills");
    await expect(page.getByTestId("bot-skills-empty")).toBeVisible({ timeout: 15000 });
    await expect(page.getByTestId("bot-skills-empty-link-coverage")).toBeVisible();

    // A file without a name is refused, and the dialog stays.
    await page.getByTestId("bot-skills-btn-upload").click();
    await page.getByTestId("bot-skills-upload-input").setInputFiles(file("# No name\n"));
    await page.getByTestId("bot-skills-upload-btn-submit").click();
    await expect(page.getByTestId("bot-skills-upload-error")).toBeVisible({ timeout: 10000 });

    const skill = "---\nname: weekly-digest\n---\n# Weekly digest\n\nCollect the numbers.\n";
    await page.getByTestId("bot-skills-upload-input").setInputFiles(file(skill));
    await page.getByTestId("bot-skills-upload-btn-submit").click();
    await expect(page).toHaveURL(/\/bot-skills\/[0-9a-f-]+$/, { timeout: 10000 });
    const id = page.url().split("/").pop()!;

    await page.goto("/bot-skills");
    const row = page.getByTestId(`bot-skills-row-${id}`);
    await expect(row).toContainText("Weekly digest", { timeout: 15000 });
    await expect(row).toContainText("weekly-digest");
    await expect(page.getByTestId(`bot-skills-row-${id}-process`)).toHaveText("—");

    const download = page.waitForEvent("download");
    await page.getByTestId(`bot-skills-row-${id}-btn-download`).click();
    expect((await download).suggestedFilename()).toBe("SKILL.md");

    // The same name again is the next version of the same skill.
    await page.getByTestId("bot-skills-btn-upload").click();
    await page.getByTestId("bot-skills-upload-input").setInputFiles(file(`${skill}And send them.\n`));
    await page.getByTestId("bot-skills-upload-btn-submit").click();
    await expect(page).toHaveURL(new RegExp(`/bot-skills/${id}$`), { timeout: 10000 });

    await page.goto("/bot-skills");
    await expect(row.locator("td").nth(3)).toHaveText("2", { timeout: 15000 });
    await page.getByTestId("bot-skills-input-search").fill("no such skill");
    await expect(page.getByTestId("bot-skills-empty-filtered")).toBeVisible({ timeout: 10000 });
    await page.getByTestId("bot-skills-btn-clear-filters").click();
    await expect(row).toBeVisible({ timeout: 10000 });
    await page.getByTestId("bot-skills-select-source").click();
    await page.getByTestId("bot-skills-select-source-coverage").click();
    await expect(page.getByTestId("bot-skills-empty-filtered")).toBeVisible({ timeout: 10000 });
    await page.getByTestId("bot-skills-btn-clear-filters").click();

    // The whole row opens the skill, not only its title.
    await row.locator("td").nth(4).click();
    await expect(page).toHaveURL(new RegExp(`/bot-skills/${id}$`), { timeout: 10000 });
  });

  test("skill page: an edit is version 2, version 1 opens, downloads and comes back", async ({
    page,
  }) => {
    const admin = await registerUser(page);
    await setAuthTokens(page, admin.accessToken, admin.refreshToken);
    const id = await uploadSkill(page, admin.accessToken, "weekly-digest", "Collect the numbers.");
    const text = page.getByTestId("bot-skill-preview");
    const opened = page.getByTestId("bot-skill-opened");

    await page.goto(`/bot-skills/${id}`);
    await expect(text).toContainText("Collect the numbers.", { timeout: 15000 });
    await page.getByTestId("bot-skill-btn-edit").click();
    const input = page.getByTestId("bot-skill-edit-input");

    // Another name is refused beside the field, and the text stays.
    await input.fill("---\nname: another\n---\n# Weekly digest\n\nSend them on Monday.\n");
    await page.getByTestId("bot-skill-edit-btn-save").click();
    await expect(page.getByTestId("bot-skill-edit-error")).toBeVisible({ timeout: 10000 });
    await expect(input).toHaveValue(/Send them on Monday/);
    await input.fill("---\nname: weekly-digest\n---\n# Weekly digest\n\nSend them on Monday.\n");
    await page.getByTestId("bot-skill-edit-btn-save").click();
    await expect(opened).toHaveText("Version 2", { timeout: 10000 });
    await expect(text).toContainText("Send them on Monday.");

    await page.getByTestId("bot-skill-version-1-btn-open").click();
    await expect(text).toContainText("Collect the numbers.");
    await expect(page.getByTestId("bot-skill-not-current")).toBeVisible();
    const download = page.waitForEvent("download");
    await page.getByTestId("bot-skill-btn-download").click();
    const file = await download;
    expect(file.suggestedFilename()).toBe("SKILL.md");
    expect(await readFile(await file.path(), "utf8")).toContain("Collect the numbers.");

    await page.getByTestId("bot-skill-btn-make-current-1").click();
    await page.getByTestId("bot-skill-btn-make-current-confirm").click();
    await expect(opened).toHaveText("Version 3", { timeout: 10000 });
    await expect(text).toContainText("Collect the numbers.");

    await page.getByTestId("bot-skill-btn-actions").click();
    await page.getByTestId("bot-skill-btn-delete").click();
    await page.getByTestId("bot-skill-btn-delete-confirm").click();
    await expect(page).toHaveURL(/\/bot-skills$/, { timeout: 10000 });
    await page.goto(`/bot-skills/${id}`);
    await expect(page.getByTestId("bot-skill-not-found")).toBeVisible({ timeout: 15000 });
  });

  test("skill page of a member: no skill, a hidden one, an open one, their own", async ({
    page,
  }) => {
    // Two users and seven pages, the dashboard among them.
    test.slow();
    const admin = await registerUser(page);
    const member = await provisionTenantMember(
      { page, accessToken: admin.accessToken },
      { roleCode: "employee", firstName: "Skill", lastName: "Owner" },
    );
    const hidden = await uploadSkill(page, admin.accessToken, "hidden-skill");
    const shared = await uploadSkill(page, admin.accessToken, "shared-skill");
    await setAuthTokens(page, member.accessToken, member.refreshToken);

    await test.step("who sees no skill is refused the section", async () => {
      await page.goto(`/bot-skills/${hidden}`);
      await expect(page).toHaveURL(/\/dashboard$/, { timeout: 15000 });
    });

    // The dialog that does it on the page is in bot-skill-card.test.tsx.
    await apiSend({ page, accessToken: admin.accessToken }, "put", `/bot-skills/${shared}/access`, {
      visibility: "company",
      rules: [],
    });
    await page.goto(`/bot-skills/${shared}`);
    await expect(page.getByTestId("bot-skill-btn-copy")).toBeVisible({ timeout: 15000 });
    await expect(page.getByTestId("bot-skill-btn-edit")).toHaveCount(0);
    await expect(page.getByTestId("bot-skill-btn-access")).toHaveCount(0);

    await page.goto(`/bot-skills/${hidden}`);
    await expect(page.getByTestId("bot-skill-not-found")).toBeVisible({ timeout: 15000 });
    await page.getByTestId("bot-skill-not-found-link").click();
    await expect(page.getByTestId(`bot-skills-row-${shared}`)).toBeVisible({ timeout: 15000 });

    const own = await uploadSkill(page, member.accessToken, "own-skill");
    await page.goto(`/bot-skills/${own}`);
    await expect(page.getByTestId("bot-skill-btn-access")).toBeVisible({ timeout: 15000 });
    await expect(page.getByTestId("bot-skill-btn-edit")).toBeVisible();
    await expect(page.getByTestId("bot-skill-btn-actions")).toHaveCount(0);
    await expect(page.getByTestId("bot-skill-btn-delete")).toHaveCount(0);
  });
});
