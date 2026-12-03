import { itemsOf, type GridTradeSection } from "../research/gridTradeModel";

/**
 * Canonical-shaped Ticket 58 fixture for component and model tests.  It is
 * synthetic: it exercises same-candle fills, a partial fill, a non-quote fee
 * asset, an unbound fee, unavailable accounting, and a late-fill safety record.
 */
export function evidenceFixture(): GridTradeSection {
  const candles = Array.from({ length: 6 }, (_, bar) => ({
    point_id: `bar:${bar}`,
    kind: "exact" as const,
    start_bar_index: bar,
    end_bar_index: bar,
    bar_count: 1,
    start_timestamp: `2026-01-01T0${bar}:00:00Z`,
    end_timestamp: `2026-01-01T0${bar}:00:00Z`,
    open: 100 - bar,
    high: 101 - bar,
    low: 95 - bar,
    close: 99 - bar,
    volume: 10 + bar,
    equity_at_end: 1000 + bar,
    event_anchor_ids: bar === 2 ? ["fill-event:1", "fill-event:2"] : [],
  }));
  const unavailable = (reason_code: string, detail = "Withheld by the backend.") => ({
    status: "unavailable" as const,
    reason_code,
    detail,
  });
  return {
    status: "computed",
    schema_version: "grid-trade-evidence/v1",
    identity: {
      symbol: "BTCEUR",
      base_asset: "BTC",
      quote_asset: "EUR",
      dataset_identity: "dataset-58",
      range_identity: "range-58",
      execution_identity: "execution-58",
      admitted_start: "2026-01-01T00:00:00Z",
      admitted_end: "2026-01-01T05:00:00Z",
      source_trace_identity: "trace-58",
    },
    sampling: {
      policy: "event-anchored-ohlcv-buckets/v1",
      point_budget: 4096,
      source_bar_count: 6,
      retained_point_count: 6,
      exact_point_count: 6,
      aggregate_point_count: 0,
      event_anchor_bar_count: 3,
      bucket_size_bars: 1,
      aggregation: "exact",
    },
    candles: { status: "computed", source_identity: "c", items: candles },
    epochs: {
      status: "computed",
      source_identity: "e",
      items: [{ epoch_record_id: "epoch-record:0", grid_plan_epoch_id: "epoch-0", epoch_index: 0, bar_index: 0, status: "activated", lower: 90, upper: 110, levels: 2 }],
    },
    rungs: {
      status: "computed",
      source_identity: "r",
      items: [{ rung_id: "rung-1", grid_plan_epoch_id: "epoch-0", side: "BUY", paired_rung_id: "rung-2", placed_prices: ["96"], requested_base_quantities: ["1"], fixed_quote_principals: ["96"], managed_order_ids: ["o1"] }],
    },
    orders: {
      status: "computed",
      source_identity: "o",
      items: [
        {
          order_id: "o1",
          managed: true,
          grid_plan_epoch_id: "epoch-0",
          rung_id: "rung-1",
          paired_rung_id: "rung-2",
          side: "BUY",
          price: "96",
          quantity: "2",
          placed_event_id: "placed-event:0",
          placed_bar_index: 0,
          placed_timestamp: "2026-01-01T00:00:00Z",
          final_state: "CANCELLED",
          cancelled_event_id: "cancelled-event:5",
          cancelled_bar_index: 5,
          cancel_reason: "cancel",
          fill_event_ids: ["fill-event:1", "fill-event:2"],
          paired_obligation_id: null,
          lot_id: "lot:o1",
        },
      ],
    },
    fills: {
      status: "computed",
      source_identity: "f",
      items: [
        {
          fill_event_id: "fill-event:1",
          order_id: "o1",
          sequence_in_order: 1,
          bar_index: 2,
          timestamp: "2026-01-01T02:00:00Z",
          side: "BUY",
          price: "96",
          base_quantity: "0.5",
          quote_quantity: "48",
          fill_kind: "partial",
          reason: "limit",
          grid_plan_epoch_id: "epoch-0",
          rung_id: "rung-1",
          lot_id: "lot:o1",
          ledger_entry_id: "fill:o1:1",
          paired_obligation_id: null,
          fee: { status: "unavailable", reason_code: "fee_asset_not_recorded_by_canonical_source", detail: "Asset not recorded." },
        },
        {
          fill_event_id: "fill-event:2",
          order_id: "o1",
          sequence_in_order: 2,
          bar_index: 2,
          timestamp: "2026-01-01T02:00:00Z",
          side: "BUY",
          price: "95.5",
          base_quantity: "0.5",
          quote_quantity: "47.75",
          fill_kind: "complete",
          reason: "limit",
          grid_plan_epoch_id: "epoch-0",
          rung_id: "rung-1",
          lot_id: "lot:o1",
          ledger_entry_id: null,
          paired_obligation_id: null,
          fee: { status: "unavailable", reason_code: "fee_asset_not_recorded_by_canonical_source", detail: "Asset not recorded." },
        },
        {
          fill_event_id: "fill-event:3",
          order_id: "o2",
          sequence_in_order: 1,
          bar_index: 4,
          timestamp: "2026-01-01T04:00:00Z",
          side: "SELL",
          price: "104",
          base_quantity: "1",
          quote_quantity: "104",
          fill_kind: "unknown",
          reason: "limit",
          grid_plan_epoch_id: null,
          rung_id: null,
          lot_id: null,
          ledger_entry_id: null,
          paired_obligation_id: null,
          fee: { status: "unavailable", reason_code: "fill_not_bound_to_allocation_projection", detail: "Not bound." },
        },
      ],
    },
    cycles: unavailable("accounting_projection_unavailable", "Paired cycles are withheld."),
    obligations: unavailable("accounting_projection_unavailable", "Obligations are withheld."),
    terminal_disposal: {
      status: "computed",
      source_identity: "t",
      items: [{ status: "not_triggered", triggering_event_ids: [], final_base_holdings: "0", final_base_holdings_status: "no_remaining_base_holdings", residual_classifications: null }],
    },
    inventory_checkpoints: unavailable("accounting_projection_unavailable"),
    accounting_checkpoints: unavailable("accounting_projection_unavailable"),
    adaptation_states: unavailable("run_incomplete_trace", "No adaptation trace."),
    adaptation_transitions: unavailable("run_incomplete_trace", "No adaptation trace."),
    safety_events: {
      status: "computed",
      source_identity: "s",
      coverage: "partial",
      detail: "Posture evidence is absent.",
      items: [{ event_id: "late-fill-record:0", kind: "late_fill_during_cancellation", bar_index: 4, timestamp: "2026-01-01T04:00:00Z", reason: "late fill", source_reference: "epoch-record:0" }],
    },
    performance: { status: "computed", source_identity: "p", items: [{ linked_section: "performance", series_channel: "equity_at_end", bar_count: 6, final_equity: "1005" }] },
  } as unknown as GridTradeSection;
}

