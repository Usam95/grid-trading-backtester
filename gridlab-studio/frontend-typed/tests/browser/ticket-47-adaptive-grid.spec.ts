import { expect, test } from "@playwright/test";

const catalogId = "9".repeat(64);

async function routeEurCatalog(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/catalogs/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      catalog_id: catalogId,
      retrieved_at: "2026-07-23T12:00:00Z",
      quote_asset: "EUR",
      filters: ["production_and_testnet", "TRADING", "spot_allowed", "LIMIT_MAKER", "quote_asset=EUR"],
      sources: [
        { environment: "production", url: "https://data-api.binance.vision/api/v3/exchangeInfo", server_time: "2026-07-23T12:00:00Z" },
        { environment: "testnet", url: "https://testnet.binance.vision/api/v3/exchangeInfo", server_time: "2026-07-23T12:00:00Z" },
      ],
      symbols: ["BTCEUR", "ETHEUR"].map((symbol, index) => ({
        symbol,
        base_asset: symbol.slice(0, -3),
        quote_asset: "EUR",
        status: "TRADING",
        exchange_filters: {
          PRICE_FILTER: { filterType: "PRICE_FILTER", tickSize: "0.01" },
          LOT_SIZE: { filterType: "LOT_SIZE", stepSize: "0.0001" },
          NOTIONAL: { filterType: "NOTIONAL", minNotional: "5" },
        },
        coverage: {
          first_date: "2021-01-01",
          last_date: "2026-07-21",
          intervals: ["1d", "1h", "1m", "5m"],
          known_gap_dates: [],
          evidence_urls: [`https://data.binance.vision/${symbol}`],
        },
        liquidity: {
          observed_days: 30,
          observed_start_date: "2026-06-22",
          observed_end_date: "2026-07-21",
          observed_at: "2026-07-23T12:00:00Z",
          kline_source_url: `https://data-api.binance.vision/api/v3/klines?symbol=${symbol}`,
          kline_payload_sha256: "01".repeat(32),
          ticker_source_url: `https://data-api.binance.vision/api/v3/ticker/24hr?symbol=${symbol}`,
          ticker_payload_sha256: "02".repeat(32),
          median_daily_quote_volume: String(25_000_000 - index * 1_000_000),
          median_daily_trade_count: String(18_000 - index * 1000),
          annualized_realized_volatility: "0.4",
          current_spread_bps: index ? "1.75" : "2.25",
          current_trade_count: 20_000,
        },
        liquidity_rank: index + 1,
      })),
    }),
  }));
}

async function routeProductionPanel(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/archives/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: "7".repeat(64),
      status: "ready",
      retrieved_at: "2026-07-25T12:00:00Z",
      quote_asset: "EUR",
      interval: "1m",
      symbols: ["BTCEUR"],
      sources: [{ kind: "production_exchange_info", url: "https://data-api.binance.vision/api/v3/exchangeInfo", observed_at: "2026-07-25T12:00:00Z", identity: "1".repeat(64) }],
      preview: { preview_id: "6".repeat(64), source_objects: 14, estimated_download_bytes: 123456789, estimated_storage_bytes: 234567890, pending_partitions: 0, verified_partitions: 1, symbols: [] },
      datasets: ["BTCEUR"].map((symbol, index) => ({
        symbol,
        dataset_id: `${index + 1}`.repeat(64),
        quote_asset: "EUR",
        display_order: index + 1,
        coverage: {
          first_date: "2022-01-01",
          last_date: "2026-07-21",
          intervals: ["1d", "1h", "1m", "5m"],
          known_gap_dates: [],
          evidence_urls: [`https://data.binance.vision/coverage/${symbol}`],
        },
        verified_ranges: [{
          start: "2022-01-01T00:00:00Z",
          end: "2026-07-22T00:00:00Z",
          start_open_price: "100.000000000000000000",
          end_close_price: "101.500000000000000000",
        }],
        analysis_ranges: [],
        total_rows: 2_000_000,
        stored_bytes: 654321,
        estimated_download_bytes: 0,
        estimated_additional_storage_bytes: 0,
        partitions: [],
        pending_partition_months: [],
      })),
      blocking_reasons: [],
    }),
  }));
}

