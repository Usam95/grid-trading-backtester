import { expect, test } from "@playwright/test";

test("Grid Lab regime-aware analysis renders timeline and transition details", async ({ page }) => {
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
  await expect(page.getByRole("heading", { name: "Regime timeline" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Price with EMA overlay" })).toBeVisible();

  const markerLocator = page.getByRole("button", { name: /^Transition marker / });
  await expect(markerLocator.first()).toBeVisible({ timeout: 120_000 });
  const markerCount = await markerLocator.count();
  expect(markerCount).toBeGreaterThan(0);

  await markerLocator.first().evaluate((button) => {
    (button as HTMLButtonElement).click();
  });
  await expect(page.getByRole("heading", { name: "Transition details" })).toBeVisible();
  await expect(page.getByText("Gate outcomes")).toBeVisible();
  await expect(page.getByText("Evidence incomplete")).toHaveCount(0);
});
