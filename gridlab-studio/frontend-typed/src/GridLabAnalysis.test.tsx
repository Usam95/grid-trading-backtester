import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { GridLabAnalysis } from "./gridlab/GridLabAnalysis";
import type { GridLabRunEvidence } from "./research/port";

function evidence(overrides: Partial<GridLabRunEvidence> = {}): GridLabRunEvidence {
  return {
    schema_version: "gridlab-run-evidence/v1",
    provenance: {
      computed: true,
      unverified_sections: [],
      required_sections: ["submitted_configuration", "dataset", "engine", "epochs", "transition_evidence", "warnings"],
    },
    submitted_configuration: {
      submitted: {},
      effective: { grid: { adaptation_mode: "regime_aware" } },
      submitted_identity: "s".repeat(64),
      effective_identity: "e".repeat(64),
    },
    dataset: {
      selection: {
        actual_admitted_bytes: 1,
        archive_sync: { list_jobs_path: "", create_job_path: "", create_symbol_job_path: "" },
        blocking_reasons: [],
        browser: { archive_id: "a".repeat(64), status: "ready", retrieved_at: "2026-08-01T12:00:00Z", symbols: [], blocking_reasons: [], datasets: [] },
        dataset: {
          symbol: "ETHEUR",
          dataset_id: "d".repeat(64),
          quote_asset: "EUR",
          display_order: 1,
          interval: "1m",
          coverage: { first_date: "2025-01-01", last_date: "2025-01-02", intervals: ["1m"], known_gap_dates: [], evidence_urls: [] },
          local_coverage: { first_date: "2025-01-01", last_date: "2025-01-02", intervals: ["1m"], known_gap_dates: [], evidence_urls: [] },
          total_rows: 4,
          stored_bytes: 1,
          estimated_download_bytes: 0,
          estimated_additional_storage_bytes: 0,
          partition_count: 1,
          partition_identities: [],
          pending_partition_months: [],
          analysis_ranges: [],
          verified_ranges: [],
          partitions: [],
          quality_findings: [],
          validation: { status: "verified", rows: 4, gaps: 0, duplicates: 0, out_of_order: 0, invalid_records: 0, verified_partitions: 1, blocked_partitions: 0, total_partitions: 1, checks: [] },
          readiness: "ready",
          blocking_reasons: [],
          archive_id: "a".repeat(64),
          freshness: "2026-08-01T12:00:00Z",
        },
        dataset_identity: "d".repeat(64),
        estimated_pending_download_bytes: 0,
        estimated_pending_storage_bytes: 0,
        range_identity: "r".repeat(64),
        readiness: "ready",
        selected_range: {
          start: "2025-01-01T00:00:00Z",
          end: "2025-01-02T00:00:00Z",
          identity: "r".repeat(64),
          start_open_price: "100.0",
          end_close_price: "110.0",
        },
        strict_replay: true,
      },
      snapshot: { dataset_id: "d".repeat(64), manifest_sha256: "m".repeat(64) },
    },
    engine: {
      symbol: "ETHEUR",
      bars: 4,
      start: "2025-01-01T00:00:00Z",
      end: "2025-01-01T00:03:00Z",
      initial_cash: 10000,
      final_equity: 10450,
      fees_paid: 12.5,
      metrics: { total_return: 0.045, max_drawdown: -0.02, n_trades: 6, win_rate: 0.5 },
      benchmarks: {},
      equity_curve: [10000, 10050, 10350, 10450],
      price_curve: [100, 101, 102, 103],
      indicator_snapshots: [
        { schema_version: "regime-indicator-snapshot/v1", classifier_version: "regime-indicator-classifier/v1", bar_index: 0, timestamp: "2025-01-01T00:00:00Z", close: 100, fast_ema: 100, slow_ema: 100, ema_relationship: "flat", ema_slope: 0, rsi: 52, adx: 20, atr: 1, atr_pct: 0.01, volatility_percentile: 0.2, warmup: false, missing_values: false, state: "RANGE_NORMAL", reason: "range_normal" },
        { schema_version: "regime-indicator-snapshot/v1", classifier_version: "regime-indicator-classifier/v1", bar_index: 1, timestamp: "2025-01-01T00:01:00Z", close: 101, fast_ema: 100.5, slow_ema: 100.25, ema_relationship: "fast_above_slow", ema_slope: 0.005, rsi: 64, adx: 30, atr: 1.1, atr_pct: 0.0109, volatility_percentile: 0.4, warmup: false, missing_values: false, state: "TREND_UP", reason: "trend_up" },
        { schema_version: "regime-indicator-snapshot/v1", classifier_version: "regime-indicator-classifier/v1", bar_index: 2, timestamp: "2025-01-01T00:02:00Z", close: 102, fast_ema: 101, slow_ema: 100.5, ema_relationship: "fast_above_slow", ema_slope: 0.01, rsi: 66, adx: 34, atr: 1.2, atr_pct: 0.0117, volatility_percentile: 0.5, warmup: false, missing_values: false, state: "TREND_UP", reason: "trend_up" },
        { schema_version: "regime-indicator-snapshot/v1", classifier_version: "regime-indicator-classifier/v1", bar_index: 3, timestamp: "2025-01-01T00:03:00Z", close: 103, fast_ema: 102, slow_ema: 101, ema_relationship: "fast_above_slow", ema_slope: 0.01, rsi: 68, adx: 36, atr: 1.25, atr_pct: 0.0121, volatility_percentile: 0.55, warmup: false, missing_values: false, state: "TREND_UP", reason: "trend_up" },
      ],
      rejections: {},
      trades: [],
      liquidated: false,
    },
    epochs: [
      {
        epoch_index: 0,
        previous_epoch_index: null,
        bar_index: 1,
        timestamp: "2025-01-01T00:01:00Z",
        reason: "regime_transition",
        lower: 98,
        upper: 104,
        levels: 8,
        previous_lower: 96,
        previous_upper: 102,
        cancelled_order_tags: ["grid:1"],
        active: false,
        status: "blocked",
        decision_outcome: "BLOCK_EXPOSURE",
        confirmed_state: "TREND_DOWN",
        previous_confirmed_state: "RANGE_NORMAL",
        raw_state: "TREND_DOWN",
        raw_state_streak: 3,
        persistence_bars_required: 3,
        requested_action: "exposure_increasing_buy",
        gates: [
          { name: "state_permissions", passed: false, observed: { state: "TREND_DOWN", requested_action: "exposure_increasing_buy", allowed_actions: ["hold", "reduce_only_sell"] }, threshold: ["hold", "reduce_only_sell"], reason: "TREND_DOWN does not allow exposure_increasing_buy" },
        ],
        current_lower: 96,
        current_upper: 102,
        current_center: 99,
        proposed_lower: 98,
        proposed_upper: 104,
        proposed_center: 101,
        reconciled_base_inventory: 0.25,
        reconciled_quote_holdings: 250,
        late_fill_order_ids: ["o-1"],
        late_fill_client_tags: ["grid:1"],
        candidate_signature: ["TREND_DOWN", 98, 104, [98, 100, 102, 104]],
      },
    ],
    transition_evidence: [],
    warnings: [],
    ...overrides,
  } as GridLabRunEvidence;
}

