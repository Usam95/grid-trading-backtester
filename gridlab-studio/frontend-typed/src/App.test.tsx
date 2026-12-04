import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { App, researchV2Href } from "./App";
import type {
  BinanceEurResearchCatalog,
  CanonicalAdaptivePresentation,
  DatasetBrowserResponse,
  ExperimentsJob,
  ExperimentsJobRequest,
  FrozenProductionPanel,
  OperatorControlsPresentation,
  PanelRobustnessJob,
  ResearchJob,
  ResearchPort,
  SafetyPosturePresentation,
  StudioBacktestRun,
  StudioConfiguration,
} from "./research/port";

const eurSymbols = [
  "ADAEUR", "APTEUR", "ATOMEUR", "AVAXEUR", "BCHEUR", "BNBEUR", "BTCEUR",
  "DOGEEUR", "DOTEUR", "EGLDEUR", "ETHEUR", "ICPEUR", "LINKEUR", "LTCEUR",
  "NEAREUR", "PEPEEUR", "POLEUR", "RENDEREUR", "SEUR", "SHIBEUR", "SOLEUR",
  "SUIEUR", "TRXEUR", "VETEUR", "WINEUR", "WLDEUR", "WLFIEUR", "XLMEUR",
  "XRPEUR",
];

const catalog: BinanceEurResearchCatalog = {
  catalog_id: "9".repeat(64),
  retrieved_at: "2026-07-23T12:00:00Z",
  quote_asset: "EUR",
  filters: [
    "production_and_testnet",
    "TRADING",
    "spot_allowed",
    "LIMIT_MAKER",
    "quote_asset=EUR",
  ],
  sources: [
    {
      environment: "production",
      url: "https://data-api.binance.vision/api/v3/exchangeInfo",
      server_time: "2026-07-23T12:00:00Z",
    },
    {
      environment: "testnet",
      url: "https://testnet.binance.vision/api/v3/exchangeInfo",
      server_time: "2026-07-23T12:00:00Z",
    },
  ],
  symbols: eurSymbols.map((symbol, index) => ({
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
      first_date: symbol === "ETHEUR" ? "2020-01-01" : "2022-01-01",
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
      median_daily_quote_volume: String(30_000_000 - index * 100_000),
      median_daily_trade_count: String(20_000 - index * 100),
      annualized_realized_volatility: "0.42",
      current_spread_bps: symbol === "ETHEUR" ? "1.75" : "2.5",
      current_trade_count: 25_000 - index * 100,
    },
    liquidity_rank: index + 1,
  })),
};

const completedRun: StudioBacktestRun = {
  id: "run-typed-001",
  status: "completed",
  created_at: "2026-07-19T12:00:00Z",
  specification: { symbol: "ETHUSDT" },
  primary_result: {
    net_return: 0.0312,
    final_equity: 10312,
    max_drawdown: -0.018,
    completed_trades: 42,
    fees_paid: 14.2,
    verdict: "Strong",
  },
  result: {
    symbol: "ETHUSDT",
    bars: 300,
    initial_cash: 10000,
    final_equity: 10312,
    fees_paid: 14.2,
    metrics: {
      total_return: 0.0312,
      max_drawdown: -0.018,
      n_trades: 42,
      win_rate: 0.62,
    },
    verdict: { label: "Strong", tone: "good", score: 6, max_score: 7 },
    trades: [],
    simulation: {
      mode: "candle",
      canonical_core: false,
      venue_execution_proof: false,
      limitations: [
        "Normal orders become eligible only from the candle after they begin resting.",
      ],
    },
  },
};

const preview = {
  preview_id: "a".repeat(64),
  venue: "binance" as const,
  market: "spot-production-archive" as const,
  symbol: "ETHEUR",
  interval: "1m" as const,
  start: "2025-01-01T00:00:00Z",
  end: "2025-01-02T00:00:00Z",
  estimated_bytes: 123456,
  limits: { max_days: 7, max_objects: 7, max_bytes: 268435456 },
  catalog_identity: catalog.catalog_id,
  symbol_metadata: { base_asset: "ETH", quote_asset: "EUR", liquidity_rank: 11 },
  sources: [{
    date: "2025-01-01",
    url: "https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2025-01-01.zip",
    checksum_url: "https://data.binance.vision/data/spot/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2025-01-01.zip.CHECKSUM",
    expected_sha256: "b".repeat(64),
    estimated_bytes: 123456,
  }],
};

const manifest = {
  dataset_id: "c".repeat(64),
  manifest_sha256: "8".repeat(64),
  history_environment: "production" as const,
  source_provider: "official Binance public archive",
  quality: { rows: 1440, gaps: 0, duplicates: 0, out_of_order: 0, invalid_records: 0 },
  normalization: { sha256: "d".repeat(64), candle_sequence_sha256: "e".repeat(64) },
  catalog_identity: catalog.catalog_id,
  symbol_metadata: { base_asset: "ETH", quote_asset: "EUR", liquidity_rank: 11 },
};

