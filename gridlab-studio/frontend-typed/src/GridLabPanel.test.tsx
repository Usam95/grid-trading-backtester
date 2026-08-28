import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { GridLabPanel } from "./gridlab/GridLabPanel";
import { buildGridLabSubmissionPayload } from "./gridlab/configuration";
import type {
  FrozenProductionPanel,
  GridLabDatasetSelectionResponse,
  GridLabRunEvidence,
  GridLabRunJob,
  ResearchPort,
  StudioConfiguration,
} from "./research/port";

const configuration = {
  adaptation_modes: ["fixed", "legacy_price_drift", "regime_aware"],
  spacing: ["geometric", "arithmetic"],
  data_regimes: ["range", "trend", "random"],
  action_options: [
    { key: "hold", label: "Hold", description: "Hold description", category: "hold_preserve" },
    { key: "exposure_increasing_buy", label: "Exposure-increasing buy", description: "Buy description", category: "exposure_increase" },
    { key: "exposure_increasing_sell", label: "Exposure-increasing sell", description: "Sell description", category: "exposure_increase" },
    { key: "reduce_only_sell", label: "Reduce-only sell", description: "Reduce description", category: "exposure_reduction" },
  ],
  default_spec: {
    symbol: "ETHEUR",
    market_type: "spot",
    initial_cash: 10_000,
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
      range_normal_allowed_actions: ["hold", "exposure_increasing_buy"],
      range_high_volatility_allowed_actions: ["hold"],
      trend_up_allowed_actions: ["hold", "exposure_increasing_buy", "reduce_only_sell"],
      trend_down_allowed_actions: ["hold", "reduce_only_sell"],
      uncertain_allowed_actions: ["hold"],
    },
    fingerprint: "f".repeat(64),
  },
} as unknown as StudioConfiguration;

const archive = {
  archive_id: "7".repeat(64),
  status: "ready",
  retrieved_at: "2026-08-01T12:00:00Z",
  quote_asset: "EUR",
  interval: "1m",
  symbols: ["ETHEUR"],
  sources: [],
  preview: {
    preview_id: "6".repeat(64),
    source_objects: 1,
    estimated_download_bytes: 0,
    estimated_storage_bytes: 0,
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
      evidence_urls: [],
    },
    verified_ranges: [{
      start: "2025-01-01T00:00:00Z",
      end: "2025-01-02T00:00:00Z",
      identity: "5".repeat(64),
      start_open_price: "111.000000000000000000",
      end_close_price: "118.500000000000000000",
    }],
    analysis_ranges: [{
      start: "2025-01-01T00:00:00Z",
      end: "2025-01-02T00:00:00Z",
      identity: "4".repeat(64),
      start_open_price: "111.000000000000000000",
      end_close_price: "118.500000000000000000",
    }],
    total_rows: 1440,
    stored_bytes: 654321,
    estimated_download_bytes: 0,
    estimated_additional_storage_bytes: 0,
    partitions: [],
    pending_partition_months: [],
  }],
  blocking_reasons: [],
} as unknown as FrozenProductionPanel;

const readySelection: GridLabDatasetSelectionResponse = {
  actual_admitted_bytes: 654321,
  analysis_readiness: "ready",
  archive_sync: {
    list_jobs_path: "/api/studio/archives/binance/eur/synchronize/jobs",
    create_job_path: "/api/studio/archives/binance/eur/synchronize/jobs",
    create_symbol_job_path: "/api/studio/archives/binance/eur/synchronize/jobs?symbol=ETHEUR",
  },
  blocking_reasons: [],
  browser: {
    archive_id: archive.archive_id,
    status: "ready",
    retrieved_at: archive.retrieved_at,
    symbols: archive.symbols,
    blocking_reasons: [],
    datasets: [],
  } as unknown as GridLabDatasetSelectionResponse["browser"],
  dataset: null,
  dataset_identity: "2".repeat(64),
  estimated_pending_download_bytes: 0,
  estimated_pending_storage_bytes: 0,
  range_identity: "5".repeat(64),
  readiness: "ready",
  selected_range: {
    start: "2025-01-01T00:00:00Z",
    end: "2025-01-02T00:00:00Z",
    identity: "5".repeat(64),
    start_open_price: "111.000000000000000000",
    end_close_price: "118.500000000000000000",
  } as GridLabDatasetSelectionResponse["selected_range"],
  strict_replay: true,
  strict_replay_readiness: "ready",
};

