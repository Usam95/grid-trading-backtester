import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TestnetReportView } from "./TestnetReportView";
import type { ReportGrid, TestnetCheckpoint, TestnetReportPresentation } from "./testnet-report";

function grid(symbol: string): ReportGrid {
  return {
    grid_id: symbol.toLowerCase(), symbol, allocation_id: `allocation-${symbol}`, run_id: `run-${symbol}`,
    effective_profile_id: `profile-${symbol}`, epoch_ids: [`epoch-${symbol}`],
    profile: {
      allocated_quote: { value: "60.00" }, principal_quote: { value: "15.00" },
      local_max_open_buy_notional: { value: "19.00" }, level_count_including_bounds: 3,
      candle_interval: "1m", spacing: "GEOMETRIC",
    },
    balances: symbol === "ETHUSDT" ? { ETH: "0.003996", USDT: "54.00" } : { USDT: "60.00" },
    current_equity_quote: symbol === "ETHUSDT" ? null : "60.00",
    unvalued_assets: symbol === "ETHUSDT" ? ["ETH"] : [],
  };
}

const checkpoint: TestnetCheckpoint = {
  account_id: "testnet-local", account_scope_id: "scope-a", campaign_id: "campaign-a",
  generation_id: "generation-a", manifest_id: "manifest-a", source_checkpoint_id: "sha256:checkpoint",
  source_revision: "controlled-build", cutoff: "2026-12-11T12:00:00Z",
  source_times: { exchange_update: "2026-12-11T11:59:58Z", received: "2026-12-11T11:59:59Z" },
  source_coverage_complete: true,
  grids: ["ETHUSDT", "BTCUSDT", "SOLUSDT", "ADAUSDT", "XRPUSDT"].map(grid),
  canonical_account_balances: { USDT: "384.00", ETH: "0.003996" },
  expected_unallocated_balances: { USDT: "90.00" },
  outside_account_balances: { USDT: "90.00" },
  unexplained_native_differences: {}, unsettled_native_deltas: {},
  unresolved_execution_ids: [], conflict_execution_ids: [], reason_codes: [],
  fees: { complete: true, by_asset: { ETH: "0.000004" } },
  valuation: { complete: false, missing_assets: ["ETH"], fee_conversion_complete: false, market_marks: [] },
  epoch_configurations: [{
    epoch_id: "epoch-ETHUSDT", allocation_id: "allocation-ETHUSDT",
    configuration_id: "config-ETHUSDT", configuration: { fixed_quote_principal: { value: "15.00" } },
  }],
  admission_decisions: [{
    decision_sequence: 4, allocation_id: "allocation-ETHUSDT",
    request_identity: "req-known", admitted: false, reason: "shared_open_buy_cap_exceeded", posting_batch_id: null,
  }],
  posting_references: [{
    allocation_id: "allocation-ETHUSDT", processing_position: 5,
    batch_id: "batch-fill", source_event_id: "execution-42",
  }],
  executions: [{
    execution_identity: "execution-42", status: "APPLIED", symbol: "ETHUSDT", side: "BUY", trade_id: 42,
    exchange_time: "2026-12-11T11:59:58Z", base_quantity: "0.004", quote_quantity: "6",
    fee_asset: "ETH", fee_quantity: "0.000004", fee_value_quote: null, posting_batch_id: "batch-fill",
  }],
};

const presentation: TestnetReportPresentation = {
  status: "CURRENT", sequence: 2, checkpoint, last_good_age_microseconds: 1_000_000,
  publication_lag_microseconds: 2_000_000, missing_sequence_range: null, producer_health: "UNKNOWN",
};

describe("Testnet report", () => {
  afterEach(() => vi.restoreAllMocks());

  it("distinguishes a blocked paired obligation from venue orders and older projections", async () => {
    const btc = grid("BTCUSDT");
    const sell = { side: "SELL", state: "ACTIVE", requested_base_quantity: "0.00032" };
    btc.orders = [
      { ...sell, managed_order_id: "legacy" },
      { ...sell, managed_order_id: "pair", execution_state: "INTERNAL_OBLIGATION", paired_obligation: {
        id: "pair-id", lot_id: "lot-1", origin_order_id: "origin", origin_fill_id: "trade-775288",
        acquired_base: "0.00032", intended_price: "48000", age_seconds: 0,
        net_base: "0.00031968", paired_base: "0.00031", residual_base: "0.00000968", sold_base: "0",
      } },
      { ...sell, managed_order_id: "queued", execution_state: "AWAITING_DISPATCH" },
      { ...sell, managed_order_id: "sent", execution_state: "VENUE_ACKNOWLEDGED", venue_order_id: "42" },
    ];
    const report = { ...checkpoint, grids: [btc], fill_reactions: {
      fill: { grid_id: btc.grid_id, side: "SELL", state: "BLOCKED", reason: "quote_unavailable_or_stale" },
    } };
    render(<TestnetReportView load={async () => ({ ...presentation, checkpoint: report })} />);
    fireEvent.click(await screen.findByRole("button", { name: "Inspect BTCUSDT" }));
    fireEvent.click(screen.getByText("Orders and completed cycles"));
    expect(screen.getByText("SELL follow-on · blocked · quote unavailable or stale")).toBeTruthy();
    expect(screen.getByText("SELL · internal obligation")).toBeTruthy();
    expect(screen.getByText(/Time since originating fill at checkpoint 0 s/)).toBeTruthy();
    expect(screen.getByText(/Gross acquired 0.00032 · Intended price 48000/)).toBeTruthy();
    expect(screen.getByText("Sold 0 · Residual 0.00000968")).toBeTruthy();
    expect(screen.getByText("trade-775288")).toBeTruthy();
    expect(screen.getByText("SELL · awaiting dispatch")).toBeTruthy();
    expect(screen.getByText("SELL · venue acknowledged")).toBeTruthy();
    expect(screen.getByText("Venue order 42")).toBeTruthy();
    expect(screen.queryByText("SELL · active")).toBeNull();
  });

  it("shows all five grids and focuses the selected read-only evidence", async () => {
    render(<TestnetReportView load={async () => presentation} />);
    const table = await screen.findByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(6);
    expect(within(table).getByText("Incomplete")).toBeTruthy();
    expect(screen.getByText("Fee conversion incomplete")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Inspect ETHUSDT" }));
    const heading = screen.getByRole("heading", { name: "ETHUSDT evidence" });
    expect(document.activeElement).toBe(heading);
    const detail = screen.getByRole("region", { name: "ETHUSDT evidence" });
    const refusal = within(detail).getByText("Admission and refusals (1)");
    fireEvent.click(refusal);
    expect(within(detail).getByText("shared open buy cap exceeded")).toBeTruthy();
    expect(within(detail).getByText("Posting references (1)")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Download checkpoint" }).getAttribute("href"))
      .toBe("/api/studio/testnet-reports/portable?checkpoint_id=sha256%3Acheckpoint");
  });

  it("keeps the last verified snapshot across refresh failure", async () => {
    const load = vi.fn<() => Promise<TestnetReportPresentation>>()
      .mockResolvedValueOnce(presentation)
      .mockRejectedValueOnce(new Error("reader unavailable"));
    render(<TestnetReportView load={load} />);
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Refresh evidence" }));
    expect(await screen.findByText("Refresh unavailable · Showing the last verified checkpoint")).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
  });
});