const panel: FrozenProductionPanel = {
  archive_id: "7".repeat(64),
  status: "ready",
  retrieved_at: "2026-07-25T12:00:00Z",
  quote_asset: "EUR",
  interval: "1m",
  symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR", "PEPEEUR", "BNBEUR", "DOGEEUR", "XLMEUR", "LTCEUR"],
  sources: [{
    kind: "production_exchange_info",
    url: "https://data-api.binance.vision/api/v3/exchangeInfo",
    observed_at: "2026-07-25T12:00:00Z",
    identity: "1".repeat(64),
  }],
  preview: {
    preview_id: "6".repeat(64),
    source_objects: 14,
    estimated_download_bytes: 123456789,
    estimated_storage_bytes: 234567890,
    pending_partitions: 0,
    verified_partitions: 22,
    symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR", "PEPEEUR", "BNBEUR", "DOGEEUR", "XLMEUR", "LTCEUR"].map((symbol, index) => ({
      symbol,
      dataset_id: `${index + 1}`.repeat(64),
      first_available_date: "2021-01-01",
      last_available_date: "2026-07-21",
      pending_partitions: 0,
      missing_source_objects: 0,
      estimated_download_bytes: 0,
      estimated_storage_bytes: 0,
      plans: [],
    })),
  },
  datasets: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR", "ADAEUR", "PEPEEUR", "BNBEUR", "DOGEEUR", "XLMEUR", "LTCEUR"].map((symbol, index) => ({
    symbol,
    dataset_id: `${index + 1}`.repeat(64),
    quote_asset: "EUR" as const,
    display_order: index + 1,
    coverage: {
      first_date: index === 0 ? "2020-01-01" : "2022-01-01",
      last_date: "2026-07-21",
      intervals: ["1d", "1h", "1m", "5m"],
      known_gap_dates: [],
      evidence_urls: [`https://data.binance.vision/coverage/${symbol}`],
    },
    verified_ranges: index === 1 ? [{
      start: "2022-01-01T00:00:00Z",
      end: "2024-01-01T00:00:00Z",
      start_open_price: "110.000000000000000000",
      end_close_price: "115.500000000000000000",
    }, {
      start: "2025-01-01T00:00:00Z",
      end: "2026-07-22T00:00:00Z",
      start_open_price: "111.000000000000000000",
      end_close_price: "118.500000000000000000",
    }] : [{
      start: "2022-01-01T00:00:00Z",
      end: "2026-07-22T00:00:00Z",
      start_open_price: "100.000000000000000000",
      end_close_price: "101.500000000000000000",
    }],
    analysis_ranges: index === 1 ? [{
      start: "2022-01-01T00:00:00Z",
      end: "2024-01-01T00:00:00Z",
      start_open_price: "110.000000000000000000",
      end_close_price: "115.500000000000000000",
    }, {
      start: "2025-01-01T00:00:00Z",
      end: "2026-07-22T00:00:00Z",
      start_open_price: "111.000000000000000000",
      end_close_price: "118.500000000000000000",
    }] : [{
      start: "2022-01-01T00:00:00Z",
      end: "2026-07-22T00:00:00Z",
      start_open_price: "100.000000000000000000",
      end_close_price: "101.500000000000000000",
    }],
    total_rows: 2_000_000 + index,
    stored_bytes: 654321 + index,
    estimated_download_bytes: index === 0 ? 12345 : 0,
    estimated_additional_storage_bytes: index === 0 ? 6789 : 0,
    partitions: [{
      schema_version: "gridlab.production-archive-partition.v1",
      archive_id: "7".repeat(64),
      dataset_id: `${index + 1}`.repeat(64),
      symbol,
      quote_asset: "EUR" as const,
      interval: "1m" as const,
      month: "2026-07",
      coverage_start: "2026-07-01T00:00:00Z",
      coverage_end: "2026-07-22T00:00:00Z",
      source_kind: "daily_archives_current_month" as const,
      row_count: 30240,
      ordering: ["open_time", "source_sha256", "source_row"],
      normalization_identity: "gridlab.binance-eur-production-monthly-partition.v1",
      normalized_sha256: "d".repeat(64),
      source_urls: [`https://data.binance.vision/data/spot/daily/klines/${symbol}/1m/${symbol}-1m-2026-07-21.zip`],
      source_checksums: ["3".repeat(64)],
      timestamp_units: ["microseconds"],
      source_evidence: [],
      quality: { rows: 30240, gaps: 0, duplicates: 0, out_of_order: 0, invalid_records: 0 },
      schema: [],
      verification_status: "verified" as const,
      active: true,
      gap_findings: [],
      correction_findings: [],
      sequence_sha256: "e".repeat(64),
      partition_id: `${index + 2}`.repeat(64),
      path: `C:\\repo\\${symbol}\\data.parquet`,
      manifest_path: `C:\\repo\\${symbol}\\manifest.json`,
      byte_size: 654321 + index,
      manifest_identity: "5".repeat(64),
    }],
    pending_partition_months: [],
  })),
  blocking_reasons: [],
};

const productionRun: StudioBacktestRun = {
  ...completedRun,
  id: "run-production-001",
  specification: {
    symbol: "ETHEUR",
    market_type: "spot",
    initial_cash: 10000,
    grid: {
      levels: 12,
      lower: 102.12,
      upper: 119.88,
      spacing: "arithmetic",
      direction: "neutral",
      adaptive: false,
      stop_loss_frac: 0.12,
    },
    sizing: { mode: "fixed_quote", value: 80 },
    fees: { maker: 0.001, taker: 0.001 },
    data: { kind: "manifested_parquet", dataset_id: panel.datasets[1].dataset_id },
    n_trials: 1,
  },
  result: {
    ...completedRun.result,
    symbol: "ETHEUR",
    bars: 1440,
    series: {
      x: [0, 1, 2, 3, 4, 5],
      timestamps: [
        "2025-01-01T00:00:00Z",
        "2025-01-01T04:00:00Z",
        "2025-01-01T08:00:00Z",
        "2025-01-01T12:00:00Z",
        "2025-01-01T16:00:00Z",
        "2025-01-01T20:00:00Z",
      ],
      price: [111, 112.4, 109.8, 115.1, 117.2, 118.5],
      equity: [10000, 10010, 10005, 10120, 10210, 10312],
      drawdown: [0, -0.002, -0.004, -0.001, -0.0005, -0.0018],
    },
    grid: {
      lower: 102.12,
      upper: 119.88,
      center: 111,
      spacing: "arithmetic",
      direction: "neutral",
      adaptive: false,
      source: "static",
      levels: [102.12, 106.56, 111.0, 115.44, 119.88],
    },
    trades: [{
      side: "LONG",
      qty: 0.72,
      entry_price: 109.8,
      exit_price: 117.2,
      pnl: 5.32,
      return_pct: 0.067,
      bars_held: 2,
      opened_at: "2025-01-01T08:00:00Z",
      closed_at: "2025-01-01T16:00:00Z",
      exit_reason: "limit",
      entry_x: 2,
      exit_x: 4,
    }],
  },
  provenance: {
    dataset_id: panel.datasets[1].dataset_id,
    manifest_identity: "8".repeat(64),
    source_provider: "official Binance public archive",
    history_environment: "production",
    testnet_history_used: false,
    symbol: "ETHEUR",
    interval: "1m",
    requested_start: "2025-01-01T00:00:00Z",
    requested_end: "2025-01-02T00:00:00Z",
    retrieved_at: "2026-07-21T12:00:00Z",
    source_urls: ["https://data.binance.vision/data/spot/daily/klines/ETHEUR/1m/ETHEUR-1m-2025-01-01.zip"],
    normalized_sha256: "d".repeat(64),
    candle_sequence_sha256: "e".repeat(64),
    backtest_fingerprint: "f".repeat(64),
    catalog_identity: catalog.catalog_id,
    candle_count: 1440,
    coverage: {
      first_verified_open_time: "2025-01-01T00:00:00Z",
      last_verified_open_time: "2025-01-01T23:59:00Z",
    },
    partition_identities: [panel.datasets[1].partitions[0].partition_id],
    quote_asset: "EUR",
  },
};

const zeroTradeProductionRun: StudioBacktestRun = {
  ...productionRun,
  id: "run-production-zero-001",
  primary_result: {
    net_return: 0,
    final_equity: 10000,
    max_drawdown: 0,
    completed_trades: 0,
    fees_paid: 0,
    verdict: "Weak",
  },
  result: {
    ...productionRun.result,
    initial_cash: 10000,
    final_equity: 10000,
    fees_paid: 0,
    metrics: {
      ...productionRun.result.metrics,
      total_return: 0,
      max_drawdown: 0,
      n_trades: 0,
      win_rate: 0,
    },
    verdict: { label: "Weak", tone: "bad", score: 1, max_score: 7 },
    trades: [],
  },
};

function completedJob(
  runKind: ExperimentsJob["run_kind"],
  jobId: string,
  run: StudioBacktestRun,
  request: ExperimentsJob["request"],
): ExperimentsJob {
  return {
    id: jobId,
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
    run_kind: runKind,
    request,
    identity: {
      code: "gridlab/ticket-41/experiments-job/v1",
      run_kind: runKind,
      configuration: `${jobId}-configuration`,
      options: `${jobId}-options`,
      dataset: `${jobId}-dataset`,
      request: `${jobId}-request`,
      cache_key: `${jobId}-cache`,
    },
    performance_budget: {
      requested_candles: run.provenance?.candle_count ?? run.result.bars,
      requested_range_days: run.provenance ? 1 : 0.21,
    },
    cache_hit: false,
    cached_from_job_id: null,
    result: run,
  };
}

