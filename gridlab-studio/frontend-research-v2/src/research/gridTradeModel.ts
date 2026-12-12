import type { ResearchGridTradeBarsResponse, ResearchGridTradeSectionPayload } from "./port";

/**
 * Presentation model for the Ticket 58 evidence explorer.  Every fill, order,
 * cycle, fee, disposal, and safety fact is read from the typed backend payload;
 * this module only indexes those records, maps them onto a point viewport, and
 * explains backend reason codes.
 */

export type GridTradeSection = Extract<ResearchGridTradeSectionPayload, { status: "computed" }>;
type Computed<K extends keyof GridTradeSection> = Extract<GridTradeSection[K], { status: "computed" }>;
type Unavailable<K extends keyof GridTradeSection> = Extract<GridTradeSection[K], { status: "unavailable" }>;
type Items<K extends keyof GridTradeSection> = NonNullable<Computed<K> extends { items?: infer I } ? I : never>;

export type GridTradeFill = Items<"fills">[number];
export type GridTradeOrder = Items<"orders">[number];
export type GridTradeCycle = Items<"cycles">[number];
export type GridTradeObligation = Items<"obligations">[number];
export type GridTradeCandlePoint = Items<"candles">[number];
export type GridTradeEpochRecord = Items<"epochs">[number];
export type GridTradeRung = Items<"rungs">[number];
export type GridTradeAdaptationState = Items<"adaptation_states">[number];
export type GridTradeTransition = Items<"adaptation_transitions">[number];
export type GridTradeSafetyEvent = Items<"safety_events">[number];
export type GridTradeDimensionKey = Exclude<keyof GridTradeSection, "status" | "schema_version" | "identity" | "sampling">;
export type GridTradeUnavailableDimension<K extends GridTradeDimensionKey> = Unavailable<K>;

export type EvidenceKind = "fill" | "order_placed" | "order_cancelled" | "safety" | "transition" | "disposal";

/** Generated list fields are optional; an unavailable dimension has no items. */
export function itemsOf<T>(dimension: { status: "computed"; items?: T[] | null } | { status: "unavailable" }): T[] {
  return dimension.status === "computed" ? dimension.items ?? [] : [];
}

export interface EvidenceEntry {
  id: string;
  kind: EvidenceKind;
  barIndex: number | null;
  timestamp: string | null;
  title: string;
  side: string | null;
  fill?: GridTradeFill;
  order?: GridTradeOrder;
  safety?: GridTradeSafetyEvent;
  transition?: GridTradeTransition;
  disposalStatus?: "triggered" | "not_triggered";
  disposalEventIds?: string[];
}

export interface Viewport {
  start: number;
  end: number;
}

export const REASON_EXPLANATIONS: Record<string, string> = {
  legacy_artifact_without_grid_trade_trace:
    "This artifact was written before the canonical trace existed. Nothing in this view is reconstructed for it.",
  run_incomplete_trace: "The canonical run did not complete its adaptation trace, so this dimension is not claimed.",
  accounting_projection_unavailable:
    "The canonical accounting projection could not bind this dimension, so orders, cycles, and fees are not shown as computed.",
  not_recorded_by_canonical_source: "The canonical engine did not record this dimension for this run.",
  fill_not_bound_to_allocation_projection:
    "This engine fill could not be matched one-to-one to an allocation ledger entry, so its fee is withheld.",
  fee_source_mismatch: "The ledger fee disagrees with the engine fill fee, so the fee is withheld.",
  order_not_managed_by_grid_projection: "This order is not a managed grid order in the canonical projection.",
  per_bar_balance_checkpoints_not_recorded:
    "Only the terminal balance checkpoint is recorded; intermediate balances are not claimed.",
  event_budget_exceeded:
    "The material event count exceeds the declared budget, so the trace is withheld rather than truncated.",
  serialization_budget_exceeded: "The typed trace exceeds the declared size budget and is withheld rather than truncated.",
  source_identity_mismatch: "The canonical source records disagree about identity, so this dimension is withheld.",
  fee_asset_not_recorded_by_canonical_source:
    "The canonical fill records a fee amount without an asset. The fee asset is withheld rather than assumed to be the quote asset.",
  non_quote_fee_asset_not_supported_by_canonical_engine:
    "The canonical simulator has no declared funding or valuation for this fee asset.",
  exact_source_budget_exceeded:
    "This result has more source bars than the exact-source budget, so aggregate points cannot be expanded.",
};

export function explainReason(code: string | null | undefined, detail?: string | null): string {
  if (code && REASON_EXPLANATIONS[code]) return REASON_EXPLANATIONS[code];
  return detail ?? "The backend did not record a reason for this dimension.";
}

export function fillKindLabel(kind: GridTradeFill["fill_kind"]): string {
  if (kind === "partial") return "Partial fill: the order still has remaining quantity.";
  if (kind === "complete") return "Complete fill: this fill finished the order.";
  return "Fill kind unknown: no placement record binds the order quantity.";
}