const completedAdaptiveResult = {
  id: "adaptive-run-001",
  status: "completed",
  created_at: "2026-08-01T12:00:00Z",
  specification: {
    symbol: "BTCUSDT",
    grid: { adaptive: true, range_policy: "rolling", lookback: 40, atr_period: 14, atr_mult: 2.0, recenter_drift_frac: 0.25, levels: 12, spacing: "arithmetic" },
  },
  primary_result: { net_return: 0.02, final_equity: 10200, max_drawdown: -0.03, completed_trades: 8, fees_paid: 4, verdict: "Promising" },
  result: {
    symbol: "BTCUSDT",
    bars: 300,
    initial_cash: 10000,
    final_equity: 10200,
    fees_paid: 4,
    metrics: { total_return: 0.02, max_drawdown: -0.03, n_trades: 8, win_rate: 0.6 },
    verdict: { label: "Promising", tone: "good", score: 5, max_score: 7 },
    trades: [],
    simulation: { mode: "candle", canonical_core: false, venue_execution_proof: false, limitations: ["Normal orders become eligible only from the candle after they begin resting."] },
    adaptive_evidence: {
      adaptive: true,
      range_policy: "rolling",
      requested_configuration: { levels: 12, spacing: "arithmetic", direction: "neutral", lookback: 40, atr_period: 14, atr_mult: 2.0, recenter_drift_frac: 0.25 },
      effective_configuration: { levels: 12, spacing: "arithmetic", direction: "neutral", lookback: 40, atr_period: 14, atr_mult: 2.0, recenter_drift_frac: 0.25 },
      warm_up: { lookback: 40, atr_period: 14, first_epoch_bar_index: 39 },
      initial_epoch: { epoch_index: 0, bar_index: 39, timestamp: "2026-08-01T00:39:00Z", reason: "initial", lower: 95.0, upper: 105.0, levels: 12, previous_lower: null, previous_upper: null, cancelled_order_tags: [] },
      epochs: [
        { epoch_index: 0, bar_index: 39, timestamp: "2026-08-01T00:39:00Z", reason: "initial", lower: 95.0, upper: 105.0, levels: 12, previous_lower: null, previous_upper: null, cancelled_order_tags: [] },
        { epoch_index: 1, bar_index: 150, timestamp: "2026-08-01T02:30:00Z", reason: "recenter", lower: 101.0, upper: 111.0, levels: 12, previous_lower: 95.0, previous_upper: 105.0, cancelled_order_tags: ["rung-3", "rung-4"] },
      ],
      recenter_events: [
        { epoch_index: 1, bar_index: 150, timestamp: "2026-08-01T02:30:00Z", reason: "recenter", lower: 101.0, upper: 111.0, levels: 12, previous_lower: 95.0, previous_upper: 105.0, cancelled_order_tags: ["rung-3", "rung-4"] },
      ],
      recenter_count: 1,
      message: "Adaptive policy enabled; 1 recenter event(s) occurred, each cancelling the prior grid-plan epoch and replacing it with a new range and orders.",
      provenance: { computed: true, source: "gridlab.strategy.grid.GridStrategy (real bar-by-bar execution)", no_lookahead: "Range/ATR/rolling indicators are computed from a pandas rolling/EMA/ATR window that only reads candles at or before the current index." },
      candidate_eligible: false,
      candidate_eligibility_reason: "A single ad hoc Studio backtest — fixed or adaptive — is exploratory evidence only.",
    },
  },
};