const completedSyntheticJob = completedJob(
  "synthetic",
  "job-synthetic-001",
  completedRun,
  {
    run_kind: "synthetic",
    synthetic: {
      spec: {
        symbol: "ETHUSDT",
        market_type: "spot",
        initial_cash: 10000,
        grid: {
          levels: 12,
          lower: 92,
          upper: 108,
          spacing: "arithmetic",
          direction: "neutral",
          adaptive: false,
          stop_loss_frac: 0.12,
        },
        sizing: { mode: "fixed_quote", value: 80 },
        fees: { maker: 0.001, taker: 0.001 },
        data: { kind: "synthetic", n: 300, start_price: 100, seed: 7, regime: "range" },
        n_trials: 1,
      },
      options: { include_trades: true, with_report: false },
    },
  } as ExperimentsJob["request"],
);

const completedProductionJob = completedJob(
  "production_archive",
  "job-production-001",
  productionRun,
  {
    run_kind: "production_archive",
    production_archive: {
      dataset_id: panel.datasets[1].dataset_id,
      start: "2025-01-01T00:00:00Z",
      end: "2026-07-22T00:00:00Z",
      spec: productionRun.specification,
      options: { include_trades: true, with_report: false },
    },
  } as ExperimentsJob["request"],
);

const runningProductionJob: ExperimentsJob = {
  ...completedProductionJob,
  status: "RUNNING",
  progress: 70,
  phase: "REPLAYING",
  completed_at: null,
  checkpoint: "canonical-replay",
  cache_hit: false,
  result: null,
};

const cancelledProductionJob: ExperimentsJob = {
  ...runningProductionJob,
  status: "CANCELLED",
  phase: "CANCELLED",
  checkpoint: "cancelled",
  completed_at: "2026-07-25T12:00:02Z",
};

// An in-flight job that this browser did NOT start (e.g. someone else's run, or
// an orphaned/stuck job that is the globally most-recently-updated row in the
// shared job store). It must never be presented as the current session's run.
const foreignQueuedJob: ExperimentsJob = {
  ...runningProductionJob,
  id: "job-foreign-queued-999",
  status: "QUEUED",
  phase: "QUEUED",
  progress: 0,
  checkpoint: "queued",
  worker_history: [{ phase: "QUEUED", checkpoint: "queued" }],
  completed_at: null,
  result: null,
};

const runningResearchJob: ResearchJob = {
  id: "research-job-001",
  status: "RUNNING",
  created_at: "2026-07-25T12:00:00Z",
  updated_at: "2026-07-25T12:00:01Z",
  progress: 40,
  phase: "SIMULATING",
  checkpoint: "mid-replay",
  worker_history: [{ phase: "SIMULATING", checkpoint: "mid-replay" }],
  error: null,
  request: {
    spec: {
      symbol: "BTCUSDT",
      market_type: "spot",
      quote_asset: "USDT",
      initial_cash: 10000,
      grid: {
        levels: 12,
        lower: 92,
        upper: 108,
        spacing: "arithmetic",
        direction: "neutral",
        adaptive: true,
        stop_loss_frac: 0.12,
      },
      sizing: { mode: "fixed_quote", value: 80 },
      fees: { maker: 0.001, taker: 0.001 },
      data: { kind: "synthetic", n: 300, start_price: 100, seed: 7, regime: "range" },
      n_trials: 1,
    },
    dataset_identity: "admitted-production:BTCUSDT",
    venue_rules_identity: "binance-spot-rules/v1",
    fee_identity: "maker:0.001;taker:0.001",
    execution_model_identity: "candle-conservative/v1",
    schema_identity: "studio-research-job/v1",
    seed: 7,
  },
  identity: {
    code: "gridlab/ticket-15/research-job/v1",
    configuration: "research-job-001-configuration",
    dataset: "research-job-001-dataset",
    venue_rules: "binance-spot-rules/v1",
    fees: "maker:0.001;taker:0.001",
    execution_model: "candle-conservative/v1",
    schema: "studio-research-job/v1",
    seed: "7",
    job: "research-job-001",
  },
  result: null,
};

const completedResearchJob: ResearchJob = {
  ...runningResearchJob,
  status: "COMPLETED",
  progress: 100,
  phase: "SEALED",
  checkpoint: "sealed-result",
  result: {
    net_return: 0.042,
    final_equity: 10420,
    max_drawdown: 0.03,
    fees_paid: 12.5,
    completed_cycles: 6,
    gates: [{ name: "correctness", outcome: "PASSED", reason: "Deterministic canonical result and invariant checks completed.", blocking: true }],
    visualization: {
      price: [],
      overlays: [{ event_id: "fill-1", kind: "fill", timestamp: "2026-07-25T12:00:00Z", label: "Cumulative execution fill", causal_event_ids: [], details: {} }],
      selected_event_id: null,
    },
    inventory_basis: "Grid inventory is allocation-owned net-long base exposure",
    capital_note: "250 USDT Azure MVP is a validation/learning vehicle",
  },
};

const configuration: StudioConfiguration = {
  default_spec: {
    symbol: "BTCUSDT",
    market_type: "spot",
    quote_asset: "USDT",
    initial_cash: 10000,
    grid: {
      levels: 12,
      lower: 92,
      upper: 108,
      spacing: "arithmetic",
      direction: "neutral",
      stop_loss_frac: 0.12,
    },
    sizing: { mode: "fixed_quote", value: 80 },
    fees: { maker: 0.001, taker: 0.001 },
    data: {
      kind: "synthetic",
      n: 300,
      start_price: 100,
      seed: 7,
      sigma: 0.012,
      regime: "range",
    },
    n_trials: 1,
  },
  adaptation_modes: ["fixed", "legacy_price_drift", "regime_aware"],
  spacing: ["geometric", "arithmetic"],
  data_regimes: ["range", "trend", "random"],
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
};

const identity = (character: string) => `sha256:${character.repeat(64)}`;
const ticket16Evidence = {
  schema: "walk-forward-return-activity-evidence/v1",
  summary: { fold_count: 8, linked_annualized_return: 0.071, drawdown: -0.018 },
  selection: { primary_path: "rolling_primary", expanding_influences_primary: false },
  methodology: {
    classifications: {
      frozen_configuration_historical_evaluation: "COMPUTED",
      genuine_fold_local_parameter_selection: "NOT_QUALIFIED",
      rolling_walk_forward_evaluation: "COMPUTED",
      expanding_window_sensitivity: "COMPUTED",
      development_search: "NOT_BOUND",
      independent_out_of_sample_evidence: "INELIGIBLE",
      locked_promotion_holdout: "SEALED_NOT_EVALUATED",
    },
    independent_oos_evidence: {
      classification: "not_independent_out_of_sample_evidence",
      eligible: false,
      evidence_path: "rolling_primary",
      selection_exposed: null,
      reason: "Ticket 16 parameter space has one frozen configuration.",
    },
    development_search: { status: "NOT_BOUND" },
    locked_promotion_holdout: { values_read: false, values_exposed: false },
    frozen_candidate_exposure: { direct_interval_overlap_count: 1, retrospective_selection_exposure_count: 8, unverified_fold_count: 0 },
  },
  folds: [{ fold: 1, training: { start: "2021-01-01", end_exclusive: "2023-01-01" }, test: { start: "2023-01-01", end_exclusive: "2023-04-01" }, results: { flow_adjusted_return: 0.01, completed_cycles: 4 }, reset_proof: { cross_fold_state_carried: false } }],
  identity: { artifact_id: identity("w"), report_id: identity("w") },
};