export function fillReasonLabel(reason: string): string {
  switch (reason) {
    case "limit":
      return "Resting limit order filled by the engine.";
    case "market":
      return "Market order executed by the engine.";
    case "flatten":
      return "Terminal disposal fill recorded by the engine.";
    case "liquidation":
      return "Forced liquidation fill recorded by the engine.";
    case "bootstrap":
      return "Bootstrap inventory fill recorded by the engine.";
    default:
      return `Engine fill reason: ${reason}.`;
  }
}

/** Index every exact record a marker or table row can select, keyed by its backend identity. */
export function indexEvidence(section: GridTradeSection): Map<string, EvidenceEntry> {
  const index = new Map<string, EvidenceEntry>();
  {
    for (const fill of itemsOf(section.fills)) {
      index.set(fill.fill_event_id, {
        id: fill.fill_event_id,
        kind: "fill",
        barIndex: fill.bar_index,
        timestamp: fill.timestamp,
        title: `${fill.side === "BUY" ? "Buy" : "Sell"} fill ${fill.sequence_in_order} of order ${fill.order_id}`,
        side: fill.side,
        fill,
      });
    }
  }
  {
    for (const order of itemsOf(section.orders)) {
      index.set(order.placed_event_id, {
        id: order.placed_event_id,
        kind: "order_placed",
        barIndex: order.placed_bar_index,
        timestamp: order.placed_timestamp,
        title: `${order.side === "BUY" ? "Buy" : "Sell"} order ${order.order_id} placed`,
        side: order.side,
        order,
      });
      if (order.cancelled_event_id && order.cancelled_bar_index != null) {
        index.set(order.cancelled_event_id, {
          id: order.cancelled_event_id,
          kind: "order_cancelled",
          barIndex: order.cancelled_bar_index,
          timestamp: null,
          title: `Order ${order.order_id} cancelled (${order.cancel_reason ?? "reason not recorded"})`,
          side: order.side,
          order,
        });
      }
    }
  }
  {
    for (const safety of itemsOf(section.safety_events)) {
      index.set(safety.event_id, {
        id: safety.event_id,
        kind: "safety",
        barIndex: safety.bar_index ?? null,
        timestamp: safety.timestamp ?? null,
        title: `Safety: ${safety.kind.replaceAll("_", " ")}`,
        side: null,
        safety,
      });
    }
  }
  {
    for (const transition of itemsOf(section.adaptation_transitions)) {
      index.set(transition.transition_id, {
        id: transition.transition_id,
        kind: "transition",
        barIndex: transition.bar_index ?? null,
        timestamp: transition.timestamp ?? null,
        title: transition.status === "failed" ? "Grid transition failed"
          : `Adaptation transition ${transition.from_epoch_index ?? "unrecorded"} to ${transition.to_epoch_index ?? "unrecorded"}`,
        side: null,
        transition,
      });
    }
  }
  if (section.terminal_disposal.status === "computed") {
    itemsOf(section.terminal_disposal).forEach((disposal, position) => {
      index.set(`terminal-disposal:${position}`, {
        id: `terminal-disposal:${position}`,
        kind: "disposal",
        barIndex: null,
        timestamp: null,
        title: `Terminal disposal ${disposal.status.replaceAll("_", " ")}`,
        side: null,
        disposalStatus: disposal.status,
        disposalEventIds: disposal.triggering_event_ids,
      });
    });
  }
  return index;
}

/** The point whose exact or aggregate range contains a source bar. */
export function pointIndexForBar(points: GridTradeCandlePoint[], bar: number): number {
  let low = 0;
  let high = points.length - 1;
  while (low <= high) {
    const middle = (low + high) >> 1;
    const point = points[middle];
    if (bar < point.start_bar_index) high = middle - 1;
    else if (bar > point.end_bar_index) low = middle + 1;
    else return middle;
  }
  return -1;
}

export function clampViewport(viewport: Viewport, count: number, minimumSpan = 8): Viewport {
  if (count <= 0) return { start: 0, end: 0 };
  const span = Math.min(count - 1, Math.max(minimumSpan - 1, viewport.end - viewport.start));
  let start = Math.max(0, Math.min(viewport.start, count - 1 - span));
  start = Math.round(start);
  return { start, end: Math.min(count - 1, start + span) };
}

export function fullViewport(count: number): Viewport {
  return { start: 0, end: Math.max(0, count - 1) };
}

export function zoomViewport(viewport: Viewport, count: number, anchor: number, factor: number): Viewport {
  const span = viewport.end - viewport.start;
  const nextSpan = Math.max(7, Math.round(span * factor));
  const ratio = span === 0 ? 0.5 : (anchor - viewport.start) / span;
  const start = Math.round(anchor - ratio * nextSpan);
  return clampViewport({ start, end: start + nextSpan }, count);
}

export function panViewport(viewport: Viewport, count: number, delta: number): Viewport {
  return clampViewport({ start: viewport.start + delta, end: viewport.end + delta }, count);
}

