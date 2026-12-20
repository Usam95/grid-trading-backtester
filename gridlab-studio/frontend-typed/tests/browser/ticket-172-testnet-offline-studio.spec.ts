import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

test("distinguishes a simulated deferred pair from an acknowledged venue order", async ({ page }) => {
  await page.route("**/api/studio/testnet-reports/latest", async route => {
    const response = await route.fetch();
    const report = await response.json();
    expect(report.checkpoint.source_revision).toBe("controlled-ticket172-browser-fixture");
    const grid = report.checkpoint.grids.find((item: { symbol: string }) => item.symbol === "BTCUSDT");
    grid.orders = [{
      managed_order_id: "pair", execution_state: "INTERNAL_OBLIGATION", side: "SELL", state: "ACTIVE",
      requested_base_quantity: "0.00031", paired_obligation: {
        id: "pair", lot_id: "lot", origin_order_id: "buy", origin_fill_id: "fill",
        acquired_base: "0.00032", net_base: "0.00031968", paired_base: "0.00031",
        residual_base: "0.00000968", sold_base: "0", age_seconds: 17, intended_price: "48000",
      },
    }];
    report.checkpoint.fill_reactions = { fill: { grid_id: grid.grid_id, side: "SELL",
      state: "BLOCKED", reason: "maker_would_cross", retry_condition: "fresh_non_crossing_book" } };
    await route.fulfill({ response, json: report });
  });
  await page.goto("/studio/#/operations/testnet-report");
  await page.getByRole("button", { name: "Inspect BTCUSDT" }).click();
  const region = page.getByRole("region", { name: "BTCUSDT evidence" });
  await region.getByText("Orders and completed cycles").click();
  await expect(region.getByText("SELL · internal obligation")).toBeVisible();
  await expect(region.getByText(/Waiting for fresh non crossing book/)).toBeVisible();
  await expect(region.getByText(/Residual 0.00000968/)).toBeVisible();
  await expect(region.getByText(/checkpoint 17 s/)).toBeVisible();
  await expect(region.getByText(/cannot authorize orders/)).toBeVisible();
  await expect(region.getByText(/Venue order /)).toHaveCount(0);
});

test("reads five Testnet grids and traces a local fill and refusal", async ({ page }) => {
  await page.goto("/studio/#/operations/testnet-report");
  await expect(page.getByText("READ-ONLY EVIDENCE", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Testnet account" })).toBeVisible();
  await expect(page.getByRole("table").getByRole("row")).toHaveCount(6);
  await expect(page.getByText("Current equity incomplete")).toBeVisible();
  await expect(page.getByText("Fee conversion incomplete")).toBeVisible();
  const screenshotDirectory = process.env.GRIDLAB_TESTNET_SCREENSHOT_DIR;
  if (screenshotDirectory) await page.screenshot({ path: join(screenshotDirectory, "testnet-studio-account.png"), fullPage: true });
  await page.getByRole("button", { name: "Inspect BTCUSDT" }).press("Enter");
  const btc = page.getByRole("region", { name: "BTCUSDT evidence" });
  await expect(btc.getByRole("heading", { name: "BTCUSDT evidence" })).toBeFocused();
  await btc.getByText("Admission and refusals (1)").click();
  await expect(btc.getByText("shared open buy cap exceeded")).toBeVisible();

  await page.getByRole("button", { name: "Inspect ETHUSDT" }).click();
  const eth = page.getByRole("region", { name: "ETHUSDT evidence" });
  await eth.getByText("Executions and ledger postings (1)").click();
  await expect(eth.getByText("BUY · applied · Trade 51")).toBeVisible();
  await expect(eth.getByRole("listitem").filter({ hasText: "Trade 51" }).getByText("Posting batch", { exact: false })).toBeVisible();
  await eth.getByText("Configuration for this fill").click();
  await expect(eth.getByRole("listitem").filter({ hasText: "Trade 51" }).getByText("Configuration identity")).toBeVisible();
  if (screenshotDirectory) await page.screenshot({ path: join(screenshotDirectory, "testnet-studio-evidence.png"), fullPage: true });
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name: "Download checkpoint" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/\.json$/);
  const downloadPath = await download.path();
  const portable = JSON.parse(await readFile(downloadPath, "utf8"));
  expect(portable.checkpoint.source_revision).toBe("controlled-ticket172-browser-fixture");
  expect(portable.checkpoint.grids).toHaveLength(5);
  expect(portable.checkpoint.canonical_account_balances.ETH).toBe("0.000999");

  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("button", { name: "Refresh evidence" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