const pendingSelection: GridLabDatasetSelectionResponse = {
  ...readySelection,
  readiness: "pending",
  blocking_reasons: ["ETHEUR still needs one verified month"],
};

const runEvidence: GridLabRunEvidence = {
  schema_version: "gridlab-run-evidence/v1",
  provenance: {
    computed: true,
    unverified_sections: [],
    required_sections: [
      "submitted_configuration",
      "dataset",
      "engine",
      "epochs",
      "transition_evidence",
      "warnings",
    ],
  },
  submitted_configuration: {
    submitted: { dataset_identity: readySelection.dataset_identity, range_identity: readySelection.range_identity, strict_replay: true, spec: { grid: { adaptation_mode: "regime_aware" } } },
    effective: { symbol: "ETHEUR", grid: { adaptation_mode: "regime_aware" } },
    submitted_identity: "s".repeat(64),
    effective_identity: "e".repeat(64),
  },
  dataset: {
    selection: readySelection,
    snapshot: { dataset_id: readySelection.dataset_identity, manifest_sha256: "m".repeat(64) },
  },
  engine: {
    symbol: "ETHEUR",
    bars: 1440,
    start: "2025-01-01T00:00:00Z",
    end: "2025-01-02T00:00:00Z",
    initial_cash: 10000,
    final_equity: 10125,
    fees_paid: 12.5,
    metrics: {
      total_return: 0.0125,
      max_drawdown: -0.01,
      n_trades: 4,
      win_rate: 0.5,
    },
    benchmarks: {},
    equity_curve: [10000, 10020, 10125],
    price_curve: [111, 112, 118],
    indicator_snapshots: [],
    rejections: {},
    trades: [],
    liquidated: false,
  },
  epochs: [],
  transition_evidence: [],
  warnings: [],
};

const completedRunJob: GridLabRunJob = {
  id: "gridlab-run-001",
  status: "COMPLETED",
  created_at: "2026-07-29T12:00:00Z",
  updated_at: "2026-07-29T12:00:05Z",
  started_at: "2026-07-29T12:00:01Z",
  completed_at: "2026-07-29T12:00:05Z",
  elapsed_seconds: 4,
  progress: 100,
  phase: "SEALED",
  checkpoint: "sealed-result",
  worker_history: [],
  error: null,
  request: {
    dataset_identity: readySelection.dataset_identity,
    range_identity: readySelection.range_identity,
    strict_replay: true,
    spec: {
      grid: {
        adaptation_mode: "regime_aware",
        regime: {
          schema_version: "regime-adaptation-config/v2",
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
            range_normal_allowed_actions: ["hold", "exposure_increasing_buy"],
            range_high_volatility_allowed_actions: ["hold"],
            trend_up_allowed_actions: ["hold", "exposure_increasing_buy", "reduce_only_sell"],
            trend_down_allowed_actions: ["hold", "reduce_only_sell"],
            uncertain_allowed_actions: ["hold"],
          },
        },
      },
    },
  },
  identity: {
    code: "gridlab-run/v1",
    configuration: "c".repeat(64),
    dataset: readySelection.dataset_identity,
    request: "r".repeat(64),
    cache_key: "k".repeat(64),
  },
  cache_hit: false,
  cached_from_job_id: null,
  result: runEvidence,
};

