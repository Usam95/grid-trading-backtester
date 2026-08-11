import { expect, test } from "@playwright/test";

const archiveId = "7".repeat(64);
const datasetA = "2".repeat(64);
const datasetB = "3".repeat(64);
const rangeA = "5".repeat(64);
const rangeB = "6".repeat(64);
const rangeBValue = "2025-01-03T00:00:00Z|2025-01-04T00:00:00Z";

async function routeConfiguration(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/configuration", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      adaptation_modes: ["fixed", "legacy_price_drift", "regime_aware"],
      spacing: ["geometric", "arithmetic"],
      data_regimes: ["range", "trend", "random"],
      default_spec: {
        symbol: "ETHEUR",
        market_type: "spot",
        initial_cash: 10000,
        grid: { adaptation_mode: "fixed" },
      },
      regime_defaults: {
        schema_version: "regime-adaptation-config/v2",
        adaptation_mode: "regime_aware",
        range_policy: "rolling",
        range_lookback_bars: 100,
        range_atr_multiplier: 2,
        spacing_atr_multiplier: 1.5,
        indicators: {
          schema_version: "regime-indicators/v2",
          fast_ema_period: 40,
          slow_ema_period: 80,
          ema_slope_lookback: 8,
          rsi_period: 14,
          rsi_trend_up_threshold: 60,
          rsi_trend_down_threshold: 40,
          adx_period: 14,
          adx_trend_enter_threshold: 25,
          adx_trend_exit_threshold: 20,
          atr_period: 14,
          volatility_window: 96,
          high_volatility_enter_percentile: 0.8,
          high_volatility_exit_percentile: 0.65,
          high_volatility_atr_pct_threshold: 0.01,
        },
        gates: {
          schema_version: "regime-gates/v3",
          persistence_bars: 3,
          minimum_epoch_age_bars: 2,
          cooldown_bars: 1,
          minimum_center_shift_atr: 0.2,
          minimum_range_width_change_fraction: 0.2,
        },
        action_policy: {
          schema_version: "regime-action-policy/v1",
          range_normal_allowed_actions: ["hold", "place_grid"],
          range_high_volatility_allowed_actions: ["hold"],
          trend_up_allowed_actions: ["hold", "reduce_only_sell"],
          trend_down_allowed_actions: ["hold", "reduce_only_sell"],
          uncertain_allowed_actions: ["hold"],
        },
        fingerprint: "f".repeat(64),
      },
    }),
  }));
}

async function routeArchive(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/archives/binance/eur?refresh=*", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: archiveId,
      status: "ready",
      retrieved_at: "2026-08-01T12:00:00Z",
      quote_asset: "EUR",
      interval: "1m",
      symbols: ["ETHEUR", "BTCEUR"],
      sources: [],
      preview: {
        preview_id: "6".repeat(64),
        source_objects: 2,
        estimated_download_bytes: 0,
        estimated_storage_bytes: 0,
        pending_partitions: 0,
        verified_partitions: 2,
        symbols: [],
      },
      datasets: [
        {
          symbol: "ETHEUR",
          dataset_id: datasetA,
          quote_asset: "EUR",
          display_order: 1,
          coverage: {
            first_date: "2025-01-01",
            last_date: "2026-07-21",
            intervals: ["1m"],
            known_gap_dates: [],
            evidence_urls: [],
          },
          verified_ranges: [{
            start: "2025-01-01T00:00:00Z",
            end: "2025-01-02T00:00:00Z",
            identity: rangeA,
            start_open_price: "111.000000000000000000",
            end_close_price: "118.500000000000000000",
          }],
          analysis_ranges: [{
            start: "2025-01-01T00:00:00Z",
            end: "2025-01-02T00:00:00Z",
            identity: rangeA,
            start_open_price: "111.000000000000000000",
            end_close_price: "118.500000000000000000",
          }],
          total_rows: 1440,
          stored_bytes: 654321,
          estimated_download_bytes: 0,
          estimated_additional_storage_bytes: 0,
          partitions: [],
          pending_partition_months: [],
        },
        {
          symbol: "BTCEUR",
          dataset_id: datasetB,
          quote_asset: "EUR",
          display_order: 2,
          coverage: {
            first_date: "2025-01-01",
            last_date: "2026-07-21",
            intervals: ["1m"],
            known_gap_dates: [],
            evidence_urls: [],
          },
          verified_ranges: [{
            start: "2025-01-03T00:00:00Z",
            end: "2025-01-04T00:00:00Z",
            identity: rangeB,
            start_open_price: "211.000000000000000000",
            end_close_price: "218.500000000000000000",
          }],
          analysis_ranges: [{
            start: "2025-01-03T00:00:00Z",
            end: "2025-01-04T00:00:00Z",
            identity: rangeB,
            start_open_price: "211.000000000000000000",
            end_close_price: "218.500000000000000000",
          }],
          total_rows: 1440,
          stored_bytes: 654322,
          estimated_download_bytes: 0,
          estimated_additional_storage_bytes: 0,
          partitions: [],
          pending_partition_months: [],
        },
      ],
      blocking_reasons: [],
    }),
  }));
}

