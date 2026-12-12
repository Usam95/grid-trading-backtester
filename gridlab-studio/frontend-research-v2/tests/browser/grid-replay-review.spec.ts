import { expect, test } from "@playwright/test";

test("inspect sparse replay fills and retrieve the exact grid interval", async ({ page }) => {
  const result = process.env.GRIDLAB_SPARSE_REPLAY_URL;
  test.skip(!result, "Requires the isolated test6 reproduction link.");
  await page.goto(result!);
  const chart = page.locator(".grid-trade-explorer");
  await expect(chart.locator(".grid-trade-marker--buy")).toHaveCount(1);
  await expect(chart.locator(".grid-trade-marker--sell")).toHaveCount(1);
  await page.getByRole("button", { name: "First trade" }).click();
  await expect(chart.locator(".grid-trade-marker--buy")).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Next trade" }).click();
  await expect(chart.locator(".grid-trade-marker--sell")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "Inspect Sell fill 1 of order o1" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "Zoom to grid" }).click();
  await expect(page.getByText(/Exact source bars 2628 to 3027 are shown/)).toBeVisible();
  await expect(chart.locator(".grid-trade-planned-level line")).toHaveCount(12);
  await expect(chart.locator(".grid-trade-candle")).toHaveCount(400);
  await expect(chart.getByText("E0 upper 96079.78")).toBeVisible();
  await expect(chart.getByText("E0 lower 93961.75")).toBeVisible();
  await expect(chart.getByText(/Paired-cycle evidence computed: 0 completed cycles/)).toBeVisible();
});