const datasetBrowser: DatasetBrowserResponse = {
  archive_id: panel.archive_id,
  status: "ready",
  retrieved_at: panel.retrieved_at,
  symbols: ["BTCEUR"],
  blocking_reasons: [],
  datasets: [{
    archive_id: panel.archive_id,
    blocking_reasons: [],
    coverage: panel.datasets[0].coverage,
    dataset_id: panel.datasets[0].dataset_id,
    freshness: panel.retrieved_at,
    interval: "1m",
    local_coverage: panel.datasets[0].coverage,
    estimated_download_bytes: panel.datasets[0].estimated_download_bytes,
    estimated_additional_storage_bytes: panel.datasets[0].estimated_additional_storage_bytes,
    partition_count: panel.datasets[0].partitions.length,
    partition_identities: panel.datasets[0].partitions.map((partition) => partition.partition_id),
    pending_partition_months: [],
    quality_findings: [],
    quote_asset: "EUR",
    readiness: "ready",
    stored_bytes: panel.datasets[0].stored_bytes,
    symbol: "BTCEUR",
    total_rows: panel.datasets[0].total_rows,
    validation: {
      blocked_partitions: 0,
      checks: ["1-minute timestamp continuity"],
      duplicates: 0,
      gaps: 0,
      invalid_records: 0,
      out_of_order: 0,
      rows: panel.datasets[0].total_rows,
      status: "verified",
      total_partitions: panel.datasets[0].partitions.length,
      verified_partitions: panel.datasets[0].partitions.length,
    },
    analysis_ranges: panel.datasets[0].analysis_ranges.map((range) => ({
      ...range,
      identity: "f".repeat(64),
    })),
    verified_ranges: panel.datasets[0].verified_ranges.map((range) => ({
      ...range,
      identity: "e".repeat(64),
    })),
  }],
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => {
    resolve = next;
  });
  return { promise, resolve };
}

const evidenceReadyConfiguration: StudioConfiguration = {
  ...configuration,
  default_spec: {
    ...configuration.default_spec,
    data: {
      kind: "dataframe",
      records: [{ timestamp: "2021-01-01T00:00:00Z", open: 100, high: 101, low: 99, close: 100, volume: 1 }],
    },
  },
};
// Mirrors the shape `panel_regime_adverse_evidence` actually returns. Keeping a
// stale shape here would let the Studio and the backend diverge silently, which
// is how the previous provenance rename went unnoticed.
const ticket17RequiredSections = [
  "panel.symbol_results",
  "methodology",
  "regimes.cells",
  "adaptation",
  "economics",
  "gates",
  "concentration",
  "stress",
  "invariants",
];
const ticket17Evidence = {
  schema: "panel-regime-adverse-evidence/v1",
  provenance: {
    computed: true,
    kind: "COMPUTED",
    computed_sections: ticket17RequiredSections,
    unverified_sections: [],
    required_sections: ticket17RequiredSections,
    headline: "Every reported value is computed from canonical engine executions.",
    detail: "Panel breadth comes from independent walk-forward executions per symbol.",
    tracking_ticket: null,
    dataset_identities: { BTCEUR: "dataset/v1:sha256:aa" },
    execution_budget: { measured_seconds: 61.2, synchronous_budget_seconds: 5, mode: "durable_job_required" },
  },
  identity: { artifact_id: identity("p"), report_id: identity("p") },
  methodology: {
    classifications: {
      frozen_configuration_historical_evaluation: "COMPUTED",
      genuine_fold_local_parameter_selection: "NOT_QUALIFIED",
      rolling_walk_forward_evaluation: "COMPUTED",
      expanding_window_sensitivity: "COMPUTED",
      development_search: "NOT_BOUND",
      independent_out_of_sample_evidence: "INELIGIBLE",
      locked_promotion_holdout: "SEALED_NOT_EVALUATED",
    },
    independent_oos_evidence: {
      classification: "not_independent_out_of_sample_evidence",
      eligible: false,
      evidence_path: "rolling_primary",
      selection_exposed: null,
      proposed_symbol: "BTCEUR",
      reason: "Ticket 17 has no backend-bound fold-local candidate pool.",
    },
    development_search: { status: "NOT_BOUND" },
    locked_promotion_holdout: { values_read: false, values_exposed: false },
    frozen_candidate_exposure: {
      BTCEUR: {
        direct_interval_overlap_count: 1,
        retrospective_selection_exposure_count: 8,
      },
    },
  },
  panel: { proposed_symbol: "BTCEUR", symbols: ["BTCEUR", "ETHEUR", "SOLEUR", "XRPEUR"], breadth_rule: { passed: true, symbols_passing: 4, required_symbols: 4 } },
  regimes: {
    cells: Array.from({ length: 9 }, (_, index) => (index < 7
      ? { cell: `UPTREND:CELL${index + 1}`, status: "VERIFIED", calendar_months: 4, flow_adjusted_return: 0.01, risk: { max_drawdown: -0.02 } }
      : { cell: `SIDEWAYS:CELL${index + 1}`, status: "INSUFFICIENT_COVERAGE", calendar_months: 0, flow_adjusted_return: null, risk: { max_drawdown: null }, reason: "the declared calendar contains no month classified into this cell" })),
    coverage_complete: false,
    coverage_note: "The declared calendar never entered every cell; unobserved cells report INSUFFICIENT_COVERAGE rather than a filled-in value.",
    analytical_cells_separate_from_adaptation_states: true,
  },
  adaptation: {
    states: [
      { state: "RANGE_NORMAL", covered: true },
      { state: "RANGE_HIGH_VOLATILITY", covered: false },
      { state: "TREND_UP", covered: true },
      { state: "TREND_DOWN", covered: true },
      { state: "UNCERTAIN", covered: true },
    ],
    downtrend_no_chase: { passed: true },
    uncertain_evidence_freeze: { passed: true },
  },
  stress: {
    settings: [
      { name: "fee", assumption: { description: "maker and taker fees multiplied by 5.0" }, result: 0.031, baseline_result: 0.036, within_risk: true, changed_execution_path: true },
      { name: "aggressive_execution_cost", assumption: { description: "strict penetration required" }, result: 0.029, baseline_result: 0.036, within_risk: true, changed_execution_path: true },
      { name: "participation_queue", assumption: { description: "per-bar fill capped" }, result: 0.024, baseline_result: 0.036, within_risk: true, changed_execution_path: true },
      { name: "latency", assumption: { description: "wick extremes are missed" }, result: 0.019, baseline_result: 0.036, within_risk: true, changed_execution_path: true },
      { name: "combined", assumption: { description: "all adverse assumptions applied together" }, result: 0.008, baseline_result: 0.036, within_risk: true, changed_execution_path: true },
    ],
    every_setting_changed_execution_path: true,
    settings_without_execution_change: [],
    combined: { positive: true, terminal_stop: false },
  },
  economics: { flow_adjusted_total_result: { value: 0.019 }, positive_realized_paired_cycle_evidence: { value: 0.011 }, buy_and_hold_base_appreciation: { value: 0.014 } },
  gates: { positive_regime_cells: { actual: 7, required: 5, passed: true }, sideways_aggregate: { passed: true } },
};