export type RangePreset = "all" | "last_25_percent" | "first_25_percent" | "last_100_points";

export const RANGE_PRESET_LABELS: Record<RangePreset, string> = {
  all: "All",
  last_25_percent: "Last 25%",
  first_25_percent: "First 25%",
  last_100_points: "Last 100 points",
};

export function presetViewport(preset: RangePreset, count: number): Viewport {
  const last = Math.max(0, count - 1);
  switch (preset) {
    case "last_25_percent":
      return clampViewport({ start: Math.floor(last * 0.75), end: last }, count);
    case "first_25_percent":
      return clampViewport({ start: 0, end: Math.floor(last * 0.25) }, count);
    case "last_100_points":
      return clampViewport({ start: Math.max(0, last - 99), end: last }, count);
    default:
      return fullViewport(count);
  }
}

/** Human-readable disclosure of how many source bars each returned point represents. */
export function samplingDisclosure(section: GridTradeSection): string {
  const { sampling } = section;
  if (sampling.aggregate_point_count === 0) {
    return `All ${sampling.source_bar_count} source bars are returned as exact candles.`;
  }
  return (
    `Showing ${sampling.retained_point_count} points for ${sampling.source_bar_count} source bars: ` +
    `${sampling.exact_point_count} exact candles and ${sampling.aggregate_point_count} aggregate points ` +
    `(non-event buckets of up to ${sampling.bucket_size_bars} bars). Event-bearing bars are always exact.`
  );
}

/** Adaptation bands from ordered backend state records; each band runs to the next recorded state. */
export function adaptationBands(
  section: GridTradeSection,
): Array<{ startBar: number; endBar: number; state: string }> {
  if (section.adaptation_states.status !== "computed") return [];
  const states = itemsOf(section.adaptation_states)
    .filter((item) => item.bar_index != null && item.regime_state)
    .sort((left, right) => (left.bar_index as number) - (right.bar_index as number));
  const lastBar = section.sampling.source_bar_count - 1;
  return states.map((state, position) => {
    const next = states[position + 1];
    return {
      startBar: state.bar_index as number,
      endBar: next ? (next.bar_index as number) - 1 : lastBar,
      state: state.regime_state as string,
    };
  });
}

export function nearestAdaptationState(
  section: GridTradeSection,
  bar: number | null,
): GridTradeAdaptationState | undefined {
  if (bar == null || section.adaptation_states.status !== "computed") return undefined;
  let best: GridTradeAdaptationState | undefined;
  for (const item of itemsOf(section.adaptation_states)) {
    if (item.bar_index == null || item.bar_index > bar) continue;
    if (!best || (best.bar_index ?? -1) <= item.bar_index) best = item;
  }
  return best;
}

export type ExactBar = Extract<ResearchGridTradeBarsResponse, { status: "computed" }>["bars"][number];

/** Aggregate points may be expanded only within the backend's per-request bar budget. */
export const MAX_EXPANSION_BARS = 4096;

export function expandableRange(point: GridTradeCandlePoint): { start: number; end: number } | null {
  if (point.kind !== "aggregate" || point.bar_count > MAX_EXPANSION_BARS) return null;
  return { start: point.start_bar_index, end: point.end_bar_index };
}

/** Whether returned exact bars form the complete, contiguous range that was requested. */
export function exactBarsMatchRange(bars: ExactBar[], start: number, end: number): boolean {
  if (bars.length !== end - start + 1) return false;
  return bars.every((bar, offset) => bar.bar_index === start + offset);
}

/**
 * Replace the aggregate points covered by an expanded range with the backend's exact bars.
 * Points outside the range are untouched; no candle or event is synthesised here.
 */
export function mergeExactBars(
  points: GridTradeCandlePoint[],
  expansion: { start: number; end: number; bars: ExactBar[] } | null,
): GridTradeCandlePoint[] {
  if (!expansion || expansion.bars.length === 0) return points;
  const exact: GridTradeCandlePoint[] = expansion.bars.map((bar) => ({
    point_id: `bar:${bar.bar_index}`,
    kind: "exact",
    start_bar_index: bar.bar_index,
    end_bar_index: bar.bar_index,
    bar_count: 1,
    start_timestamp: bar.timestamp,
    end_timestamp: bar.timestamp,
    open: bar.open,
    high: bar.high,
    low: bar.low,
    close: bar.close,
    volume: bar.volume,
    equity_at_end: bar.equity_at_end,
    event_anchor_ids: bar.event_anchor_ids ?? [],
  }));
  const merged: GridTradeCandlePoint[] = [];
  let inserted = false;
  for (const point of points) {
    const covered = point.start_bar_index >= expansion.start && point.end_bar_index <= expansion.end;
    if (!covered) {
      merged.push(point);
      continue;
    }
    if (!inserted) {
      merged.push(...exact);
      inserted = true;
    }
  }
  return merged;
}