describe("GridLabAnalysis", () => {
  it("distinguishes compact posture intervals from plan epochs and transition outcomes", () => {
    const compacted = evidence({
      schema_version: "gridlab-run-evidence/v3",
      epochs: [
        { grid_plan_epoch_id: "epoch-0", epoch_index: 0, bar_index: 0, status: null, reason: "initial" },
      ] as GridLabRunEvidence["epochs"],
      transition_evidence: [
        { epoch_index: 1, bar_index: 3, status: "failed", decision_outcome: "REQUEST_TRANSITION", reason: "regime_transition", failure_reason: "validation failed" },
        { epoch_index: 2, bar_index: 4, status: "activated", decision_outcome: "REQUEST_TRANSITION", reason: "regime_transition", confirmed_state: "RANGE_NORMAL" },
      ],
      posture_evidence: {
        schema_version: "gridlab-transition-posture-evidence/v1",
        evidence_id: "p".repeat(64),
        source_record_count: 5,
        compacted_record_count: 2,
        blocked_postures: [
          {
            posture: "BLOCK_EXPOSURE",
            first_record_index: 0,
            last_record_index: 0,
            first_bar_index: 1,
            last_bar_index: 2,
            first_timestamp: "2025-01-01T00:01:00Z",
            last_timestamp: "2025-01-01T00:02:00Z",
            duration_bars: 2,
            occurrence_count: 2,
            effective_reason: "permission denied",
            entry_record: { epoch_index: 0, bar_index: 1, status: "blocked", decision_outcome: "BLOCK_EXPOSURE", reason: "permission denied", confirmed_state: "TREND_DOWN" },
            material_reason_changes: [],
            exit: { kind: "transition_record", source_record_index: 2, bar_index: 3, status: "failed", reason: "regime_transition" },
          },
        ],
      },
    });

    render(<GridLabAnalysis evidence={compacted} />);

    expect(screen.getByRole("heading", { name: "Transition posture evidence" })).toBeTruthy();
    expect(screen.getByText("Grid plan epochs")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Blocked posture intervals", level: 4 })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Failed transitions" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Successful transitions" })).toBeTruthy();
    expect(screen.getByText("permission denied")).toBeTruthy();
  });

  it("renders a populated regime timeline and gate evidence", () => {
    render(<GridLabAnalysis evidence={evidence()} />);

    expect(screen.getByRole("heading", { name: "Evidence" })).toBeTruthy();
    expect(screen.getByRole("img", { name: "Regime timeline track" })).toBeTruthy();
    expect(screen.getAllByText("TREND_DOWN").length).toBeGreaterThan(0);

    const marker = screen.getByRole("button", { name: /Transition marker blocked · bar 1/i });
    fireEvent.click(marker);

    expect(screen.getByRole("heading", { name: "Transition details" })).toBeTruthy();
    expect(screen.getAllByText("BLOCK_EXPOSURE").length).toBeGreaterThan(0);
    expect(screen.getByText("state_permissions")).toBeTruthy();
    expect(screen.getByText("Late fill order ids")).toBeTruthy();
  });

  it("renders the source-contracted indicator series", () => {
    const legacy = evidence().engine.indicator_snapshots;
    if (!Array.isArray(legacy)) throw new Error("test fixture must use legacy rows");
    const columns = Object.fromEntries(
      Object.keys(legacy[0]).map((field) => [field, legacy.map((row) => row[field as keyof typeof row])]),
    );
    render(
      <GridLabAnalysis
        evidence={evidence({
          engine: {
            ...evidence().engine,
            indicator_snapshots: {
              schema_version: "gridlab-indicator-snapshot-chunks/v1",
              evidence_id: "i".repeat(64),
              source_count: legacy.length,
              chunk_size: 512,
              chunks: [{ first_bar_index: 0, last_bar_index: 3, columns }],
            },
          },
        })}
      />,
    );

    expect(screen.getByRole("img", { name: "Regime timeline track" })).toBeTruthy();
    expect(screen.getByRole("img", { name: "Price with EMA overlay" }).querySelectorAll("polyline").length).toBeGreaterThan(0);
  });

  it("shows an evidence-incomplete banner when provenance is not computed", () => {
    render(
      <GridLabAnalysis
        evidence={evidence({
          provenance: {
            computed: false,
            unverified_sections: ["transition_evidence"],
            required_sections: ["submitted_configuration", "dataset", "engine", "epochs", "transition_evidence", "warnings"],
          },
        })}
      />,
    );

    expect(screen.getByRole("alert").textContent).toContain("Evidence incomplete");
    expect(screen.getByRole("alert").textContent).toContain("transition_evidence");
  });

  it("renders evidence warnings when present and stays silent when absent", () => {
    const { rerender } = render(<GridLabAnalysis evidence={evidence()} />);

    expect(screen.queryByRole("heading", { name: "Warnings" })).toBeNull();

    rerender(
      <GridLabAnalysis
        evidence={evidence({
          warnings: [
            "tight_spacing_economic_risk:epoch=0:rung_fraction=0.000800:round_trip_fee_fraction=0.001000",
          ],
        })}
      />,
    );

    expect(screen.getByRole("heading", { name: "Warnings" })).toBeTruthy();
    expect(screen.getByText(/Grid spacing may not cover round-trip fees/i)).toBeTruthy();
    const rawWarnings = screen.getByText(/Technical warning details \(1\)/i).closest("details");
    expect(rawWarnings?.open).toBe(false);
    fireEvent.click(screen.getByText(/Technical warning details \(1\)/i));
    expect(rawWarnings?.open).toBe(true);
    expect(screen.getByText("tight_spacing_economic_risk:epoch=0:rung_fraction=0.000800:round_trip_fee_fraction=0.001000")).toBeTruthy();
  });

  it("groups repeated warnings and progressively discloses exposure-blocked periods", () => {
    const blockedPeriods = Array.from({ length: 64 }, (_, index) => ({
      ...evidence().epochs[0]!,
      epoch_index: index,
      bar_index: index + 50,
      activation_bar_index: index + 50,
    }));
    render(
      <GridLabAnalysis
        evidence={evidence({
          warnings: [
            "tight_spacing_economic_risk:epoch=0:rung_fraction=0.0008",
            "tight_spacing_economic_risk:epoch=1:rung_fraction=0.0008",
            "rejection:insufficient_base=14",
          ],
          epochs: blockedPeriods,
        })}
      />,
    );

    expect(screen.getByText("Grid spacing may not cover round-trip fees").closest("li")?.textContent).toContain("2 occurrences");
    expect(screen.getByText("Sell orders rejected for insufficient base asset").closest("li")?.textContent).toContain("14 rejected orders");
    expect(screen.getByText(/64 exposure-blocked periods recorded/i)).toBeTruthy();
    const preview = screen.getByRole("table", { name: "Exposure-blocked period preview" });
    expect(within(preview).getAllByRole("row")).toHaveLength(13);
    const allPeriods = screen.getByText("View all 64 exposure-blocked periods").closest("details");
    expect(allPeriods?.open).toBe(false);
    fireEvent.click(screen.getByText("View all 64 exposure-blocked periods"));
    expect(allPeriods?.open).toBe(true);
    expect(screen.getByText(/Showing 1–50 of 64.*Page 1 of 2/i)).toBeTruthy();
    const paginated = screen.getByRole("table", { name: "Paginated exposure-blocked periods" });
    expect(within(paginated).getAllByRole("row")).toHaveLength(51);
    expect((screen.getByRole("button", { name: "Previous blocked periods" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Next blocked periods" }));
    expect(screen.getByText(/Showing 51–64 of 64.*Page 2 of 2/i)).toBeTruthy();
    expect(within(paginated).getAllByRole("row")).toHaveLength(15);
    expect((screen.getByRole("button", { name: "Next blocked periods" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("provides an accessible timeline table alternative listing every transition", () => {
    render(<GridLabAnalysis evidence={evidence()} />);

    fireEvent.click(screen.getByText("Accessible timeline table"));
    const table = screen.getByRole("table", { name: /Every recorded regime transition attempt/i });
    expect(table).toBeTruthy();
    expect(within(table).getByText("blocked")).toBeTruthy();
    expect(within(table).getByText("TREND_DOWN")).toBeTruthy();
  });

  it("distinguishes no transition occurred from transition evidence unavailable", () => {
    const { rerender } = render(<GridLabAnalysis evidence={evidence({ epochs: [] })} />);

    fireEvent.click(screen.getByText("Accessible timeline table"));
    expect(screen.getByText(/No transition occurred/i)).toBeTruthy();

    rerender(
      <GridLabAnalysis
        evidence={evidence({
          epochs: [],
          provenance: {
            computed: false,
            unverified_sections: ["epochs"],
            required_sections: ["submitted_configuration", "dataset", "engine", "epochs", "transition_evidence", "warnings"],
          },
        })}
      />,
    );

    expect(screen.getByText(/Transition evidence unavailable/i)).toBeTruthy();
  });

  it("explains that provenance.computed does not require every regime cell to occur", () => {
    render(
      <GridLabAnalysis
        evidence={evidence({
          provenance: {
            computed: false,
            unverified_sections: ["transition_evidence"],
            required_sections: ["submitted_configuration", "dataset", "engine", "epochs", "transition_evidence", "warnings"],
          },
        })}
      />,
    );

    expect(screen.getByText(/does not mean every regime cell had to occur/i)).toBeTruthy();
  });

  it("distinguishes missing Ticket 48 evidence on cached v1 runs from computed zero", () => {
    render(<GridLabAnalysis evidence={evidence()} />);

    expect(screen.getByText("Turnover: Not available in this evidence version.")).toBeTruthy();
    expect(screen.getByText("Paired rung cycles: Not available in this evidence version.")).toBeTruthy();
    expect(screen.getByText("Terminal disposal: Not available in this evidence version.")).toBeTruthy();
    expect(screen.queryByText(/0 completed paired rung cycles/)).toBeNull();
  });

  it("renders a backend-computed zero paired rung cycle count", () => {
    render(
      <GridLabAnalysis
        evidence={evidence({
          schema_version: "gridlab-run-evidence/v2",
          paired_cycles: {
            available: true,
            status: "computed",
            completed_cycle_count: 0,
            completed_cycles: [],
          },
        })}
      />,
    );

    expect(screen.getByText("0 completed paired rung cycles. The backend computed this section and found no completed cycles.")).toBeTruthy();
    expect(screen.queryByText(/cycle evidence is unavailable for this run/i)).toBeNull();
  });

  it("renders unavailable paired rung cycle evidence and the backend reason without inventing zero", () => {
    render(
      <GridLabAnalysis
        evidence={evidence({
          schema_version: "gridlab-run-evidence/v2",
          paired_cycles: {
            available: false,
            status: "unavailable",
            unavailable_reason: "unbound_paired_order_obligation",
          },
        })}
      />,
    );

    expect(screen.getByText(/Backend reason: unbound_paired_order_obligation/)).toBeTruthy();
    expect(screen.queryByText(/0 completed paired rung cycles/)).toBeNull();
  });

  it("renders exact backend-provided completed cycle details", () => {
    render(
      <GridLabAnalysis
        evidence={evidence({
          schema_version: "gridlab-run-evidence/v2",
          paired_cycles: {
            available: true,
            status: "computed",
            completed_cycle_count: 1,
            completed_cycles: [{
              cycle_id: "cycle-7",
              pair_obligation_id: "pair-7",
              origin_epoch_id: "epoch-2",
              lot_id: "lot-7",
              acquisition_quote_quantity: "10.0100",
              proceeds_quote_quantity: "10.2500",
              attributable_fees: [{ asset: "EUR", quantity: "0.0100" }],
              realized_quote_result: "0.2300",
              replacement_order_id: "replacement-7",
              fixed_quote_principal: "10.0000",
            }],
          },
        })}
      />,
    );

    const table = screen.getByRole("table", { name: "Backend-computed completed paired rung cycle details" });
    expect(within(table).getByText("cycle-7")).toBeTruthy();
    expect(within(table).getByText("10.0100")).toBeTruthy();
    expect(within(table).getByText("10.2500")).toBeTruthy();
    expect(within(table).getByText("0.2300")).toBeTruthy();
    expect(within(table).getByText("0.0100 EUR")).toBeTruthy();
  });

  it("renders backend-provided turnover without deriving its totals or ratio", () => {
    render(
      <GridLabAnalysis
        evidence={evidence({
          schema_version: "gridlab-run-evidence/v2",
          turnover: {
            definition: "executed_quote_notional_divided_by_initial_quote_allocation",
            quote_asset: "EUR",
            initial_quote_allocation: 250,
            executed_quote_notional: 62.5,
            bootstrap_executed_quote_notional: 12.5,
            strategy_or_other_executed_quote_notional: 40,
            flatten_or_margin_liquidation_executed_quote_notional: 10,
            turnover_ratio: 0.25,
          },
        })}
      />,
    );

    expect(screen.getByText("62.5 EUR")).toBeTruthy();
    expect(screen.getByText("12.5 EUR")).toBeTruthy();
    expect(screen.getByText("40 EUR")).toBeTruthy();
    expect(screen.getByText("10 EUR")).toBeTruthy();
    expect(screen.getByText("0.25")).toBeTruthy();
  });

  it("distinguishes retained base holdings from no remaining base holdings", () => {
    const { rerender } = render(
      <GridLabAnalysis
        evidence={evidence({
          schema_version: "gridlab-run-evidence/v2",
          terminal_disposal: {
            terminal_disposal_status: "not_triggered",
            final_base_holdings_status: "retained_base_holdings",
            final_base_holdings: "0.125",
          },
        })}
      />,
    );

    expect(screen.getByText("Retained base holdings")).toBeTruthy();
    expect(screen.getByText("No terminal disposal was triggered; base holdings were retained.")).toBeTruthy();
    expect(screen.getByText("0.125")).toBeTruthy();

    rerender(
      <GridLabAnalysis
        evidence={evidence({
          schema_version: "gridlab-run-evidence/v2",
          terminal_disposal: {
            terminal_disposal_status: "not_triggered",
            final_base_holdings_status: "no_remaining_base_holdings",
            final_base_holdings: "0",
          },
        })}
      />,
    );

    expect(screen.getByText("No remaining base holdings")).toBeTruthy();
    expect(screen.getByText("No terminal disposal was triggered; no base holdings remained.")).toBeTruthy();
  });
});