function completedPanelRobustnessJob(): PanelRobustnessJob {
  return {
    id: "panel-job-001",
    status: "COMPLETED",
    created_at: "2026-07-25T12:00:00Z",
    updated_at: "2026-07-25T12:00:05Z",
    started_at: "2026-07-25T12:00:00Z",
    completed_at: "2026-07-25T12:00:05Z",
    elapsed_seconds: 5,
    progress: 100,
    phase: "SEALED",
    checkpoint: "sealed-result",
    worker_history: [{ phase: "SEALED", checkpoint: "sealed-result" }],
    error: null,
    request: {
      base: {
        symbol: "ETHEUR",
        market_type: "spot",
        quote_asset: "EUR",
        initial_cash: 250,
        grid: {
          levels: 12,
          lower: 92,
          upper: 108,
          spacing: "arithmetic",
          direction: "neutral",
          adaptive: false,
          stop_loss_frac: 0.12,
        },
        sizing: { mode: "fixed_quote", value: 80 },
        fees: { maker: 0.001, taker: 0.001 },
        data: { kind: "synthetic", n: 300, start_price: 100, seed: 7, regime: "range" },
        n_trials: 1,
      },
      dataset_id: panel.datasets[1].dataset_id,
      start: "2025-01-01T00:00:00Z",
      end: "2026-07-22T00:00:00Z",
      analysis_interval: "1d",
    },
    identity: {
      code: "gridlab/ticket-46/panel-robustness-job/v1",
      configuration: "sha256:" + "a".repeat(64),
      contract: "sha256:" + "b".repeat(64),
      request: "sha256:" + "c".repeat(64),
      proposed_dataset: panel.datasets[1].dataset_id,
      cache_key: "sha256:" + "d".repeat(64),
    },
    cache_hit: false,
    cached_from_job_id: null,
    result: ticket17Evidence,
  };
}

function runningPanelRobustnessJob(): PanelRobustnessJob {
  return {
    ...completedPanelRobustnessJob(),
    status: "RUNNING",
    progress: 55,
    phase: "REPLAYING",
    completed_at: null,
    checkpoint: "stress",
    result: null,
  };
}
const canonicalAdaptive: CanonicalAdaptivePresentation = {
  configuration: {
    schema_version: "strategy-configuration/v1",
    configuration_id: identity("1"),
    policy_id: identity("2"),
    symbol: "BTCEUR",
    base_asset: "BTC",
    quote_asset: "EUR",
    rung_count: 5,
    spacing: "GEOMETRIC",
    execution_policy_id: "limit-maker-ordinary/v1",
    risk_profile_id: "mvp1-first-live-ceilings/v1",
    operator_inputs: {
      fixed_quote_principal: { kind: "quote_quantity", value: "20.00" },
      maker_fee: { kind: "fee_rate", value: "0.0010" },
      maximum_quote_capital: { kind: "quote_quantity", value: "250.00" },
      fee_reserve: { kind: "quote_quantity", value: "5.00" },
      stop_price: { kind: "price", value: "80.00" },
      lower_bound_limit: { kind: "price", value: "85.00" },
      upper_bound_limit: { kind: "price", value: "120.00" },
    },
  },
  observation: {
    schema_version: "adaptation-observation/v1",
    observation_id: identity("3"),
    event_id: identity("4"),
    source_system: "legacy-backtest-translation",
    source_stream: "BTCEUR:synthetic:7",
    event_time: "2025-01-02T00:00:00Z",
    decision_time: "2025-01-02T00:00:00Z",
    complete: true,
    quality: "ADMITTED",
    confirmation_ids: [identity("8"), identity("9")],
    prior_decision_id: null,
    trend: { kind: "ratio", value: "0.0000" },
    volatility: { kind: "ratio", value: "0.0100" },
    reference_price: { kind: "price", value: "100.00" },
  },
  decision: {
    decision_id: identity("5"),
    adaptation_state: "RANGE_NORMAL",
    intent: "SYMMETRIC",
    reason: "qualified_sideways_range",
    permits_exposure_increasing_buy: true,
    requested_bound_shift: null,
  },
  activation: {
    schema_version: "initial-epoch-activation/v1",
    lifecycle: "BOOTSTRAPPING",
    replay_fingerprint: identity("a"),
    ladder_placement_allowed: false,
    activation_pending: false,
    automatically_armed: false,
    derived_width: { kind: "ratio", value: "0.0400" },
    gates: [
      {
        name: "quality_approved_past_only_evidence",
        outcome: "PASSED",
        reason: "qualified_sideways_range",
      },
      {
        name: "activation_price_strictly_inside_bounds",
        outcome: "PASSED",
        reason: "activation_price_inside_derived_bounds",
      },
      {
        name: "capital_and_fee_coverage",
        outcome: "PASSED",
        reason: "planned_obligations_fit_capital_envelope",
      },
      {
        name: "bootstrap_inventory_complete",
        outcome: "BLOCKED",
        reason: "required_backing_inventory_not_confirmed",
      },
    ],
    bootstrap_evidence: {
      complete: false,
      net_base_confirmed: { kind: "base_quantity", value: "0" },
      evidence_id: null,
    },
    admission_context: {
      still_effective_quote_commitment: { kind: "quote_quantity", value: "0" },
      still_effective_inventory_commitment: { kind: "base_quantity", value: "0" },
      still_effective_order_count: 0,
    },
    admission_assessment: {
      capital_envelope: { kind: "quote_quantity", value: "250.00" },
      still_effective_quote_commitment: { kind: "quote_quantity", value: "0" },
      proposed_quote_commitment: { kind: "quote_quantity", value: "98.8870000" },
      bootstrap_quote_commitment: { kind: "quote_quantity", value: "38.8870000" },
      total_quote_commitment: { kind: "quote_quantity", value: "98.8870000" },
      fee_reserve: { kind: "quote_quantity", value: "5.00" },
      still_effective_inventory_commitment: { kind: "base_quantity", value: "0" },
      additional_bootstrap_inventory: { kind: "base_quantity", value: "0.38886" },
      maximum_planned_inventory: { kind: "base_quantity", value: "1.00116" },
      total_worst_case_inventory: { kind: "base_quantity", value: "1.00116" },
      still_effective_order_count: 0,
      proposed_order_count: 5,
      total_order_count: 5,
      venue_order_capacity: null,
      foreign_open_orders: 0,
    },
    adjacent_cycle_economics: [
      {
        buy_rung_index: 2,
        sell_rung_index: 3,
        buy_price: { kind: "price", value: "99.92" },
        sell_price: { kind: "price", value: "101.95" },
        cycle_quantity: { kind: "base_quantity", value: "0.19995" },
        net_margin: { kind: "quote_quantity", value: "0.1658111900" },
        positive: true,
        reason: "adjacent_cycle_positive_after_fees_rounding_allowance_and_margin",
      },
    ],
    principal_feasibility: {
      schema_version: "principal-feasibility-report/v1",
      points: [
        {
          principal: { kind: "quote_quantity", value: "10" },
          feasible: true,
          reasons: [],
        },
        {
          principal: { kind: "quote_quantity", value: "20" },
          feasible: true,
          reasons: [],
        },
      ],
    },
    post_only_retry_policy: {
      schema_version: "post-only-retry-policy/v1",
      order_type: "LIMIT_MAKER",
      max_attempts: 3,
      retry_delays: [
        { kind: "duration_seconds", value: "0.25" },
        { kind: "duration_seconds", value: "1" },
      ],
      max_price_displacement_ratio: { kind: "ratio", value: "0.0025" },
      max_adjacent_gap_fraction: { kind: "ratio", value: "0.25" },
      exhaustion_posture: "REDUCE_ONLY",
    },
    rule_fee_contract: {
      schema_version: "rule-fee-contract/v1",
      contract_id: identity("contract"),
      venue_rule_evidence_id: identity("7"),
      maker_fee: { kind: "fee_rate", value: "0.0010" },
      taker_fee: { kind: "fee_rate", value: "0.0010" },
    },
  },
  derived_plan: {
    schema_version: "grid-plan/v1",
    epoch_id: identity("6"),
    predecessor_epoch_id: null,
    derivation_causation_id: identity("4"),
    derivation_semantics: "bounded-symmetric-geometric/v1",
    venue_rule_evidence_id: identity("7"),
    lower: { kind: "price", value: "96.000000" },
    upper: { kind: "price", value: "104.000000" },
    reference_price: { kind: "price", value: "100.00" },
    activation_price: { kind: "price", value: "100.00" },
    unquantized_rungs: [
      { kind: "price", value: "96.000000" },
      { kind: "price", value: "97.941125496954281171240529379361208784543249014745" },
      { kind: "price", value: "99.921537826482739726869338565769719813532289400057" },
      { kind: "price", value: "101.94199907753713939235021015220813827736184800424" },
      { kind: "price", value: "104.000000" },
    ],
    quantized_rungs: [
      { index: 0, price: { kind: "price", value: "96.00" }, role: "BUY" },
      { index: 1, price: { kind: "price", value: "97.94" }, role: "BUY" },
      { index: 2, price: { kind: "price", value: "99.92" }, role: "BUY" },
      { index: 3, price: { kind: "price", value: "101.95" }, role: "SELL" },
      { index: 4, price: { kind: "price", value: "104.00" }, role: "SELL" },
    ],
    obligations: [
      { rung_index: 0, role: "BUY", fixed_quote_principal: { kind: "quote_quantity", value: "20.00" }, base_quantity: { kind: "base_quantity", value: "0.20833" } },
      { rung_index: 1, role: "BUY", fixed_quote_principal: { kind: "quote_quantity", value: "20.00" }, base_quantity: { kind: "base_quantity", value: "0.20420" } },
      { rung_index: 2, role: "BUY", fixed_quote_principal: { kind: "quote_quantity", value: "20.00" }, base_quantity: { kind: "base_quantity", value: "0.20016" } },
      { rung_index: 3, role: "SELL", fixed_quote_principal: { kind: "quote_quantity", value: "20.00" }, base_quantity: { kind: "base_quantity", value: "0.19617" } },
      { rung_index: 4, role: "SELL", fixed_quote_principal: { kind: "quote_quantity", value: "20.00" }, base_quantity: { kind: "base_quantity", value: "0.19230" } },
    ],
    allocation_assumptions: {
      quote_allocation: { kind: "quote_quantity", value: "98.8870000" },
      base_allocation: { kind: "base_quantity", value: "0.00000" },
      fee_reserve: { kind: "quote_quantity", value: "5.00" },
    },
    maximum_planned_inventory: { kind: "base_quantity", value: "1.00116" },
    bootstrap_obligation: {
      net_base_required: { kind: "base_quantity", value: "0.38847" },
      gross_base_required: { kind: "base_quantity", value: "0.38886" },
      fee_base_coverage: { kind: "base_quantity", value: "0.00039" },
    },
  },
  legacy_comparison: {
    bounded_bars: 120,
    legacy_adaptive: true,
    legacy_spacing: "geometric",
    effective_atr_multiplier: "2.0",
    cancelled_orders: 64,
    semantic_differences: [
      "canonical policy does not inherit the legacy nonzero atr_mult default",
      "canonical seam emits no immediate cancel-all/rebuild transition",
      "canonical classification fails closed on incomplete or ambiguous evidence",
      "canonical characterization applies the MVP 250.00 EUR capital envelope instead of the legacy 1000.0 initial cash",
      "canonical venue-rule evidence is an explicit translation assumption absent from the legacy backtest",
    ],
  },
};

