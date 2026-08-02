import { expect, test } from "@playwright/test";

async function routeCatalog(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/catalogs/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      catalog_id: "9".repeat(64),
      retrieved_at: "2026-07-23T12:00:00Z",
      quote_asset: "EUR",
      filters: ["production_and_testnet", "TRADING", "spot_allowed", "LIMIT_MAKER", "quote_asset=EUR"],
      sources: [],
      symbols: [{
        symbol: "ETHEUR",
        base_asset: "ETH",
        quote_asset: "EUR",
        status: "TRADING",
        exchange_filters: {},
        coverage: {
          first_date: "2025-01-01",
          last_date: "2026-07-21",
          intervals: ["1m"],
          known_gap_dates: [],
          evidence_urls: ["https://data.binance.vision/ETHEUR"],
        },
        liquidity: {
          observed_days: 30,
          observed_start_date: "2026-06-22",
          observed_end_date: "2026-07-21",
          observed_at: "2026-07-23T12:00:00Z",
          kline_source_url: "https://data-api.binance.vision/api/v3/klines?symbol=ETHEUR",
          kline_payload_sha256: "01".repeat(32),
          ticker_source_url: "https://data-api.binance.vision/api/v3/ticker/24hr?symbol=ETHEUR",
          ticker_payload_sha256: "02".repeat(32),
          median_daily_quote_volume: "25000000",
          median_daily_trade_count: "18000",
          annualized_realized_volatility: "0.4",
          current_spread_bps: "1.75",
          current_trade_count: 20000,
        },
        liquidity_rank: 1,
      }],
    }),
  }));
}

async function routePanel(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/archives/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: "7".repeat(64),
      status: "ready",
      retrieved_at: "2026-07-25T12:00:00Z",
      quote_asset: "EUR",
      interval: "1m",
      symbols: ["ETHEUR"],
      sources: [],
      preview: {
        preview_id: "6".repeat(64),
        source_objects: 1,
        estimated_download_bytes: 0,
        estimated_storage_bytes: 654321,
        pending_partitions: 0,
        verified_partitions: 1,
        symbols: [],
      },
      datasets: [{
        symbol: "ETHEUR",
        dataset_id: "2".repeat(64),
        quote_asset: "EUR",
        display_order: 1,
        coverage: {
          first_date: "2025-01-01",
          last_date: "2026-07-21",
          intervals: ["1m"],
          known_gap_dates: [],
          evidence_urls: ["https://data.binance.vision/coverage/ETHEUR"],
        },
        verified_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: "2025-01-02T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
        }],
        analysis_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: "2025-01-02T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
        }],
        total_rows: 1440,
        stored_bytes: 654321,
        estimated_download_bytes: 0,
        estimated_additional_storage_bytes: 0,
        partitions: [{
          schema_version: "gridlab.production-archive-partition.v1",
          archive_id: "7".repeat(64),
          dataset_id: "2".repeat(64),
          symbol: "ETHEUR",
          quote_asset: "EUR",
          interval: "1m",
          month: "2025-01",
          coverage_start: "2025-01-01T00:00:00Z",
          coverage_end: "2025-01-02T00:00:00Z",
          source_kind: "monthly_archive",
          row_count: 1440,
          ordering: ["open_time"],
          normalization_identity: "fixture",
          normalized_sha256: "d".repeat(64),
          source_urls: [],
          source_checksums: [],
          timestamp_units: ["microseconds"],
          source_evidence: [],
          quality: { rows: 1440, gaps: 0, duplicates: 0, out_of_order: 0, invalid_records: 0 },
          schema: [],
          verification_status: "verified",
          active: true,
          gap_findings: [],
          correction_findings: [],
          sequence_sha256: "e".repeat(64),
          partition_id: "3".repeat(64),
          path: "C:\\repo\\ETHEUR\\data.parquet",
          manifest_path: "C:\\repo\\ETHEUR\\manifest.json",
          byte_size: 654321,
          manifest_identity: "5".repeat(64),
        }],
        pending_partition_months: [],
      }],
      blocking_reasons: [],
    }),
  }));
}

async function routeDatasetBrowser(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/datasets", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: "7".repeat(64),
      status: "ready",
      retrieved_at: "2026-07-25T12:00:00Z",
      symbols: ["ETHEUR"],
      blocking_reasons: [],
      datasets: [{
        symbol: "ETHEUR",
        dataset_id: "2".repeat(64),
        quote_asset: "EUR",
        interval: "1m",
        coverage: {
          first_date: "2025-01-01",
          last_date: "2026-07-21",
          intervals: ["1m"],
          known_gap_dates: [],
          evidence_urls: ["https://data.binance.vision/coverage/ETHEUR"],
        },
        local_coverage: {
          first_date: "2025-01-01",
          last_date: "2025-01-02",
          intervals: ["1m"],
          known_gap_dates: [],
          evidence_urls: [],
        },
        total_rows: 1440,
        stored_bytes: 654321,
        estimated_download_bytes: 0,
        estimated_additional_storage_bytes: 0,
        partition_count: 1,
        partition_identities: ["3".repeat(64)],
        pending_partition_months: [],
        analysis_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: "2025-01-02T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
          identity: "4".repeat(64),
        }],
        verified_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: "2025-01-02T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
          identity: "5".repeat(64),
        }],
        quality_findings: [],
        validation: {
          status: "verified",
          rows: 1440,
          gaps: 0,
          duplicates: 0,
          out_of_order: 0,
          invalid_records: 0,
          verified_partitions: 1,
          blocked_partitions: 0,
          total_partitions: 1,
          checks: [],
        },
        readiness: "ready",
        blocking_reasons: [],
        archive_id: "7".repeat(64),
        freshness: "2026-07-25T12:00:00Z",
      }],
    }),
  }));
}