test("operator configures, validates, and runs an adaptive-grid synthetic backtest with real evidence rendering", async ({ page }) => {
  await routeEurCatalog(page);
  await routeProductionPanel(page);
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });

  let capturedGrid: Record<string, unknown> | undefined;
  await page.route("**/api/studio/experiments/jobs", (route) => {
    if (route.request().method() !== "POST") {
      return route.fulfill({ contentType: "application/json", body: "[]" });
    }
    const body = route.request().postDataJSON();
    capturedGrid = body?.synthetic?.spec?.grid;
    return route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        id: "job-adaptive-001",
        status: "COMPLETED",
        created_at: "2026-08-01T12:00:00Z",
        updated_at: "2026-08-01T12:00:01Z",
        started_at: "2026-08-01T12:00:00Z",
        completed_at: "2026-08-01T12:00:01Z",
        elapsed_seconds: 1,
        progress: 100,
        phase: "SEALED",
        checkpoint: "sealed-result",
        worker_history: [{ phase: "SEALED", checkpoint: "sealed-result" }],
        error: null,
        run_kind: "synthetic",
        request: { run_kind: "synthetic", synthetic: body?.synthetic },
        identity: {
          code: "gridlab/ticket-41/experiments-job/v1",
          run_kind: "synthetic",
          configuration: "config",
          options: "options",
          dataset: "dataset",
          request: "request",
          cache_key: "cache",
        },
        performance_budget: { max_candles: 50000, max_range_days: 45, requested_candles: 300, requested_range_days: 0.2 },
        cache_hit: false,
        cached_from_job_id: null,
        result: completedAdaptiveResult,
      }),
    });
  });

  await page.goto("/studio/");
  await expect(page.getByRole("heading", { name: "Choose how you want to test the strategy" })).toBeVisible();

  await page.getByRole("button", { name: /experiment quickly with synthetic data/i }).click();
  await expect(page.getByText("Grid setup")).toBeVisible();

  // Fixed mode is the default and shows the classic bound fields.
  await expect(page.getByLabel("Lower bound")).toBeVisible();
  await expect(page.getByLabel("Upper bound")).toBeVisible();

  // Switch to adaptive with the keyboard (Tab + Space), proving keyboard accessibility.
  const adaptiveToggle = page.getByRole("radio", { name: /Adaptive grid/i });
  await adaptiveToggle.focus();
  await expect(adaptiveToggle).toBeFocused();
  await page.keyboard.press("Space");
  await expect(adaptiveToggle).toHaveAttribute("aria-checked", "true");

  await expect(page.getByLabel(/Range policy/i)).toBeVisible();
  await expect(page.getByLabel("Lower bound")).toHaveCount(0);
  await expect(page.getByLabel("Upper bound")).toHaveCount(0);
  await expect(page.getByText("Adaptive grids rebuild their operating range")).toBeVisible();

  // Invalid configuration (ATR period >= lookback) is blocked with a visible, accessible error.
  await page.getByLabel(/Range policy/i).selectOption("atr");
  await page.getByLabel(/^Lookback \(bars\)/i).fill("10");
  await page.getByLabel(/ATR period/i).fill("20");
  await page.getByRole("button", { name: "Run synthetic backtest" }).click();
  await expect(page.getByRole("alert").first()).toBeVisible();
  expect(capturedGrid).toBeUndefined();

  // Fix the configuration and submit for real.
  await page.getByLabel(/^Lookback \(bars\)/i).fill("40");
  await page.getByLabel(/ATR period/i).fill("14");
  await page.getByLabel(/Range policy/i).selectOption("rolling");
  await page.getByRole("button", { name: "Run synthetic backtest" }).click();

  await expect(page.getByRole("heading", { name: "BTCUSDT result" })).toBeVisible();
  expect(capturedGrid?.adaptive).toBe(true);
  expect(capturedGrid?.range_policy).toBe("rolling");
  expect(capturedGrid).not.toHaveProperty("lower");
  expect(capturedGrid).not.toHaveProperty("upper");

  await expect(page.getByText("Adaptive grid · Rolling range")).toBeVisible();
  await expect(page.getByText(/1 recenter event\(s\) occurred/)).toBeVisible();
  await expect(page.getByText("Not candidate-eligible")).toBeVisible();
  await page.getByText(/Show grid-plan epoch timeline/).click();
  await expect(page.getByText("Epoch 1 · Re-centre")).toBeVisible();
  await expect(page.getByRole("table", { name: /Grid-plan epoch history/i })).toBeVisible();

  expect(consoleErrors).toEqual([]);
});
