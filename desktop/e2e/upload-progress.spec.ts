import { expect, test } from "@playwright/test";

test("shows Bilibili upload progress across status updates and can cancel the task", async ({ page }) => {
  await page.addInitScript(() => {
    const w = window as any;
    const callbacks = new Map<number, (event: unknown) => void>();
    let callbackId = 0;
    let backendListener = 0;
    let task: any;
    w.isTauri = true;
    w.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
    w.emitUploadEvent = (event: string, changes: object) => {
      const { publications, ...status } = task;
      callbacks.get(backendListener)?.({ payload: { event, payload: { ...status, ...changes } } });
    };
    w.__TAURI_INTERNALS__ = {
      metadata: { currentWindow: { label: "main" } },
      transformCallback(callback: (event: unknown) => void) {
        callbacks.set(++callbackId, callback);
        return callbackId;
      },
      async invoke(command: string, args: any = {}) {
        if (command === "plugin:event|listen") {
          if (args.event === "backend-event") backendListener = args.handler;
          return args.handler;
        }
        if (command === "backend_request") {
          const preview = await import(/* @vite-ignore */ "/src/preview.ts");
          if (args.method === "tasks.list") {
            const result = await preview.request(args.method, args.params);
            task ??= {
              ...result.items[0], task_id: "active-upload", run_id: "upload-run", status: "uploading",
              publications: [{ publication_id: "bili-target", platform: "bilibili", status: "uploading_media" }],
            };
            return { ...result, items: [task], total: 1 };
          }
          if (args.method === "tasks.get") return task;
          if (args.method === "tasks.cancel") {
            w.cancelledTask = args.params.task_id;
            task.status = "cancel_requested";
            task.publications[0].status = "cancel_requested";
            task.revision += 2;
            return { requested: true, status: task.status };
          }
          return preview.request(args.method, args.params);
        }
        if (command === "plugin:image|new") return 1;
        return null;
      },
    };
  });
  await page.goto("/?populated&accounts=1");
  const row = page.locator(".task-row").filter({ hasText: "投稿中" });
  await expect(row.locator(".mini-progress .indeterminate")).toBeVisible();
  await page.evaluate(() => {
    (window as any).emitUploadEvent("task.progress", {
      publication_id: "bili-target", stage: "uploading_media", percent: 42.5,
      estimated: true, speed: 2 * 1024 ** 2,
    });
  });
  await expect(row).toContainText("≈42.5% · ≈2.0 MB/s");
  await row.click();
  const detail = page.getByRole("dialog", { name: "任务详情" });
  await expect(detail.locator(".detail-progress")).toContainText("≈42.5%");

  await page.evaluate(() => (window as any).emitUploadEvent("task.status", { revision: 2 }));
  await expect(detail.locator(".detail-progress")).toContainText("≈2.0 MB/s");
  await page.evaluate(() => {
    (window as any).emitUploadEvent("task.progress", {
      publication_id: "bili-target", stage: "uploading_media", percent: 42.5,
      estimated: true, speed: null,
    });
  });
  await expect(detail.locator(".detail-progress")).toContainText("≈42.5%");
  await expect(detail.locator(".detail-progress")).not.toContainText(/B\/s/);
  await detail.getByRole("button", { name: "取消任务", exact: true }).click();
  await expect(detail.locator(".status-cancel_requested")).toHaveText("正在取消");
  await expect(detail.getByRole("button", { name: "取消任务", exact: true })).toBeDisabled();
  expect(await page.evaluate(() => (window as any).cancelledTask)).toBe("active-upload");
});
