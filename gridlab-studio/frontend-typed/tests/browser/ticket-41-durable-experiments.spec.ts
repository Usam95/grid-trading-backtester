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

async function routePanel(page: import("@playwright/test").Page, readiness: "ready" | "partial" = "ready") {
  await page.route("**/api/studio/archives/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: "7".repeat(64),
      status: readiness === "ready" ? "ready" : "blocked",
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
        pending_partitions: readiness === "ready" ? 0 : 1,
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
        estimated_download_bytes: readiness === "ready" ? 0 : 2048,
        estimated_additional_storage_bytes: readiness === "ready" ? 0 : 4096,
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
        pending_partition_months: readiness === "ready" ? [] : ["2025-02"],
      }],
      blocking_reasons: readiness === "ready" ? [] : ["ETHEUR is missing 1 local month"],
    }),
  }));
}

async function routeDatasetBrowser(page: import("@playwright/test").Page, readiness: "ready" | "partial" = "ready") {
  await page.route("**/api/studio/datasets", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: "7".repeat(64),
      status: readiness === "ready" ? "ready" : "blocked",
      retrieved_at: "2026-07-25T12:00:00Z",
      symbols: ["ETHEUR"],
      blocking_reasons: readiness === "ready" ? [] : ["ETHEUR is missing 1 local month"],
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
        total_rows: readiness === "ready" ? 1440 : 2880,
        stored_bytes: 654321,
        estimated_download_bytes: readiness === "ready" ? 0 : 2048,
        estimated_additional_storage_bytes: readiness === "ready" ? 0 : 4096,
        partition_count: 1,
        partition_identities: ["3".repeat(64)],
        pending_partition_months: readiness === "ready" ? [] : ["2025-02"],
        analysis_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: readiness === "ready" ? "2025-01-02T00:00:00Z" : "2025-01-03T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
          identity: "4".repeat(64),
        }],
        verified_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: readiness === "ready" ? "2025-01-02T00:00:00Z" : "2025-01-03T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
          identity: "5".repeat(64),
        }],
        quality_findings: [],
        validation: {
          status: readiness === "ready" ? "verified" : "partial",
          rows: readiness === "ready" ? 1440 : 2880,
          gaps: 0,
          duplicates: 0,
          out_of_order: 0,
          invalid_records: 0,
          verified_partitions: 1,
          blocked_partitions: 0,
          total_partitions: 1,
          checks: [],
        },
        readiness,
        blocking_reasons: readiness === "ready" ? [] : ["ETHEUR is missing 1 local month"],
        archive_id: "7".repeat(64),
        freshness: "2026-07-25T12:00:00Z",
      }],
    }),
  }));
}

function completedJob(resultId = "run-production-001") {
  return {
    id: "job-production-001",
    status: "COMPLETED",
    created_at: "2026-07-25T12:00:00Z",
    updated_at: "2026-07-25T12:00:01Z",
    started_at: "2026-07-25T12:00:00Z",
    completed_at: "2026-07-25T12:00:01Z",
    elapsed_seconds: 1,
    progress: 100,
    phase: "SEALED",
    checkpoint: "sealed-result",
    worker_history: [{ phase: "SEALED", checkpoint: "sealed-result" }],
    error: null,
    run_kind: "production_archive",
    request: {
      run_kind: "production_archive",
      production_archive: {
        dataset_id: "2".repeat(64),
        start: "2025-01-01T00:00:00Z",
        end: "2025-01-02T00:00:00Z",
        spec: { symbol: "ETHEUR" },
        options: { include_trades: true, with_report: false },
      },
    },
    identity: {
      code: "gridlab/ticket-41/experiments-job/v1",
      run_kind: "production_archive",
      configuration: "config",
      options: "options",
      dataset: "dataset",
      request: "request",
      cache_key: "cache",
    },
    performance_budget: {
      max_candles: 50000,
      max_range_days: 45,
      requested_candles: 1440,
      requested_range_days: 1,
    },
    cache_hit: false,
    cached_from_job_id: null,
    result: {
      id: resultId,
      status: "completed",
      created_at: "2026-07-25T12:00:01Z",
      specification: { symbol: "ETHEUR" },
      primary_result: {
        net_return: 0.01,
        final_equity: 10100,
        max_drawdown: -0.01,
        completed_trades: 2,
        fees_paid: 1,
        verdict: "Promising",
      },
      result: {
        symbol: "ETHEUR",
        bars: 1440,
        initial_cash: 10000,
        final_equity: 10100,
        fees_paid: 1,
        metrics: { total_return: 0.01, max_drawdown: -0.01, n_trades: 2, win_rate: 1 },
        verdict: { label: "Promising", tone: "good", score: 5, max_score: 7 },
        trades: [],
        simulation: {
          mode: "candle",
          canonical_core: false,
          venue_execution_proof: false,
          limitations: ["Normal orders become eligible only from the candle after they begin resting."],
        },
      },
      provenance: {
        dataset_id: "2".repeat(64),
        manifest_identity: "8".repeat(64),
        source_provider: "official Binance public archive",
        history_environment: "production",
        testnet_history_used: false,
        symbol: "ETHEUR",
        interval: "1m",
        requested_start: "2025-01-01T00:00:00Z",
        requested_end: "2025-01-02T00:00:00Z",
        retrieved_at: "2026-07-21T12:00:00Z",
        source_urls: [],
        normalized_sha256: "d".repeat(64),
        candle_sequence_sha256: "e".repeat(64),
        backtest_fingerprint: "f".repeat(64),
        candle_count: 1440,
        coverage: {
          first_verified_open_time: "2025-01-01T00:00:00Z",
          last_verified_open_time: "2025-01-01T23:59:00Z",
        },
        partition_identities: ["3".repeat(64)],
        quote_asset: "EUR",
      },
    },
  };
}

