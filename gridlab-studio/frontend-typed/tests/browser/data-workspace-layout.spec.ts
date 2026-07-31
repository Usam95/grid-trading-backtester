import { expect, test, type Locator } from "@playwright/test";

const archiveId = "a".repeat(64);
const datasetId = "d".repeat(64);
const rangeIdentity = "e".repeat(64);

const datasetBrowser = {
  archive_id: archiveId,
  status: "ready",
  retrieved_at: "2026-07-29T12:00:00Z",
  symbols: ["XRPEUR"],
  blocking_reasons: [],
  datasets: [{
    archive_id: archiveId,
    blocking_reasons: [],
    coverage: {
      first_date: "2020-01-03",
      last_date: "2026-07-28",
      intervals: ["1m"],
      known_gap_dates: [],
      evidence_urls: [],
    },
    local_coverage: {
      first_date: "2020-01-03",
      last_date: "2026-07-28",
      intervals: ["1m"],
      known_gap_dates: [],
      evidence_urls: [],
    },
    dataset_id: datasetId,
    freshness: "2026-07-29T12:00:00Z",
    interval: "1m",
    estimated_download_bytes: 0,
    estimated_additional_storage_bytes: 0,
    partition_count: 79,
    partition_identities: ["f".repeat(64)],
    pending_partition_months: [],
    quality_findings: [],
    quote_asset: "EUR",
    readiness: "ready",
    stored_bytes: 143_252_658,
    symbol: "XRPEUR",
    total_rows: 3_451_746,
    validation: {
      blocked_partitions: 0,
      checks: ["1-minute timestamp continuity"],
      duplicates: 0,
      gaps: 0,
      invalid_records: 0,
      out_of_order: 0,
      rows: 3_451_746,
      status: "verified",
      total_partitions: 79,
      verified_partitions: 79,
    },
    analysis_ranges: [{
      start: "2020-01-03T08:00:00Z",
      end: "2026-07-29T00:00:00Z",
      identity: rangeIdentity,
    }],
    verified_ranges: [{
      start: "2020-01-03T08:00:00Z",
      end: "2026-07-29T00:00:00Z",
      identity: rangeIdentity,
    }],
  }],
};

const productionArchive = {
  archive_id: archiveId,
  status: "ready",
  retrieved_at: "2026-07-29T12:00:00Z",
  quote_asset: "EUR",
  interval: "1m",
  symbols: ["XRPEUR"],
  sources: [],
  preview: {
    preview_id: "p".repeat(64),
    source_objects: 79,
    estimated_download_bytes: 0,
    estimated_storage_bytes: 143_252_658,
    pending_partitions: 0,
    verified_partitions: 79,
    symbols: [{
      symbol: "XRPEUR",
      first_available_date: "2020-01-03",
      last_available_date: "2026-07-28",
      pending_partitions: 0,
      verified_partitions: 79,
      estimated_download_bytes: 0,
      estimated_storage_bytes: 143_252_658,
    }],
  },
  datasets: [],
  blocking_reasons: [],
};

const archiveJobs = [
  {
    id: "newer-all-symbol-failure",
    status: "FAILED",
    scope: "all",
    symbol: null,
    created_at: "2026-07-29T14:00:00Z",
    updated_at: "2026-07-29T14:01:00Z",
    total_partitions: 0,
    completed_partitions: 0,
    failed_partitions: 0,
    progress: 0,
    phase: "FAILED",
    error: "All-symbol synchronization failed on an unrelated symbol",
  },
  {
    id: "latest-completed",
    status: "COMPLETED",
    scope: "symbol",
    symbol: "XRPEUR",
    created_at: "2026-07-29T13:00:00Z",
    updated_at: "2026-07-29T13:01:00Z",
    total_partitions: 0,
    completed_partitions: 0,
    failed_partitions: 0,
    progress: 100,
    phase: "COMPLETED",
    error: null,
  },
  {
    id: "previous-catalog-failure",
    status: "FAILED",
    scope: "symbol",
    symbol: "XRPEUR",
    created_at: "2026-07-29T12:00:00Z",
    updated_at: "2026-07-29T12:01:00Z",
    total_partitions: 0,
    completed_partitions: 0,
    failed_partitions: 0,
    progress: 0,
    phase: "FAILED",
    error: `CatalogAdmissionError: official catalog evidence is unavailable: https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?list-type=2&prefix=data%2Fspot%2Fdaily%2Fklines%2FBNBEUR%2F1m%2F&max-keys=1000&continuation-token=${"x".repeat(360)}`,
  },
  {
    id: "previous-stale-failure",
    status: "FAILED",
    scope: "symbol",
    symbol: "XRPEUR",
    created_at: "2026-07-29T11:00:00Z",
    updated_at: "2026-07-29T11:01:00Z",
    total_partitions: 13,
    completed_partitions: 13,
    failed_partitions: 0,
    progress: 100,
    phase: "FAILED",
    error: "ProductionArchiveError: production exchangeInfo evidence is stale",
  },
];

async function measureOverflow(element: Locator) {
  return element.evaluate((node) => ({
    clientWidth: node.clientWidth,
    scrollWidth: node.scrollWidth,
    documentClientWidth: document.documentElement.clientWidth,
    documentScrollWidth: document.documentElement.scrollWidth,
  }));
}

test("Data workspace contains long job errors and progressively discloses previous attempts", async ({
  page,
}) => {
  await page.route("**/api/studio/datasets", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(datasetBrowser),
  }));
  await page.route("**/api/studio/archives/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(productionArchive),
  }));
  await page.route("**/api/studio/archives/binance/eur/synchronize/jobs", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(archiveJobs),
  }));

  await page.setViewportSize({ width: 1269, height: 768 });
  await page.goto("/studio/#/research/data");
  await expect(page.getByRole("heading", {
    name: "Download all available 1-minute history",
  })).toBeVisible();

  const historyPanel = page.locator(".full-history-panel");
  const dimensions = await measureOverflow(historyPanel);
  expect(dimensions.scrollWidth).toBeLessThanOrEqual(dimensions.clientWidth);

  await expect(page.getByRole("heading", { name: "XRPEUR · COMPLETED" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "XRPEUR · FAILED" })).toHaveCount(0);
  await expect(page.getByText("Archive already up to date.")).toBeVisible();

  await page.getByText("Previous attempts (3)").click();
  await expect(page.getByRole("heading", { name: "XRPEUR · FAILED" })).toHaveCount(2);
  await expect(page.getByRole("heading", {
    name: "All EUR symbols · FAILED",
  })).toBeVisible();
  const expandedDimensions = await measureOverflow(historyPanel);
  expect(expandedDimensions.scrollWidth).toBeLessThanOrEqual(
    expandedDimensions.clientWidth,
  );

  await page.setViewportSize({ width: 760, height: 900 });
  const narrowDimensions = await measureOverflow(historyPanel);
  expect(narrowDimensions.scrollWidth).toBeLessThanOrEqual(
    narrowDimensions.clientWidth,
  );
  expect(narrowDimensions.documentScrollWidth).toBeLessThanOrEqual(
    narrowDimensions.documentClientWidth,
  );
});
