import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { GridLabComparison, type GridLabComparisonRun } from "./gridlab/GridLabComparison";
import type { GridLabRunEvidence } from "./research/port";

function runEvidence(finalEquity: number, feesPaid: number, totalReturn: number): GridLabRunEvidence {
  return {
    schema_version: "gridlab-run-evidence/v1",
    provenance: { computed: true, unverified_sections: [], required_sections: [] },
    submitted_configuration: { submitted: {}, effective: { grid: { adaptation_mode: "fixed" } }, submitted_identity: "s", effective_identity: "e" },
    dataset: {
      selection: {
        actual_admitted_bytes: 1,
        analysis_readiness: "ready",
        archive_sync: { list_jobs_path: "", create_job_path: "", create_symbol_job_path: "" },
        blocking_reasons: [],
        browser: { archive_id: "a", status: "ready", retrieved_at: "2026-08-01T12:00:00Z", symbols: [], blocking_reasons: [], datasets: [] },
        dataset: null,
        dataset_identity: "d",
        estimated_pending_download_bytes: 0,
        estimated_pending_storage_bytes: 0,
        range_identity: "r",
        readiness: "ready",
        selected_range: null,
        strict_replay: true,
        strict_replay_readiness: "ready",
      },
      snapshot: {},
    },
    engine: {
      symbol: "ETHEUR",
      bars: 10,
      start: "2025-01-01T00:00:00Z",
      end: "2025-01-01T00:09:00Z",
      initial_cash: 10000,
      final_equity: finalEquity,
      fees_paid: feesPaid,
      metrics: { total_return: totalReturn, max_drawdown: -0.03, n_trades: 4, win_rate: 0.5 },
      benchmarks: {},
      equity_curve: [10000, finalEquity],
      price_curve: [100, 101],
      indicator_snapshots: [],
      rejections: {},
      trades: [],
      liquidated: false,
    },
    epochs: [],
    transition_evidence: [],
    warnings: [],
  } as GridLabRunEvidence;
}

describe("GridLabComparison", () => {
  it("renders side-by-side baseline comparison and raw deltas", () => {
    const runs: GridLabComparisonRun[] = [
      { label: "Regime aware", mode: "regime_aware", evidence: runEvidence(10500, 9, 0.05) },
      { label: "Fixed", mode: "fixed", evidence: runEvidence(10100, 11, 0.01) },
      { label: "Legacy price drift", mode: "legacy_price_drift", evidence: runEvidence(10300, 10, 0.03) },
    ];
    const onRunBaselines = vi.fn();

    render(<GridLabComparison runs={runs} quoteAsset="EUR" onRunBaselines={onRunBaselines} />);

    expect(screen.getByRole("heading", { name: "Baseline comparison" })).toBeTruthy();
    expect(screen.getByText("REGIME AWARE")).toBeTruthy();
    expect(screen.getByText("FIXED")).toBeTruthy();
    expect(screen.getByText("LEGACY RECENTER")).toBeTruthy();
    expect(screen.getByText("Raw delta vs regime-aware")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Run fixed and legacy baselines/i }));
    expect(onRunBaselines).toHaveBeenCalledOnce();
  });

  it("labels a Fixed current run as Fixed, never as Regime aware", () => {
    const runs: GridLabComparisonRun[] = [
      { label: "Fixed", mode: "fixed", isCurrent: true, evidence: runEvidence(10100, 11, 0.01) },
    ];
    render(<GridLabComparison runs={runs} regimeAwareRequiredHint="Run Regime aware to enable baseline comparison." />);

    expect(screen.getByText("FIXED")).toBeTruthy();
    expect(screen.queryByText("REGIME AWARE")).toBeNull();
    expect(screen.getByText(/current/i)).toBeTruthy();
  });

  it("labels a Legacy price drift current run as Legacy, never as Regime aware", () => {
    const runs: GridLabComparisonRun[] = [
      { label: "Legacy price drift", mode: "legacy_price_drift", isCurrent: true, evidence: runEvidence(10300, 10, 0.03) },
    ];
    render(<GridLabComparison runs={runs} regimeAwareRequiredHint="Run Regime aware to enable baseline comparison." />);

    expect(screen.getByText("LEGACY RECENTER")).toBeTruthy();
    expect(screen.queryByText("REGIME AWARE")).toBeNull();
  });

  it("does not show regime-aware deltas unless a genuine regime-aware evidence result exists", () => {
    const runs: GridLabComparisonRun[] = [
      { label: "Fixed", mode: "fixed", isCurrent: true, evidence: runEvidence(10100, 11, 0.01) },
    ];
    render(<GridLabComparison runs={runs} regimeAwareRequiredHint="Run Regime aware to enable baseline comparison." />);

    expect(screen.queryByText("Raw delta vs regime-aware")).toBeNull();
    expect(screen.getByText(/Regime-aware deltas appear once a Regime aware run has completed/i)).toBeTruthy();
  });

  it("shows a prompt instead of a baseline button when the current run is not regime-aware", () => {
    const runs: GridLabComparisonRun[] = [
      { label: "Fixed", mode: "fixed", isCurrent: true, evidence: runEvidence(10100, 11, 0.01) },
    ];
    render(<GridLabComparison runs={runs} regimeAwareRequiredHint="Run Regime aware to enable baseline comparison." />);

    expect(screen.queryByRole("button", { name: /Run fixed and legacy baselines/i })).toBeNull();
    expect(screen.getByText("Run Regime aware to enable baseline comparison.")).toBeTruthy();
  });

  it("shows guidance when no evidence exists yet instead of an empty table", () => {
    const runs: GridLabComparisonRun[] = [
      { label: "Fixed", mode: "fixed", isCurrent: true },
    ];
    render(<GridLabComparison runs={runs} />);

    expect(screen.getByText(/Run a backtest above to see evidence here/i)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });
});