async function routeSelection(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/gridlab/datasets/selection", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      actual_admitted_bytes: 654321,
      archive_sync: {
        list_jobs_path: "/api/studio/archives/binance/eur/synchronize/jobs",
        create_job_path: "/api/studio/archives/binance/eur/synchronize/jobs",
        create_symbol_job_path: "/api/studio/archives/binance/eur/synchronize/jobs?symbol=ETHEUR",
      },
      blocking_reasons: [],
      browser: {
        archive_id: archiveId,
        status: "ready",
        retrieved_at: "2026-08-01T12:00:00Z",
        symbols: ["ETHEUR", "BTCEUR"],
        blocking_reasons: [],
        datasets: [],
      },
      dataset: null,
      dataset_identity: datasetB,
      estimated_pending_download_bytes: 0,
      estimated_pending_storage_bytes: 0,
      range_identity: rangeB,
      readiness: "ready",
      selected_range: {
        start: "2025-01-03T00:00:00Z",
        end: "2025-01-04T00:00:00Z",
        identity: rangeB,
        start_open_price: "211.000000000000000000",
        end_close_price: "218.500000000000000000",
      },
      strict_replay: true,
    }),
  }));
}

async function routeExperiments(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/datasets", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      archive_id: archiveId,
      status: "ready",
      retrieved_at: "2026-08-01T12:00:00Z",
      symbols: ["ETHEUR"],
      blocking_reasons: [],
      datasets: [{
        symbol: "ETHEUR",
        dataset_id: datasetA,
        quote_asset: "EUR",
        interval: "1m",
        coverage: {
          first_date: "2025-01-01",
          last_date: "2026-07-21",
          intervals: ["1m"],
          known_gap_dates: [],
          evidence_urls: [],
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
          identity: rangeA,
        }],
        verified_ranges: [{
          start: "2025-01-01T00:00:00Z",
          end: "2025-01-02T00:00:00Z",
          start_open_price: "111.000000000000000000",
          end_close_price: "118.500000000000000000",
          identity: rangeA,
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
        archive_id: archiveId,
        freshness: "2026-08-01T12:00:00Z",
      }],
    }),
  }));
  await page.route("**/api/studio/experiments/jobs", (route) => {
    if (route.request().method() === "GET") {
      return route.fulfill({ contentType: "application/json", body: "[]" });
    }
    if (route.request().method() === "POST") {
      return route.fulfill({
        status: 202,
        contentType: "application/json",
        body: JSON.stringify({
          id: "job-001",
          status: "COMPLETED",
          created_at: "2026-08-01T12:00:00Z",
          updated_at: "2026-08-01T12:00:01Z",
          started_at: "2026-08-01T12:00:00Z",
          completed_at: "2026-08-01T12:00:01Z",
          elapsed_seconds: 1,
          progress: 100,
          phase: "SEALED",
          checkpoint: "sealed-result",
          worker_history: [],
          error: null,
          run_kind: "synthetic",
          request: { run_kind: "synthetic", synthetic: route.request().postDataJSON()?.synthetic },
          identity: {
            code: "gridlab/ticket-41/experiments-job/v1",
            run_kind: "synthetic",
            configuration: "config",
            options: "options",
            dataset: "dataset",
            request: "request",
            cache_key: "cache",
          },
          performance_budget: {
            max_candles: 50000,
            max_range_days: 45,
            requested_candles: 300,
            requested_range_days: 0.2,
          },
          cache_hit: false,
          cached_from_job_id: null,
          result: {
            id: "run-001",
            status: "completed",
            created_at: "2026-08-01T12:00:01Z",
            specification: { symbol: "ETHUSDT" },
            primary_result: {
              net_return: 0.01,
              final_equity: 10100,
              max_drawdown: -0.01,
              completed_trades: 2,
              fees_paid: 1,
              verdict: "Promising",
            },
            result: {
              symbol: "ETHUSDT",
              bars: 300,
              initial_cash: 10000,
              final_equity: 10100,
              fees_paid: 1,
              metrics: {
                total_return: 0.01,
                max_drawdown: -0.01,
                n_trades: 2,
                win_rate: 0.5,
              },
              verdict: { label: "Promising", tone: "good", score: 5, max_score: 7 },
              trades: [],
              simulation: {
                mode: "candle",
                canonical_core: false,
                venue_execution_proof: false,
                limitations: ["Normal orders become eligible only from the candle after they begin resting."],
              },
            },
          },
        }),
      });
    }
    return route.fallback();
  });
}