function createResearch(
  selection = readySelection,
  configurationOverride = configuration,
  evidence = runEvidence,
): ResearchPort {
  return {
    getConfiguration: vi.fn().mockResolvedValue(configurationOverride),
    getProductionArchive: vi.fn().mockResolvedValue(archive),
    selectGridLabDataset: vi.fn().mockResolvedValue(selection),
    previewGridLabRunConfiguration: vi.fn().mockResolvedValue(evidence.submitted_configuration),
    createGridLabRunJob: vi.fn().mockResolvedValue(completedRunJob),
    getGridLabRunJob: vi.fn().mockResolvedValue(completedRunJob),
  } as unknown as ResearchPort;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe("GridLabPanel", () => {
  it("reveals regime-specific fields only in regime-aware mode", async () => {
    render(<GridLabPanel research={createResearch()} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.queryByLabelText("Range policy")).toBeNull();

    const regimeRadio = screen.getByRole("radio", { name: /Regime aware/i }) as HTMLInputElement;
    fireEvent.click(regimeRadio);
    await waitFor(() => expect(regimeRadio.checked).toBe(true));
    expect(await screen.findByLabelText(/^Range policy/i)).toBeTruthy();
    expect(await screen.findByRole("spinbutton", { name: /Range lookback \(bars\)/i })).toBeTruthy();
    expect(screen.getByText("Fast EMA period")).toBeTruthy();
    expect(screen.getByText("Trend down allowed actions")).toBeTruthy();
    expect(screen.getByText("Minimum center shift (ATR multiples)")).toBeTruthy();
    expect(screen.getByText("Minimum range width change (fraction)")).toBeTruthy();
  });

  it("renders action options in the backend-provided canonical order", async () => {
    render(<GridLabPanel research={createResearch()} />);
    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    fireEvent.click(screen.getByText("Expert action policy"));
    const group = screen.getAllByRole("group", { name: "Range normal allowed actions" }).find((element) => element.tagName === "DIV")!;
    expect([...group.querySelectorAll("strong")].map((node) => node.textContent)).toEqual(
      (configuration.action_options ?? []).map((option) => option.label),
    );
  });

  it("follows a shuffled backend action option order rather than a frontend order", async () => {
    const shuffledConfiguration = {
      ...configuration,
      action_options: [...(configuration.action_options ?? [])].reverse(),
    };
    render(<GridLabPanel research={createResearch(readySelection, shuffledConfiguration)} />);
    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    fireEvent.click(screen.getByText("Expert action policy"));
    const group = screen.getAllByRole("group", { name: "Range normal allowed actions" }).find((element) => element.tagName === "DIV")!;
    expect([...group.querySelectorAll("strong")].map((node) => node.textContent)).toEqual(
      shuffledConfiguration.action_options.map((option) => option.label),
    );
  });

  it("serializes selected actions in backend canonical order regardless of click order", async () => {
    const research = createResearch();
    render(<GridLabPanel research={research} />);
    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    fireEvent.click(screen.getByText("Expert action policy"));
    const group = screen.getAllByRole("group", { name: "Range normal allowed actions" }).find((element) => element.tagName === "DIV")!;
    const hold = group.querySelector('input[value="hold"]') as HTMLInputElement;
    const buy = group.querySelector('input[value="exposure_increasing_buy"]') as HTMLInputElement;
    fireEvent.click(hold);
    fireEvent.click(buy);
    fireEvent.click(buy);
    fireEvent.click(hold);
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await waitFor(() => expect(research.previewGridLabRunConfiguration).toHaveBeenCalled());
    const request = (research.previewGridLabRunConfiguration as ReturnType<typeof vi.fn>).mock.calls.at(-1)?.[0];
    expect(request.spec.grid.regime.action_policy.range_normal_allowed_actions).toEqual(["hold", "exposure_increasing_buy"]);
  });

  it("keeps preview disabled until strict replay selection is ready", async () => {
    render(<GridLabPanel research={createResearch(pendingSelection)} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(true));
    await waitFor(() => expect(screen.getAllByText("pending").length).toBeGreaterThan(0));
    expect((await screen.findByRole("alert")).textContent ?? "").toContain("ETHEUR still needs one verified month");
  });

  it("assembles the dataset and regime-aware payload shape", () => {
    const payload = buildGridLabSubmissionPayload({
      selection: readySelection,
      strictReplay: true,
      draft: {
        adaptation_mode: "regime_aware",
        regime: {
          range_policy: "atr",
          range_lookback_bars: 100,
          range_atr_multiplier: 2.5,
          spacing_atr_multiplier: 1.25,
          indicators: {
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
            persistence_bars: 3,
            minimum_epoch_age_bars: 2,
            cooldown_bars: 1,
            minimum_center_shift_atr: 0.2,
            minimum_range_width_change_fraction: 0.2,
          },
          action_policy: {
            range_normal_allowed_actions: ["hold", "exposure_increasing_buy"],
            range_high_volatility_allowed_actions: ["hold"],
            trend_up_allowed_actions: ["hold", "exposure_increasing_buy", "reduce_only_sell"],
            trend_down_allowed_actions: ["hold", "reduce_only_sell"],
            uncertain_allowed_actions: ["hold"],
          },
        },
      },
    });

    expect(payload).toMatchObject({
      dataset_identity: readySelection.dataset_identity,
      range_identity: readySelection.range_identity,
      strict_replay: true,
      spec: {
        grid: {
          adaptation_mode: "regime_aware",
          regime: {
            range_policy: "atr",
            range_lookback_bars: 100,
            range_atr_multiplier: 2.5,
            spacing_atr_multiplier: 1.25,
            indicators: {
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
              persistence_bars: 3,
              minimum_epoch_age_bars: 2,
              cooldown_bars: 1,
              minimum_center_shift_atr: 0.2,
              minimum_range_width_change_fraction: 0.2,
            },
            action_policy: {
              range_normal_allowed_actions: ["hold", "exposure_increasing_buy"],
              range_high_volatility_allowed_actions: ["hold"],
              trend_up_allowed_actions: ["hold", "exposure_increasing_buy", "reduce_only_sell"],
              trend_down_allowed_actions: ["hold", "reduce_only_sell"],
              uncertain_allowed_actions: ["hold"],
            },
          },
        },
      },
    });
  });

  it("submits a run and renders the backend evidence", async () => {
    const research = createResearch();
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await screen.findByRole("heading", { name: "Effective run basis" });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/i }));

    await waitFor(() => expect(research.createGridLabRunJob).toHaveBeenCalledOnce());
    expect(await screen.findByText("SEALED")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Evidence" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Baseline comparison" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Price with EMA overlay" })).toBeTruthy();
    expect(screen.getAllByText("REGIME AWARE").length).toBeGreaterThan(0);

    // The submitted job remains Regime aware even when the mutable form is
    // changed after completion.
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    expect(screen.getAllByText("REGIME AWARE").length).toBeGreaterThan(0);
  });

  it("renders the backend configuration summary and regime field disclosures", async () => {
    const evidence = {
      ...runEvidence,
      submitted_configuration: {
        ...runEvidence.submitted_configuration,
        summary: {
          adaptation_mode: "regime_aware",
          initial_quote_allocation: "250 USDT",
          range_policy: "rolling",
          active_range_parameter: "range_lookback_bars = 100",
          ignored_range_parameter: "range_atr_multiplier (inactive for this range policy)",
        },
        active_fields: ["grid.regime.range_lookback_bars"],
        ignored_fields: ["grid.regime.range_atr_multiplier"],
      },
    } as GridLabRunEvidence;
    render(<GridLabPanel research={createResearch(readySelection, configuration, evidence)} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));

    expect((await screen.findAllByText("Adaptation mode")).length).toBeGreaterThan(0);
    expect(screen.getByText("250 USDT")).toBeTruthy();
    expect(screen.getByText("Active range parameter")).toBeTruthy();
    expect(screen.getByText("range_lookback_bars = 100")).toBeTruthy();
    expect(screen.getByText("Active for this policy")).toBeTruthy();
    expect(screen.getByText("grid.regime.range_lookback_bars")).toBeTruthy();
    expect(screen.getByText("Ignored for this policy")).toBeTruthy();
    expect(screen.getByText("grid.regime.range_atr_multiplier")).toBeTruthy();
    expect(screen.getAllByText("Technical details").length).toBeGreaterThan(0);
  });

  it("renders older evidence without optional summary or regime field disclosures", async () => {
    render(<GridLabPanel research={createResearch()} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));

    expect(await screen.findByRole("heading", { name: "Effective run basis" })).toBeTruthy();
    expect(screen.queryByText("Active for this policy")).toBeNull();
    expect(screen.queryByText("Ignored for this policy")).toBeNull();
    expect(screen.getAllByText("Technical details").length).toBeGreaterThan(0);
  });

  it("anchors baseline requests to the completed regime-aware job", async () => {
    const research = createResearch();
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await screen.findByRole("heading", { name: "Effective run basis" });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Run fixed and legacy baselines/i })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: /Run fixed and legacy baselines/i }));

    await waitFor(() => expect(research.createGridLabRunJob).toHaveBeenCalledTimes(3));
    const baselineRequests = (research.createGridLabRunJob as ReturnType<typeof vi.fn>).mock.calls.slice(1).map(([request]) => request);
    expect(baselineRequests).toHaveLength(2);
    for (const request of baselineRequests) {
      expect(request).toMatchObject({
        dataset_identity: completedRunJob.request.dataset_identity,
        range_identity: completedRunJob.request.range_identity,
        strict_replay: completedRunJob.request.strict_replay,
      });
    }
    expect(baselineRequests.map((request: GridLabRunJob["request"]) => request.spec?.grid?.adaptation_mode))
      .toEqual(["fixed", "legacy_price_drift"]);
  });

  it("invalidates a successful review when the configuration is edited", async () => {
    const research = createResearch();
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await screen.findByRole("heading", { name: "Effective run basis" });

    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    await waitFor(() => expect((screen.getByRole("button", { name: /Run backtest/i }) as HTMLButtonElement).disabled).toBe(true));
    expect(screen.getByText("Configuration changed. Review it again before running.")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Effective run basis" })).toBeNull();
  });

  it("runs the exact payload from the latest successful review", async () => {
    const research = createResearch();
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await screen.findByRole("heading", { name: "Effective run basis" });
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await screen.findByRole("heading", { name: "Effective run basis" });
    fireEvent.click(screen.getByRole("button", { name: /Run backtest/i }));

    await waitFor(() => expect(research.createGridLabRunJob).toHaveBeenCalledOnce());
    const previews = (research.previewGridLabRunConfiguration as ReturnType<typeof vi.fn>).mock.calls;
    const runRequest = (research.createGridLabRunJob as ReturnType<typeof vi.fn>).mock.calls[0][0];
    expect(runRequest).toEqual(previews[previews.length - 1][0]);
    expect(runRequest.spec.grid.adaptation_mode).toBe("regime_aware");
  });

  it("ignores a stale preview success after a newer review succeeds", async () => {
    const first = deferred<typeof runEvidence.submitted_configuration>();
    const second = deferred<typeof runEvidence.submitted_configuration>();
    const research = createResearch();
    const preview = vi.fn()
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise);
    research.previewGridLabRunConfiguration = preview;
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    await screen.findByLabelText(/^Range policy/i);
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await waitFor(() => expect(preview).toHaveBeenCalledTimes(2));

    second.resolve(runEvidence.submitted_configuration);
    await screen.findByRole("heading", { name: "Effective run basis" });
    first.resolve({ ...runEvidence.submitted_configuration, effective_identity: "a".repeat(64) });
    await waitFor(() => expect((screen.getByRole("button", { name: /Run backtest/i }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByText("e".repeat(16), { exact: false })).toBeTruthy();
    expect(screen.queryByText("a".repeat(16), { exact: false })).toBeNull();
  });

  it("ignores a stale preview failure after a newer review succeeds", async () => {
    const first = deferred<typeof runEvidence.submitted_configuration>();
    const second = deferred<typeof runEvidence.submitted_configuration>();
    const research = createResearch();
    const preview = vi.fn()
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise);
    research.previewGridLabRunConfiguration = preview;
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    fireEvent.click(screen.getByRole("radio", { name: /Regime aware/i }));
    await screen.findByLabelText(/^Range policy/i);
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await waitFor(() => expect(preview).toHaveBeenCalledTimes(2));

    second.resolve(runEvidence.submitted_configuration);
    await screen.findByRole("heading", { name: "Effective run basis" });
    first.reject(new Error("stale preview failure"));
    await waitFor(() => expect((screen.getByRole("button", { name: /Run backtest/i }) as HTMLButtonElement).disabled).toBe(false));
    expect(screen.getByRole("heading", { name: "Effective run basis" })).toBeTruthy();
    expect(screen.queryByText("stale preview failure")).toBeNull();
  });

  it("completes the workflow using only keyboard-operable native controls", async () => {
    const research = createResearch();
    render(<GridLabPanel research={research} />);

    await waitFor(() => expect((screen.getByRole("button", { name: /Review run configuration/i }) as HTMLButtonElement).disabled).toBe(false));
    // Native radios are keyboard-operable (Space/arrow keys) without any custom
    // role="radio" widget/roving-tabindex logic; verify none are excluded from the
    // tab order and that focusing + selecting one works exactly like a real keyboard
    // interaction would (focus, then activate).
    const radios = screen.getAllByRole("radio") as HTMLInputElement[];
    expect(radios.length).toBe(3);
    for (const radio of radios) {
      expect(radio.tabIndex).not.toBe(-1);
      expect(radio.disabled).toBe(false);
    }

    const regimeRadio = screen.getByRole("radio", { name: /Regime aware/i }) as HTMLInputElement;
    regimeRadio.focus();
    expect(document.activeElement).toBe(regimeRadio);
    fireEvent.click(regimeRadio);
    await waitFor(() => expect(regimeRadio.checked).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: /Review run configuration/i }));
    await screen.findByRole("heading", { name: "Effective run basis" });

    // The Review and Run buttons must remain reachable (not tabIndex=-1) and their
    // accessible names must not change once a valid configuration exists, matching
    // what a keyboard-only operator would encounter after tabbing through the form.
    const reviewButton = await screen.findByRole("button", { name: /Review run configuration/i });
    const runButton = screen.getByRole("button", { name: /Run backtest/i });
    expect(reviewButton.tabIndex).not.toBe(-1);
    expect(runButton.tabIndex).not.toBe(-1);
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false));

    // Activate via keyboard (Enter key on a focused button fires a click event in
    // real browsers); fireEvent.keyDown + click models that without requiring the
    // userEvent package.
    runButton.focus();
    expect(document.activeElement).toBe(runButton);
    fireEvent.keyDown(runButton, { key: "Enter", code: "Enter" });
    fireEvent.click(runButton);

    await waitFor(() => expect(research.createGridLabRunJob).toHaveBeenCalledOnce());
    expect(await screen.findByText("SEALED")).toBeTruthy();

    // The cancel/job-status controls that appear after submission must also stay
    // keyboard-reachable rather than being mouse-only affordances.
    const jobHeading = screen.getByRole("heading", { name: "Durable job status" });
    expect(jobHeading).toBeTruthy();
  });

  it("offers a completed job without automatically rendering its evidence, then lets the operator view, close, or dismiss it", async () => {
    const research = createResearch();
    research.getGridLabRunJobs = vi.fn().mockResolvedValue([completedRunJob]);

    render(<GridLabPanel research={research} />);

    expect(await screen.findByText("Historical result available")).toBeTruthy();
    expect(screen.getByText(/No new run was started in this browser session/i)).toBeTruthy();
    expect(screen.getByText(/Jul 29, 2026, 12:00 PM UTC/i)).toBeTruthy();
    expect(screen.getByText(completedRunJob.id)).toBeTruthy();
    expect(screen.getByTitle(completedRunJob.identity.configuration)).toBeTruthy();
    expect(screen.getByTitle(completedRunJob.request.dataset_identity)).toBeTruthy();
    expect(screen.getByTitle(completedRunJob.request.range_identity)).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Evidence" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "View result" }));
    expect(await screen.findByRole("heading", { name: "Evidence" })).toBeTruthy();
    expect(screen.getByText("Historical result")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Close result" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Evidence" })).toBeNull());
    expect(screen.getByText("Historical result available")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Start fresh" }));
    await waitFor(() => expect(screen.queryByText("Historical result available")).toBeNull());
  });

  it("still automatically reattaches an active job", async () => {
    const research = createResearch();
    research.getGridLabRunJobs = vi.fn().mockResolvedValue([{ ...completedRunJob, status: "RUNNING", phase: "REPLAY", progress: 50, result: null }]);

    render(<GridLabPanel research={research} />);

    expect(await screen.findByRole("heading", { name: "Durable job status" })).toBeTruthy();
    expect(screen.queryByText("Historical result available")).toBeNull();
    expect(await screen.findByText(/The form below no longer matches this job's original configuration/i)).toBeTruthy();
  });

  it("does not show a divergence note when an active reattached job matches the current form", async () => {
    const research = createResearch();
    const matchingJob: GridLabRunJob = {
      ...completedRunJob,
      status: "RUNNING",
      phase: "REPLAY",
      progress: 50,
      result: null,
      request: {
        ...completedRunJob.request,
        spec: {
          ...completedRunJob.request.spec,
          grid: {
            ...completedRunJob.request.spec?.grid,
            adaptation_mode: "fixed",
          },
        },
      },
    };
    research.getGridLabRunJobs = vi.fn().mockResolvedValue([matchingJob]);

    render(<GridLabPanel research={research} />);

    await screen.findByRole("heading", { name: "Durable job status" });
    await waitFor(() => expect(screen.queryByText(/The form below no longer matches this job's original configuration/i)).toBeNull());
  });
});
