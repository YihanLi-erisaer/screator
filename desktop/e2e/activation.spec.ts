import { test, expect } from "@playwright/test";

test("requires activation for new tasks and shows the license in Settings", async ({ page }) => {
  await page.goto("/?preview&activation&populated");
  const newTask = page.getByRole("button", { name: /^新建投稿任务/ });
  await expect(page.getByRole("heading", { name: "软件激活" })).toBeVisible();
  await expect(newTask).toBeDisabled();
  const code = page.getByLabel("激活码");
  await code.fill("invalid");
  await page.getByRole("button", { name: "激活软件" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "激活码无效" })).toBeVisible();
  await code.fill("SC-PREVIEW-TEST");
  await page.getByRole("button", { name: "激活软件" }).click();
  await expect(newTask).toBeEnabled();
  await expect(page.getByRole("heading", { name: "软件激活" })).toHaveCount(0);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await expect(page.getByText("软件已激活。", { exact: true })).toBeVisible();
});