async function routeConfigurationPreview(page: import("@playwright/test").Page, datasetId: string, rangeId: string) {
  await page.route("**/api/studio/gridlab/runs/preview", (route) => route.fulfill({
    contentType: "application/json",
    body: JSON.stringify({
      submitted_identity: "9".repeat(64),
      effective_identity: "8".repeat(64),
      submitted: { symbol: "ETHEUR", adaptation_mode: "fixed" },
      effective: {
        symbol: "ETHEUR",
        adaptation_mode: "fixed",
        market_type: "spot",
        initial_cash: 10000,
        dataset_identity: datasetId,
        range_identity: rangeId,
      },
    }),
  }));
}

async function routeRunJob(page: import("@playwright/test").Page) {
  await page.route("**/api/studio/gridlab/runs", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    const request = route.request().postDataJSON();
    return route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({
        id: "keyboard-job-001",
        status: "COMPLETED",
        created_at: "2026-08-01T12:00:00Z",
        updated_at: "2026-08-01T12:00:01Z",
        started_at: "2026-08-01T12:00:00Z",
        completed_at: "2026-08-01T12:00:01Z",
        elapsed_seconds: 1,
        progress: 100,
        phase: "SEALED",
        checkpoint: "sealed-result",
        worker_history: [],
        error: null,
        request,
        identity: {
          code: "gridlab-run/v1",
          configuration: "c".repeat(64),
          dataset: datasetB,
          request: "r".repeat(64),
          cache_key: "k".repeat(64),
        },
        cache_hit: false,
        cached_from_job_id: null,
        result: null,
      }),
    });
  });
}