test("reattaches to one durable experiment job without posting twice", async ({ page }) => {
  await routeCatalog(page);
  await routePanel(page);
  await routeDatasetBrowser(page);
  let createCount = 0;
  let jobReads = 0;
  await page.route("**/api/studio/experiments/jobs", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fulfill({ contentType: "application/json", body: "[]" });
      return;
    }
    createCount += 1;
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        ...completedJob(),
        status: "RUNNING",
        phase: "REPLAYING",
        progress: 70,
        completed_at: null,
        checkpoint: "canonical-replay",
        result: null,
      }),
    });
  });
  await page.route("**/api/studio/experiments/jobs/job-production-001", async (route) => {
    jobReads += 1;
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify(jobReads < 2
        ? {
            ...completedJob(),
            status: "RUNNING",
            phase: "REPLAYING",
            progress: 70,
            completed_at: null,
            checkpoint: "canonical-replay",
            result: null,
          }
        : completedJob()),
    });
  });

  await page.goto("/studio/");
  await expect(page.locator(".selected-range-card").first()).toContainText("READY dataset · EUR quote asset · verified Spot production replay only.");
  await page.getByRole("button", { name: "Run production-history backtest" }).click();
  await expect(page.getByText("RUNNING · REPLAYING")).toBeVisible();
  await expect(page).toHaveURL(/experiments\/jobs\/job-production-001$/);

  await page.reload();
  await expect(page.getByText("ETHEUR result")).toBeVisible();
  await expect(page.getByText("10,100.00 EUR")).toBeVisible();
  expect(createCount).toBe(1);
});

test("shows readiness and expected candles from the dataset contract and cancels in place", async ({ page }) => {
  await routeCatalog(page);
  await routePanel(page, "partial");
  await routeDatasetBrowser(page, "partial");
  await page.route("**/api/studio/experiments/jobs", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fulfill({ contentType: "application/json", body: "[]" });
      return;
    }
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        ...completedJob("run-cancelled"),
        status: "RUNNING",
        phase: "REPLAYING",
        progress: 70,
        completed_at: null,
        checkpoint: "canonical-replay",
        result: null,
      }),
    });
  });
  await page.route("**/api/studio/experiments/jobs/job-production-001", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      ...completedJob("run-cancelled"),
      status: "RUNNING",
      phase: "REPLAYING",
      progress: 70,
      completed_at: null,
      checkpoint: "canonical-replay",
      result: null,
    }),
  }));
  await page.route("**/api/studio/experiments/jobs/job-production-001/cancel", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      ...completedJob("run-cancelled"),
      status: "CANCELLED",
      phase: "CANCELLED",
      checkpoint: "cancelled",
      completed_at: "2026-07-25T12:00:02Z",
      result: null,
    }),
  }));

  await page.goto("/studio/");
  await expect(page.locator(".selected-range-card").first()).toContainText("PARTIAL dataset · EUR quote asset · verified Spot production replay only.");
  await expect(page.locator(".selected-range-card").first()).toContainText("1,440 expected candles");
  await page.getByRole("button", { name: "Run production-history backtest" }).click();
  await expect(page.getByRole("button", { name: "Cancel job" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel job" }).click();
  await expect(page.getByText("CANCELLED · CANCELLED")).toBeVisible();
});
