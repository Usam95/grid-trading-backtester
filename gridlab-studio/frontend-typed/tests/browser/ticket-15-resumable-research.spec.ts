import { expect, test } from "@playwright/test";

test("creates and observes a durable adaptive research job with causal overlays", async ({ page }) => {
  await page.goto("/studio/#/research/research-jobs");
  await expect(page.getByRole("heading", { name: "Adaptive research jobs" })).toBeVisible();
  await page.getByRole("button", { name: "Start adaptive research job" }).click();
  await expect(page.getByRole("heading", { name: /COMPLETED · SEALED|RESUMABLE · FAILED/ }).first()).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Net return", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/allocation-owned net-long base exposure/).first()).toBeVisible();
  await expect(page.locator(".research-job").getByText(/250 USDT Azure MVP is a validation\/learning vehicle/).first()).toBeVisible();
  await expect(page.getByText("correctness · Deterministic canonical result and invariant checks completed.").first()).toBeVisible();
  await page.getByRole("button", { name: /fill Cumulative execution fill/ }).first().click();
  await expect(page.getByText(/Selected evidence · fill/).first()).toBeVisible();
});
