import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const SEEDED_PROJECT = "ticket-58-browser-grid";

async function openGridTrades(page: Page, request: APIRequestContext): Promise<void> {
  const response = await request.get(`/api/studio/research/projects/${SEEDED_PROJECT}/results/catalogue`);
  expect(response.ok()).toBeTruthy();
  const catalogue = await response.json() as {
    items: Array<{
      job_type: string;
      candidates: Array<{ links: { result: string | null } }>;
    }>;
  };
  const search = catalogue.items.find((item) => item.job_type === "parameter_search_family");
  const candidate = search?.candidates.find((item) => item.links.result);
  expect(candidate?.links.result).toBeTruthy();
  await page.goto(`/research-v2/${candidate!.links.result}&section=grid_and_trades`);
  await expect(page.getByRole("img", { name: /Evidence chart/ })).toBeVisible();
}

test("explores canonical grid and trade evidence with zoom, presets, and synchronized drill-down", async ({ page, request }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await openGridTrades(page, request);

  const chart = page.getByRole("img", { name: /Evidence chart/ });
  const fillMarkers = chart.getByRole("button", { name: /fill .* of order/ });
  await expect(page.getByText(/All 42 source bars are returned as exact candles/)).toBeVisible();
  const fullCount = await fillMarkers.count();
  expect(fullCount).toBeGreaterThan(20);

  await page.getByRole("button", { name: "Last 25%" }).click();
  await expect(page.getByText("Showing source bars 30 to 41")).toBeVisible();
  expect(await fillMarkers.count()).toBeLessThan(fullCount);

  await page.getByRole("button", { name: "Reset view" }).click();
  await expect(page.getByText("Showing source bars 0 to 41")).toBeVisible();

  const group = page.getByRole("group", { name: /Price, volume, and grid evidence chart/ });
  await group.focus();
  await page.keyboard.press("+");
  await expect(page.getByText(/Showing source bars 0 to 41/)).toHaveCount(0);
  await page.keyboard.press("Home");
  await expect(page.getByText("Showing source bars 0 to 41")).toBeVisible();

  await page.getByRole("button", { name: "Inspect Buy fill 1 of order" }).first().click();
  const inspector = page.getByRole("complementary", { name: "Evidence inspector" });
  await expect(inspector.getByText("Engine fill")).toBeVisible();
  await expect(inspector.getByText("Ledger entry", { exact: true })).toBeVisible();
  await expect(chart.locator('[aria-pressed="true"]')).toHaveCount(1);

  await page.screenshot({ path: testInfo.outputPath("ticket-58-desktop.png"), fullPage: true });
  await inspector.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("ticket-58-selected-event-inspector.png") });
});

test("keeps the evidence chart, table, and inspector usable at a 390 px viewport", async ({ page, request }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openGridTrades(page, request);

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);

  await page.getByRole("button", { name: "Inspect Sell fill 1 of order" }).first().click();
  await expect(page.getByRole("complementary", { name: "Evidence inspector" }).getByText("Engine fill")).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("ticket-58-narrow.png"), fullPage: true });
});