const safetyPosture: SafetyPosturePresentation = {
  schema_version: "safety-posture-presentation/v1",
  decision_time: "2025-01-02T12:00:00Z",
  fingerprint: identity("f"),
  capital: {
    allocation_fingerprint: identity("a"),
    epoch_id: identity("e"),
    capital_envelope: { kind: "quote_quantity", value: "250.00" },
    committed_principal: { kind: "quote_quantity", value: "220.00" },
    fee_reserve: { kind: "quote_quantity", value: "8.00" },
    maximum_planned_inventory: { kind: "base_quantity", value: "1.00" },
  },
  lifecycle: {
    grid_lifecycle: "RANGE_EXHAUSTED",
    adaptation_state: "TREND_DOWN",
    epoch_transition_state: "IDLE",
    runtime_lifecycle: "OPERATING",
    reconciliation_state: "RECONCILED",
  },
  safety: {
    posture: "REDUCE_ONLY",
    reason_codes: ["confirmed_downtrend", "range_exhausted", "symbol_delisting_wind_down"],
    loss_warning: false,
    daily_loss_latched: false,
    run_drawdown_latched: false,
    global_stop_latched: false,
    allowed_command_classes: ["CANCELLATION", "EVIDENCE_GATHERING", "INVENTORY_REDUCING", "RECONCILIATION", "REPLACEMENT"],
    placement_allowed: false,
    replacement_allowed: true,
    downward_bound_shift_allowed: false,
    fixed_quote_sizing_increase_allowed: false,
    clock_offset: { kind: "duration_seconds", value: "0.050" },
    scheduling_delay: { kind: "duration_seconds", value: "0.025000" },
    round_trip_latency: { kind: "duration_seconds", value: "0.200000" },
  },
  freshness: [
    "CLOCK", "CONTROL_PATH", "PRIVATE_STREAM", "STRATEGY_INPUT", "VALUATION",
  ].map((evidence_class) => ({
    evidence_class: evidence_class as "CLOCK",
    condition: "HEALTHY" as const,
    observed_at: "2025-01-02T11:59:59Z",
    evidence_id: identity(evidence_class[0].toLowerCase()),
  })),
  venue: {
    condition: "DELISTING",
    evidence_id: identity("d"),
    source: "bounded-ticket-09-fixture",
    wind_down_deadline: "2025-01-09T12:00:00Z",
  },
};