test("Grid Lab view reaches symbol and range selection", async ({ page }) => {
  await routeConfiguration(page);
  await routeArchive(page);
  await routeSelection(page);
  await routeConfigurationPreview(page, datasetB, rangeB);

  await page.goto("/studio/#/research/grid-lab");

  await expect(page.locator("#grid-lab-heading")).toBeVisible();
  await page.getByLabel("Symbol").selectOption(datasetB);
  await expect(page.getByLabel("Verified range")).toHaveValue(rangeBValue);
  await expect(page.getByText("Readiness", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Review run configuration" })).toBeEnabled();

  await page.getByRole("button", { name: "Review run configuration" }).click();
  await expect(page.getByRole("heading", { name: "Effective run basis" })).toBeVisible();
  await page.getByText("View raw request JSON").click();
  const payloadPre = page.locator("details", { hasText: "View raw request JSON" }).locator("pre");
  await expect(payloadPre).toContainText('"dataset_identity"');
  await expect(payloadPre).toContainText(datasetB);
});

test("Grid Lab workflow is operable with keyboard-only navigation", async ({ page }) => {
  await routeConfiguration(page);
  await routeArchive(page);
  await routeSelection(page);
  await routeConfigurationPreview(page, datasetB, rangeB);
  await routeRunJob(page);

  await page.goto("/studio/#/research/grid-lab");
  await expect(page.locator("#grid-lab-heading")).toBeVisible();

  // Start at the document body and walk the real page tab order to the form.
  const tabUntil = async (predicate: (active: { id: string; text: string }) => boolean) => {
    for (let index = 0; index < 80; index += 1) {
      await page.keyboard.press("Tab");
      const active = await page.evaluate(() => {
        const element = document.activeElement as HTMLElement | null;
        return { id: element?.id ?? "", text: element?.textContent?.trim() ?? "" };
      });
      if (predicate(active)) return active;
    }
    throw new Error("Keyboard tab order did not reach the expected control");
  };

  await tabUntil((active) => active.id === "grid-lab-symbol");
  await expect(page.locator(":focus")).toHaveAttribute("id", "grid-lab-symbol");
  await page.keyboard.press("ArrowDown");
  await expect(page.getByLabel("Symbol")).toHaveValue(datasetB);

  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveAttribute("id", "grid-lab-range");
  await expect(page.getByLabel("Verified range")).toHaveValue(rangeBValue);

  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveAttribute("type", "checkbox");
  await page.keyboard.press("Space");
  await expect(page.locator(":focus")).not.toBeChecked();
  await page.keyboard.press("Space");
  await expect(page.locator(":focus")).toBeChecked();

  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveText(/Technical details/);
  await page.keyboard.press("Enter");
  await expect(page.locator("details.disclosure-section").first()).toHaveAttribute("open", "");

  // The first radio is fixed; native radio-group arrows move and select.
  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveAttribute("id", "adaptation-mode-fixed");
  await page.keyboard.press("ArrowDown");
  await expect(page.locator("#adaptation-mode-legacy_price_drift")).toBeChecked();
  await expect(page.locator(":focus")).toHaveAttribute("id", "adaptation-mode-legacy_price_drift");

  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveRole("button", { name: "Review run configuration" });
  await expect(page.getByRole("button", { name: "Review run configuration" })).toBeEnabled();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Effective run basis" })).toBeVisible();

  const runButton = page.getByRole("button", { name: "Run backtest" });
  await expect(runButton).toBeEnabled();
  await page.keyboard.press("Tab");
  await expect(page.locator(":focus")).toHaveText("Run backtest");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Durable job status" })).toBeVisible();
  await expect(page.locator('[aria-live="polite"][role="status"]')).toContainText("keyboard-job-001");
});

test("Grid Lab remains usable without page overflow at 200% zoom-equivalent width", async ({ page }) => {
  await routeConfiguration(page);
  await routeArchive(page);
  await routeSelection(page);
  await routeConfigurationPreview(page, datasetB, rangeB);

  // 640px approximates 200% zoom on a 1280px-wide laptop viewport.
  await page.setViewportSize({ width: 640, height: 480 });
  await page.goto("/studio/#/research/grid-lab");
  await expect(page.locator("#grid-lab-heading")).toBeVisible();

  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.clientWidth);

  const reviewButton = page.getByRole("button", { name: "Review run configuration" });
  await expect(reviewButton).toBeEnabled();
  const reviewBox = await reviewButton.boundingBox();
  expect(reviewBox).not.toBeNull();
  expect(reviewBox!.x).toBeGreaterThanOrEqual(0);
  expect(reviewBox!.x + reviewBox!.width).toBeLessThanOrEqual(640);

  await reviewButton.press("Enter");
  await expect(page.getByRole("heading", { name: "Effective run basis" })).toBeVisible();
  await page.getByText("View raw request JSON").press("Enter");
  const payloadDetails = page.locator("details", { hasText: "View raw request JSON" });
  await expect(payloadDetails).toHaveAttribute("open", "");
  const payloadPre = payloadDetails.locator("pre");
  await expect(payloadPre).toBeVisible();

  // The raw JSON block must be internally scrollable rather than forcing the
  // whole document to overflow horizontally once expanded.
  // The raw JSON block must be internally scrollable rather than forcing the
  // whole document to overflow horizontally once expanded.
  const overflowAfterExpand = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(overflowAfterExpand.scrollWidth).toBeLessThanOrEqual(overflowAfterExpand.clientWidth);
});

test("Experiments tab remains reachable and the synthetic action still works", async ({ page }) => {
  await routeConfiguration(page);
  await routeArchive(page);
  await routeExperiments(page);

  await page.goto("/studio/");
  await expect(page.getByRole("link", { name: "Experiments", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Experiments", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Choose how you want to test the strategy" })).toBeVisible();

  await page.getByRole("button", { name: /experiment quickly with synthetic data/i }).click();
  await page.getByLabel("Symbol", { exact: true }).fill("ETHUSDT");
  await page.getByLabel("Synthetic bars").fill("300");
  await page.getByRole("button", { name: "Run synthetic backtest" }).click();

  await expect(page.getByRole("heading", { name: "ETHUSDT result" })).toBeVisible();
});

test("Grid Lab does not scroll horizontally at 320px and exposes a balanced three-column mode toggle when wide", async ({ page }) => {
  await routeConfiguration(page);
  await routeArchive(page);
  await routeSelection(page);
  await routeConfigurationPreview(page, datasetB, rangeB);

  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto("/studio/#/research/grid-lab");
  await expect(page.locator("#grid-lab-heading")).toBeVisible();

  const modeToggle = page.locator(".grid-mode-toggle");
  const wideColumnCount = await modeToggle.evaluate((node) => new Set(
    Array.from(node.children).map((child) => (child as HTMLElement).getBoundingClientRect().top),
  ).size);
  expect(wideColumnCount).toBe(1); // all three options share one row at desktop width

  await page.setViewportSize({ width: 320, height: 720 });
  await expect(page.locator("#grid-lab-heading")).toBeVisible();

  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.clientWidth);

  const narrowColumnCount = await modeToggle.evaluate((node) => new Set(
    Array.from(node.children).map((child) => (child as HTMLElement).getBoundingClientRect().top),
  ).size);
  expect(narrowColumnCount).toBe(3); // collapses to a single column at 320px
});
