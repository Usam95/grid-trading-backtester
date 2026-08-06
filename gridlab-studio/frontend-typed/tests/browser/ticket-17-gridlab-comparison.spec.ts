import { expect, test } from "@playwright/test";

test("Grid Lab comparison runs fixed and legacy baselines against the same selection", async ({ page }) => {
  test.skip(
    process.env.GRIDLAB_REAL_GRIDLAB_BROWSER !== "1",
    "set GRIDLAB_REAL_GRIDLAB_BROWSER=1 to run against the real backend",
  );
  test.setTimeout(420_000);

  await page.goto("/studio/#/research/grid-lab");
  await expect(page.locator("#grid-lab-heading")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByRole("button", { name: "Run backtest" })).toBeEnabled({ timeout: 180_000 });
  await page.getByLabel("Symbol").selectOption({ label: "DOGEEUR" });
  await expect(page.getByRole("button", { name: "Run backtest" })).toBeEnabled({ timeout: 180_000 });
  await page.getByRole("radio", { name: /Regime aware/i }).evaluate((button) => {
    (button as HTMLButtonElement).click();
  });
  await expect(page.getByRole("radio", { name: /Regime aware/i })).toHaveAttribute("aria-checked", "true");
  await expect(page.getByRole("button", { name: "Run backtest" })).toBeEnabled({ timeout: 180_000 });
  await page.getByRole("button", { name: "Run backtest" }).click();

  await expect.poll(async () => page.getByText("COMPLETED", { exact: true }).count(), { timeout: 360_000 }).toBeGreaterThan(0);
  await expect(page.getByRole("heading", { name: "Evidence", exact: true })).toBeVisible({ timeout: 240_000 });
  await page.getByRole("button", { name: "Run fixed and legacy baselines" }).click();

  await expect.poll(async () => page.getByText("COMPLETED", { exact: true }).count(), { timeout: 360_000 }).toBeGreaterThanOrEqual(3);
  await expect(page.getByRole("heading", { name: "Baseline comparison" })).toBeVisible();
  const comparisonSection = page.getByRole("heading", { name: "Baseline comparison" }).locator("xpath=ancestor::section[1]");
  const comparisonSummary = comparisonSection.locator(".summary-grid").first();
  await expect(comparisonSummary.locator("article").nth(0).getByText("REGIME AWARE", { exact: true })).toBeVisible();
  await expect(comparisonSummary.locator("article").nth(1).getByText("FIXED", { exact: true })).toBeVisible();
  await expect(comparisonSummary.locator("article").nth(2).getByText("LEGACY RECENTER", { exact: true })).toBeVisible();
  await expect(page.getByText("Raw delta vs regime-aware")).toBeVisible();
});