const operatorControls: OperatorControlsPresentation = {
  schema_version: "operator-controls-presentation/v1",
  decision_time: "2025-01-02T12:05:00Z",
  fingerprint: identity("o"),
  projection: {
    active_epoch_id: identity("e"),
    proposed_epoch_id: identity("f"),
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
  },
  inventory_basis: {
    basis_id: identity("9"),
    source: "reconciliation-ledger",
    base_asset: "BTC",
    quantity: { kind: "base_quantity", value: "0.80000000" },
    authoritative: true,
    reconciled_at: "2025-01-02T12:05:00Z",
  },
  pause: {
    action: "PAUSE",
    availability: "LATCHED",
    confirmation_required: false,
    environment_bound: true,
    idempotent: true,
    preempts_pending_activation: true,
    blocks_new_epoch_placement: true,
    admission_order_preserved: true,
    active_epoch_id: identity("e"),
    proposed_epoch_id: identity("f"),
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
    inventory_basis_id: identity("9"),
    cancel_obligation_ids: [identity("a"), identity("b")],
    retained_obligation_ids: [identity("c")],
    late_fill_ids: [],
    gates: [],
    reason_codes: ["pause_blocks_exposure_increasing_buys"],
    available_dispositions: [],
    selected_disposition: null,
  },
  resume: {
    action: "RESUME",
    availability: "BLOCKED",
    confirmation_required: true,
    environment_bound: true,
    idempotent: true,
    preempts_pending_activation: true,
    blocks_new_epoch_placement: true,
    admission_order_preserved: true,
    active_epoch_id: identity("e"),
    proposed_epoch_id: identity("f"),
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
    inventory_basis_id: identity("9"),
    cancel_obligation_ids: [],
    retained_obligation_ids: [identity("c")],
    late_fill_ids: [],
    gates: [
      { name: "current_evidence", outcome: "FAILED", reason: "current authoritative evidence is required" },
      { name: "reconciliation", outcome: "FAILED", reason: "resume requires reconciled authoritative inventory" },
      { name: "command_authority", outcome: "FAILED", reason: "resume requires an authenticated command path" },
    ],
    reason_codes: ["current_evidence", "reconciliation", "command_authority"],
    available_dispositions: [],
    selected_disposition: null,
  },
  operator_stop: {
    action: "OPERATOR_STOP",
    availability: "PREVIEW_REQUIRED",
    confirmation_required: true,
    environment_bound: true,
    idempotent: true,
    preempts_pending_activation: true,
    blocks_new_epoch_placement: true,
    admission_order_preserved: true,
    active_epoch_id: identity("e"),
    proposed_epoch_id: identity("f"),
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
    inventory_basis_id: identity("9"),
    cancel_obligation_ids: [identity("a"), identity("b"), identity("c")],
    retained_obligation_ids: [],
    late_fill_ids: [identity("7")],
    gates: [
      { name: "explicit_disposition", outcome: "PASSED", reason: "operator stop requires an explicit retained-holding or disposal disposition" },
    ],
    reason_codes: ["operator_stop_reconciles_late_fills"],
    available_dispositions: ["RETAIN_HOLDING", "DISPOSE"],
    selected_disposition: "DISPOSE",
  },
  emergency_stop: {
    action: "EMERGENCY_STOP",
    availability: "IMMEDIATE",
    confirmation_required: false,
    environment_bound: true,
    idempotent: true,
    preempts_pending_activation: true,
    blocks_new_epoch_placement: true,
    admission_order_preserved: true,
    active_epoch_id: identity("e"),
    proposed_epoch_id: identity("f"),
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
    inventory_basis_id: identity("9"),
    cancel_obligation_ids: [identity("a"), identity("b"), identity("c")],
    retained_obligation_ids: [],
    late_fill_ids: [],
    gates: [],
    reason_codes: ["operator_emergency_stop_immediately_available"],
    available_dispositions: [],
    selected_disposition: null,
  },
  terminal: {
    trigger: "NONE",
    state: "DISPOSED",
    global_stop_latched: false,
    operator_emergency_latched: false,
    automatic_liquidation: false,
    preempts_pending_activation: false,
    admission_order_preserved: true,
    active_epoch_id: identity("e"),
    proposed_epoch_id: identity("f"),
    transition_state: "ACTIVATION_PENDING",
    posture: "NORMAL",
    inventory_basis_id: identity("9"),
    waves: [
      {
        wave: 1,
        order_type: "IOC",
        quantity_limit: { kind: "base_quantity", value: "0.50000000" },
        notional_limit: { kind: "quote_quantity", value: "50.00" },
        max_depth_age: { kind: "duration_seconds", value: "3.000000" },
        price_band_bps: { kind: "basis_points", value: "35" },
        attempt_limit: 2,
        elapsed_time_limit: { kind: "duration_seconds", value: "15.000000" },
        outcome: "PARTIAL",
        reconciled_before_next_wave: true,
        authoritative_inventory_after_wave: { kind: "base_quantity", value: "0.30000000" },
      },
      {
        wave: 2,
        order_type: "IOC",
        quantity_limit: { kind: "base_quantity", value: "0.30000000" },
        notional_limit: { kind: "quote_quantity", value: "30.00" },
        max_depth_age: { kind: "duration_seconds", value: "3.000000" },
        price_band_bps: { kind: "basis_points", value: "45" },
        attempt_limit: 3,
        elapsed_time_limit: { kind: "duration_seconds", value: "20.000000" },
        outcome: "COMPLETED",
        reconciled_before_next_wave: true,
        authoritative_inventory_after_wave: { kind: "base_quantity", value: "0.00000000" },
      },
    ],
    golden_replay_cases: [
      "GAP_THROUGH",
      "PARTIAL_DISPOSAL",
      "REJECTION",
      "UNKNOWN_OUTCOME",
      "ATTEMPT_EXHAUSTION",
      "RESIDUAL_HOLDINGS",
    ].map((case_name, index) => ({
      case_name: case_name as "GAP_THROUGH",
      outcome: `fixture ${index + 1}`,
      replay_fingerprint: identity(String(index + 1)),
    })),
  },
};


function researchPort(): ResearchPort {
  return {
    getConfiguration: vi.fn().mockResolvedValue(configuration),
    getEurCatalog: vi.fn().mockResolvedValue(catalog),
    getProductionArchive: vi.fn().mockResolvedValue(panel),
    synchronizeProductionArchive: vi.fn().mockResolvedValue(panel),
    getDatasetBrowser: vi.fn().mockResolvedValue({
      archive_id: "fixture-archive",
      status: "blocked",
      retrieved_at: "2026-07-25T00:00:00Z",
      symbols: [],
      blocking_reasons: ["fixture archive blocked"],
      datasets: [],
    }),
    analyzeDataset: vi.fn(),
    characterizeCanonicalAdaptive: vi.fn().mockResolvedValue(canonicalAdaptive),
    getSafetyPosture: vi.fn().mockResolvedValue(safetyPosture),
    getOperatorControls: vi.fn().mockResolvedValue(operatorControls),
    executeBacktest: vi.fn().mockResolvedValue(completedRun),
    getBacktest: vi.fn().mockResolvedValue(completedRun),
    previewProductionDataset: vi.fn().mockResolvedValue(preview),
    importProductionDataset: vi.fn().mockResolvedValue(manifest),
    executeManifestedBacktest: vi.fn().mockResolvedValue(productionRun),
    executeProductionArchiveBacktest: vi.fn().mockResolvedValue(productionRun),
    createExperimentsJob: vi.fn().mockImplementation(async (request) => request.run_kind === "production_archive" ? completedProductionJob : completedSyntheticJob),
    getExperimentsJobs: vi.fn().mockResolvedValue([]),
    getExperimentsJob: vi.fn().mockImplementation(async (jobId) => jobId === completedProductionJob.id ? completedProductionJob : completedSyntheticJob),
    cancelExperimentsJob: vi.fn().mockImplementation(async (jobId) => ({
      ...(jobId === completedProductionJob.id ? completedProductionJob : completedSyntheticJob),
      status: "CANCELLED",
      phase: "CANCELLED",
      checkpoint: "cancelled",
      result: null,
    })),
    createPanelRobustnessJob: vi.fn().mockResolvedValue(completedPanelRobustnessJob()),
    getPanelRobustnessJob: vi.fn().mockResolvedValue(completedPanelRobustnessJob()),
    cancelPanelRobustnessJob: vi.fn().mockImplementation(async () => ({
      ...runningPanelRobustnessJob(),
      status: "CANCELLED",
      phase: "CANCELLED",
      checkpoint: "cancelled",
    })),
    runWalkForwardEvidence: vi.fn().mockResolvedValue(ticket16Evidence),
    runPanelRobustnessEvidence: vi.fn().mockResolvedValue(ticket17Evidence),
    runCandidateSelection: vi.fn().mockResolvedValue({
      schema: "candidate-selection-artifact/v1",
      status: "NO_ELIGIBLE_CANDIDATE",
      development_only: true,
      holdout_exposed: false,
      methodology: {
        independent_oos_evidence: {
          classification: "not_independent_out_of_sample_evidence",
          eligible: false,
          reason: "Ticket 16 and Ticket 17 methodology gates did not pass.",
        },
      },
      seed: 18018,
      trial_budget: 32,
      trial_family_identity: "trial-family-fixture",
      ticket20_handoff_eligible: false,
      trials: [{ ordinal: 0, outcome: "GATE_FAILED", parameters: { "grid.levels": 12 }, failure_reasons: ["Ticket 16 gate failed"] }],
    }),
  };
}


