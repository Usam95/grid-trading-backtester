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
  await expect(page.getByRole("group", { name: /Price, volume, and grid evidence chart/ })).toBeVisible();
}

test("drives the canonical grid and trade evidence: pan, zoom, crosshair, layers, aggregate expansion, and drill-down", async ({ page, request }, testInfo) => {
  test.skip(process.env.TICKET58_FULL_HISTORY === "1", "The full-history run uses the dedicated timing case.");
  await page.setViewportSize({ width: 1280, height: 900 });
  await openGridTrades(page, request);

  const surface = page.getByRole("group", { name: /Price, volume, and grid evidence chart/ });
  const chart = surface.locator("svg");
  const fillMarkers = surface.getByRole("button", { name: /fill .* of order/ });
  await expect(page.getByText(/Showing \d+ points for 5000 source bars/)).toBeVisible();
  await expect(page.getByText("E1", { exact: true })).toBeVisible();
  expect(await fillMarkers.count()).toBeGreaterThan(0);

  await page.getByRole("button", { name: "Last 25%" }).click();
  const presetView = await page.getByText(/Showing source bars \d+ to 4999/).textContent();
  expect(presetView).toMatch(/Showing source bars \d+ to 4999/);
  await chart.scrollIntoViewIfNeeded();
  const box = await chart.boundingBox();
  expect(box).not.toBeNull();
  const centerX = box!.x + box!.width / 2;
  const centerY = box!.y + box!.height / 2;
  await page.mouse.move(centerX, centerY);
  await page.mouse.down();
  await page.mouse.move(centerX + 180, centerY, { steps: 6 });
  await page.mouse.up();
  await expect(page.locator("#grid-trade-chart-help")).not.toHaveText(presetView!);
  const panned = await page.getByText(/Showing source bars \d+ to/).textContent();

  await page.mouse.move(centerX, centerY);
  await expect(page.locator(".grid-trade-tooltip")).toBeVisible();

  await page.mouse.wheel(0, 400);
  await expect(page.getByText(/Showing source bars \d+ to/)).not.toHaveText(panned!);

  await page.getByRole("button", { name: "Reset view" }).click();
  await expect(page.getByText("Showing source bars 0 to 4999")).toBeVisible();
  await surface.focus();
  await page.keyboard.press("+");
  await expect(page.getByText("Showing source bars 0 to 4999")).toHaveCount(0);
  await page.keyboard.press("Home");
  await expect(page.getByText("Showing source bars 0 to 4999")).toBeVisible();

  await page.getByRole("checkbox", { name: "Fill markers" }).uncheck();
  await expect(surface.getByRole("button", { name: /fill .* of order/ })).toHaveCount(0);
  await page.getByRole("checkbox", { name: "Fill markers" }).check();
  await expect(surface.getByRole("button", { name: /fill .* of order/ })).not.toHaveCount(0);

  const aggregate = surface.getByRole("button", { name: /Aggregate of \d+ source bars/ }).first();
  const aggregateLabel = await aggregate.getAttribute("aria-label");
  const aggregateCount = await surface.getByRole("button", { name: /Aggregate of \d+ source bars/ }).count();
  await aggregate.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Exact source bars \d+ to \d+ are shown/)).toBeVisible();
  expect(await surface.getByRole("button", { name: /Aggregate of \d+ source bars/ }).count()).toBeLessThan(aggregateCount);
  expect(aggregateLabel).toContain("Press to expand");
  await page.getByRole("button", { name: "Collapse to aggregate" }).click();
  await expect(page.getByText(/Exact source bars \d+ to \d+ are shown/)).toHaveCount(0);

  await page.getByRole("button", { name: "Reset view" }).click();
  await page.getByLabel("Show").selectOption("orders");
  const table = page.getByRole("table");
  await expect(table.getByText(/cancelled/).first()).toBeVisible();

  await page.getByLabel("Show").selectOption("all");
  await page.getByRole("button", { name: "Inspect Buy fill 1 of order" }).first().click();
  const inspector = page.getByRole("complementary", { name: "Evidence inspector" });
  await expect(inspector.getByText("Engine fill")).toBeVisible();
  await expect(inspector.getByText("Fee asset", { exact: true })).toBeVisible();
  await expect(inspector.getByText(/BTC \(simulated fee denomination\)/)).toBeVisible();
  await expect(surface.locator('[aria-pressed="true"]')).toHaveCount(1);

  await page.screenshot({ path: testInfo.outputPath("ticket-58-desktop.png"), fullPage: true });
  await page.screenshot({ path: testInfo.outputPath("ticket-58-selected-event-inspector.png") });
});

test("keeps the evidence chart, table, and inspector usable at a 390 px viewport", async ({ page, request }, testInfo) => {
  test.skip(process.env.TICKET58_FULL_HISTORY === "1", "The full-history run uses the dedicated timing case.");
  await page.setViewportSize({ width: 390, height: 844 });
  await openGridTrades(page, request);

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);

  await page.getByRole("button", { name: "Inspect Sell fill 1 of order" }).first().click();
  await expect(page.getByRole("complementary", { name: "Evidence inspector" }).getByText("Engine fill")).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("ticket-58-narrow.png"), fullPage: true });
});

test("measures the bounded full-history chart and exact expansion", async ({ page, request }) => {
  test.skip(process.env.TICKET58_FULL_HISTORY !== "1", "Run only for the declared 525,600-bar qualification.");
  await page.setViewportSize({ width: 1280, height: 900 });
  const response = await request.get(`/api/studio/research/projects/${SEEDED_PROJECT}/results/catalogue`);
  expect(response.ok()).toBeTruthy();
  const catalogue = await response.json() as {
    items: Array<{ job_type: string; candidates: Array<{ links: { result: string | null } }> }>;
  };
  const search = catalogue.items.find((item) => item.job_type === "parameter_search_family");
  const candidate = search?.candidates.find((item) => item.links.result);
  expect(candidate?.links.result).toBeTruthy();

  const renderStarted = Date.now();
  await page.goto(`/research-v2/${candidate!.links.result}&section=grid_and_trades`);
  const surface = page.getByRole("group", { name: /Price, volume, and grid evidence chart/ });
  await expect(surface).toBeVisible();
  const chart = surface.locator("svg");
  const renderMs = Date.now() - renderStarted;
  await expect(page.getByText(/Showing \d+ points for 525600 source bars/)).toBeVisible();

  const beforeZoom = await page.locator("#grid-trade-chart-help").textContent();
  await chart.scrollIntoViewIfNeeded();
  const box = await chart.boundingBox();
  expect(box).not.toBeNull();
  const zoomStarted = Date.now();
  await page.mouse.move(box!.x + box!.width / 2, box!.y + box!.height / 2);
  await page.mouse.wheel(0, -400);
  await expect(page.locator("#grid-trade-chart-help")).not.toHaveText(beforeZoom!);
  const zoomMs = Date.now() - zoomStarted;

  const aggregate = surface.getByRole("button", { name: /Aggregate of \d+ source bars/ }).first();
  const expandStarted = Date.now();
  await aggregate.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Exact source bars \d+ to \d+ are shown/)).toBeVisible();
  const expandMs = Date.now() - expandStarted;
  console.log(JSON.stringify({ ticket58_browser_full_history: { render_ms: renderMs, wheel_zoom_ms: zoomMs, exact_expansion_ms: expandMs } }));
  expect(renderMs).toBeLessThanOrEqual(5000);
  expect(zoomMs).toBeLessThanOrEqual(750);
  expect(expandMs).toBeLessThanOrEqual(2000);
});