/** Replaces bars 0-1 with one aggregate point, as the backend returns for a wider range. */
export function withAggregatePoint(section: GridTradeSection): GridTradeSection {
  const candles = itemsOf(section.candles);
  const first = candles[0];
  const second = candles[1];
  const aggregate = {
    ...first,
    point_id: "aggregate:0-1",
    kind: "aggregate" as const,
    end_bar_index: 1,
    bar_count: 2,
    end_timestamp: second.end_timestamp,
    high: Math.max(first.high, second.high),
    low: Math.min(first.low, second.low),
    close: second.close,
    volume: first.volume + second.volume,
    equity_at_end: second.equity_at_end,
  };
  return {
    ...section,
    sampling: { ...section.sampling, retained_point_count: candles.length - 1, exact_point_count: candles.length - 2, aggregate_point_count: 1 },
    candles: { ...section.candles, items: [aggregate, ...candles.slice(2)] },
  } as GridTradeSection;
}

/** The exact bars the backend returns for an inclusive range, built from the same fixture candles. */
export function exactBarsFor(section: GridTradeSection, start: number, end: number) {
  return itemsOf(section.candles)
    .slice(start, end + 1)
    .map((point) => ({
      bar_index: point.start_bar_index,
      timestamp: point.start_timestamp,
      open: point.open,
      high: point.high,
      low: point.low,
      close: point.close,
      volume: point.volume,
      equity_at_end: point.equity_at_end,
      event_anchor_ids: point.event_anchor_ids ?? [],
    }));
}