describe("typed Studio shell", () => {

  it("keeps the trust boundary and permanent navigation visible", () => {
    render(<App research={researchPort()} />);

    expect(screen.getByText("OPERATIONS")).toBeTruthy();
    expect(screen.getByText("NO ENVIRONMENT SELECTED")).toBeTruthy();
    expect(screen.getAllByText("COMMAND AUTHORITY UNAVAILABLE").length).toBeGreaterThan(0);
    expect(screen.getByRole("navigation", { name: "Studio" }).textContent).toContain("Research Studio");
    expect(screen.getByRole("navigation", { name: "Studio" }).textContent).toContain("Command Center");
    expect(screen.getByRole("link", { name: "Skip to content" }).getAttribute("href")).toBe("#main-content");
    expect(screen.queryByRole("link", { name: "Experiments" })).toBeNull();
    expect(screen.getByRole("link", { name: "Command Center" }).getAttribute("aria-current")).toBe("page");
  });

  it("directs Research access to V2 and keeps Operations available", () => {
    window.history.replaceState(null, "", "#/operations/command-center");
    render(<App research={researchPort()} />);

    expect(screen.getByRole("link", { name: "Research Studio" }).getAttribute("href")).toBe("/research-v2/");
    expect(screen.queryByRole("link", { name: "Experiments" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Grid Lab" })).toBeNull();
    expect(screen.getByRole("link", { name: "Command Center" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Qualification" })).toBeTruthy();
    expect(researchV2Href("#/research/grid-lab")).toBe("/research-v2/");
    expect(researchV2Href("#/research/grid-lab/run%2Flegacy")).toBe("/research-v2/#/legacy/gridlab/run%2Flegacy");
    expect(researchV2Href("#/research/grid-lab/run/legacy")).toBe("/research-v2/#/legacy/gridlab/run%2Flegacy");
    expect(researchV2Href("#/research/experiments/jobs/job%2Flegacy")).toBe("/research-v2/#/research/experiments/jobs/job%2Flegacy");
    expect(researchV2Href("#/research/experiments/jobs/job/legacy")).toBe("/research-v2/#/research/experiments/jobs/job%2Flegacy");
    expect(researchV2Href("#/research/experiments/run%2Flegacy")).toBe("/research-v2/#/research/runs/run%2Flegacy");
    expect(researchV2Href("#/research/experiments/run/legacy")).toBe("/research-v2/#/research/runs/run%2Flegacy");
    expect(researchV2Href("#/research/evidence-audit/panel-jobs/panel%2Flegacy")).toBe("/research-v2/#/research/evidence-audit/panel-jobs/panel%2Flegacy");
    expect(researchV2Href("#/research/evidence-audit/panel-jobs/panel/legacy")).toBe("/research-v2/#/research/evidence-audit/panel-jobs/panel%2Flegacy");
  });

  it("presents separate safety facts without implying command authority", async () => {
    render(<App research={researchPort()} />);

    expect(screen.getByText("OPERATIONS")).toBeTruthy();
    expect(screen.getAllByText("GATEWAY NOT CONFIGURED")).toHaveLength(2);
    expect(screen.getAllByText("COMMAND AUTHORITY UNAVAILABLE")).toHaveLength(2);
    expect(await screen.findByText("Safety and venue evidence")).toBeTruthy();
    expect(screen.getAllByText("REDUCE_ONLY").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("RANGE_EXHAUSTED")).toBeTruthy();
    expect(screen.getByText("TREND_DOWN")).toBeTruthy();
    expect(screen.getByText("IDLE")).toBeTruthy();
    expect(screen.getByText("OPERATING")).toBeTruthy();
    expect(screen.getAllByText("RECONCILED").length).toBeGreaterThan(0);
    expect(screen.getByText("DELISTING", { exact: false })).toBeTruthy();
    expect(screen.getByText("2025-01-09T12:00:00.000Z")).toBeTruthy();
    expect(await screen.findByText("Operate controls and terminal disposal")).toBeTruthy();
    expect(screen.getByText("ACTIVATION_PENDING")).toBeTruthy();
    expect(screen.getAllByText(/0\.80000000[\s\S]*reconciliation-ledger/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/cancel 2 obligations · retain 1/i)).toBeTruthy();
    expect(screen.getByText(/PREVIEW_REQUIRED · DISPOSE · 1 late fills admitted/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /pause|resume|stop|emergency/i })).toBeNull();
  });

  it("routes the operations workspace through command canvas, qualification, reconciliation, incidents, and learning views", async () => {
    window.history.replaceState(null, "", "#/operations/qualification");

    render(<App research={researchPort()} />);

    expect(await screen.findByRole("heading", { name: "Paper and Testnet qualification" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Qualification" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByText("Testnet qualification")).toBeTruthy();

    fireEvent.click(screen.getByRole("link", { name: "Command Center" }));
    expect(await screen.findByRole("heading", { name: "Command canvas" })).toBeTruthy();
    expect(screen.getAllByText("Pause").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Resume").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Operator Stop").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Emergency Stop").length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("link", { name: "Reconciliation" }));
    expect(await screen.findByRole("heading", { name: "Reconciliation cases" })).toBeTruthy();
    expect(screen.getByText(/current authoritative evidence is required/i)).toBeTruthy();

    fireEvent.click(screen.getByRole("link", { name: "Incidents" }));
    expect(await screen.findByRole("heading", { name: "Operational incidents" })).toBeTruthy();
    expect(screen.getByText("Venue trigger")).toBeTruthy();

    fireEvent.click(screen.getByRole("link", { name: "Evidence & Audit" }));
    expect(await screen.findByRole("heading", { name: "Contextual explanations" })).toBeTruthy();
    expect(screen.getByText("Base asset")).toBeTruthy();

  });
});
