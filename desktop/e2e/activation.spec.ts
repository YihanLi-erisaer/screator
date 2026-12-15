import { test, expect } from "@playwright/test";

test("requires activation for new tasks and the material library", async ({ page }) => {
  await page.goto("/?preview&activation&populated");
  const newTask = page.getByRole("button", { name: /^新建投稿任务/ });
  await expect(page.getByRole("heading", { name: "软件激活" })).toBeVisible();
  await expect(newTask).toBeDisabled();
  await page.getByRole("button", { name: "素材管理", exact: true }).click();
  await expect(page.getByRole("heading", { name: "软件激活" })).toBeVisible();
  await expect(page.getByRole("button", { name: /^新建下载任务/ })).toBeDisabled();
  await expect(page.getByRole("combobox", { name: "素材库", exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "添加本地素材" })).toHaveCount(0);
  const code = page.getByLabel("激活码");
  await code.fill("invalid");
  await page.getByRole("button", { name: "激活软件" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "激活码无效" })).toBeVisible();
  await code.fill("SC-PREVIEW-TEST");
  await page.getByRole("button", { name: "激活软件" }).click();
  await page.getByRole("combobox", { name: "素材库", exact: true }).click();
  await page.getByRole("option", { name: "示例素材库", exact: true }).click();
  await expect(page.getByRole("button", { name: "添加本地素材" })).toBeEnabled();
  await expect(page.locator(".material-card")).toHaveCount(3);
  await page.getByRole("navigation").getByRole("button", { name: /^投稿中心/ }).click();
  await expect(newTask).toBeEnabled();
  await expect(page.getByRole("heading", { name: "软件激活" })).toHaveCount(0);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await expect(page.getByText("软件已激活。", { exact: true })).toBeVisible();
});