async function routeEmptyExperimentsJobs(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/experiments/jobs", (route) => route.fulfill({
    contentType: "application/json",
    body: "[]",
  }));
}

function runningPanelRobustnessJob(overrides: Record<string, unknown> = {}) {
  return {
    id: "panel-job-001",
    status: "RUNNING",
    created_at: "2026-07-25T12:00:00Z",
    updated_at: "2026-07-25T12:00:01Z",
    started_at: "2026-07-25T12:00:00Z",
    completed_at: null,
    elapsed_seconds: 12,
    progress: 40,
    phase: "PANEL_RESOLUTION",
    checkpoint: "resolving-production-panel",
    worker_history: [{ phase: "PANEL_RESOLUTION", checkpoint: "resolving-production-panel" }],
    error: null,
    request: {
      base: { symbol: "ETHEUR" },
      dataset_id: "2".repeat(64),
      start: "2025-01-01T00:00:00Z",
      end: "2025-01-02T00:00:00Z",
      analysis_interval: "1d",
    },
    identity: {
      code: "gridlab/ticket-46/panel-robustness-job/v1",
      configuration: "config",
      contract: "contract",
      request: "request",
      proposed_dataset: "dataset",
      cache_key: "cache",
    },
    cache_hit: false,
    cached_from_job_id: null,
    result: null,
    ...overrides,
  };
}

function completedPanelRobustnessJob() {
  return runningPanelRobustnessJob({
    status: "COMPLETED",
    progress: 100,
    phase: "SEALED",
    checkpoint: "sealed-artifact",
    completed_at: "2026-07-25T12:00:05Z",
    result: {
      schema: "panel-regime-adverse-evidence/v1",
      provenance: { computed: true },
      identity: { artifact_id: "sha256:" + "p".repeat(64) },
      panel: {
        proposed_symbol: "ETHEUR",
        symbols: ["ETHEUR", "BTCEUR", "SOLEUR", "XRPEUR"],
        breadth_rule: { passed: true, symbols_passing: 4, required_symbols: 4 },
      },
      regimes: { cells: [], analytical_cells_separate_from_adaptation_states: true },
      adaptation: { states: [] },
      stress: { settings: [], combined: { positive: true, terminal_stop: false } },
      economics: {
        flow_adjusted_total_result: { value: 0.019 },
        positive_realized_paired_cycle_evidence: { value: 0.011 },
        buy_and_hold_base_appreciation: { value: 0.014 },
      },
    },
  });
}

test("creates a durable Ticket 17 panel-robustness job, reattaches after reload without posting twice", async ({ page }) => {
  await routeCatalog(page);
  await routePanel(page);
  await routeDatasetBrowser(page);
  await routeEmptyExperimentsJobs(page);

  let createCount = 0;
  let jobReads = 0;
  await page.route("**/api/studio/panel-robustness/jobs", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fulfill({ contentType: "application/json", body: "[]" });
      return;
    }
    createCount += 1;
    await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify(runningPanelRobustnessJob()) });
  });
  await page.route("**/api/studio/panel-robustness/jobs/panel-job-001", async (route) => {
    jobReads += 1;
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify(jobReads < 2 ? runningPanelRobustnessJob() : completedPanelRobustnessJob()),
    });
  });

  await page.goto("/studio/");
  await page.getByRole("link", { name: "Evidence & audit", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Panel & regime robustness" })).toBeVisible();

  await page.getByRole("button", { name: "Run Ticket 17 robustness" }).click();
  await expect(page.getByText("RUNNING · PANEL_RESOLUTION")).toBeVisible();
  await expect(page).toHaveURL(/evidence-audit\/panel-jobs\/panel-job-001$/);

  await page.reload();
  await expect(page.getByRole("heading", { name: "Panel & regime robustness" })).toBeVisible();
  await expect(page.getByText("COMPLETED · SEALED")).toBeVisible();
  await expect(page.getByText("Proposed symbol")).toBeVisible();
  expect(createCount).toBe(1);
});

test("cancels an in-progress Ticket 17 panel-robustness job in place", async ({ page }) => {
  await routeCatalog(page);
  await routePanel(page);
  await routeDatasetBrowser(page);
  await routeEmptyExperimentsJobs(page);

  await page.route("**/api/studio/panel-robustness/jobs", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fulfill({ contentType: "application/json", body: "[]" });
      return;
    }
    await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify(runningPanelRobustnessJob()) });
  });
  await page.route("**/api/studio/panel-robustness/jobs/panel-job-001", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(runningPanelRobustnessJob()),
  }));
  await page.route("**/api/studio/panel-robustness/jobs/panel-job-001/cancel", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify(runningPanelRobustnessJob({
      status: "CANCELLED",
      phase: "CANCELLED",
      checkpoint: "cancelled",
      completed_at: "2026-07-25T12:00:06Z",
    })),
  }));

  await page.goto("/studio/");
  await page.getByRole("link", { name: "Evidence & audit", exact: true }).click();
  await page.getByRole("button", { name: "Run Ticket 17 robustness" }).click();
  await expect(page.getByRole("button", { name: "Cancel job" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel job" }).click();
  await expect(page.getByText("CANCELLED · CANCELLED")).toBeVisible();
});
