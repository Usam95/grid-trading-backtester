import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import "./GridTradeExplorer.css";

import {
  REASON_EXPLANATIONS,
  RANGE_PRESET_LABELS,
  adaptationBands,
  clampViewport,
  expandableRange,
  explainReason,
  mergeExactBars,
  type ExactBar,
  fillKindLabel,
  fillReasonLabel,
  fullViewport,
  indexEvidence,
  itemsOf,
  nearestAdaptationState,
  panViewport,
  pointIndexForBar,
  presetViewport,
  samplingDisclosure,
  zoomViewport,
  type EvidenceEntry,
  type GridTradeCandlePoint,
  type GridTradeCycle,
  type GridTradeFill,
  type GridTradeSafetyEvent,
  type GridTradeSection,
  type RangePreset,
  type Viewport,
} from "../research/gridTradeModel";

type Layer = "candles" | "volume" | "rungs" | "orders" | "fills" | "connectors" | "bands" | "safety" | "epochs" | "equity";
type EventFilter = "all" | "fills" | "orders" | "safety" | "transitions" | "disposal";

const LAYER_LABELS: Record<Layer, string> = {
  candles: "Price candles",
  volume: "Volume",
  rungs: "Grid rungs",
  orders: "Placed orders",
  fills: "Fill markers",
  connectors: "Paired-cycle connectors",
  bands: "Adaptation bands",
  safety: "Safety events",
  epochs: "Epoch boundaries",
  equity: "Equity series",
};

const DEFAULT_LAYERS: Record<Layer, boolean> = {
  candles: true,
  volume: true,
  rungs: true,
  orders: true,
  fills: true,
  connectors: true,
  bands: true,
  safety: true,
  epochs: true,
  equity: false,
};

const WIDTH = 960;
const PRICE_TOP = 12;
const PRICE_HEIGHT = 250;
const VOLUME_TOP = 272;
const VOLUME_HEIGHT = 56;
const EQUITY_TOP = 340;
const EQUITY_HEIGHT = 70;
const LEFT = 56;
const RIGHT = 12;
const PLOT_WIDTH = WIDTH - LEFT - RIGHT;
const TABLE_CAP = 500;
const MARKER_SPACING = 12;

const num = (value: string | number | null | undefined): number => (value == null ? NaN : Number(value));

function cycleEvidenceLabel(section: GridTradeSection): string {
  if (section.cycles.status === "unavailable") {
    return `Paired-cycle evidence unavailable: ${section.cycles.detail || explainReason(section.cycles.reason_code)}`;
  }
  if (!section.cycles.items) {
    return "Paired-cycle evidence computed; completed-cycle count was not reported.";
  }
  const count = itemsOf(section.cycles).length;
  return `Paired-cycle evidence computed: ${count} completed ${count === 1 ? "cycle" : "cycles"}.`;
}

const EVENT_FILTER_LABELS: Record<EventFilter, string> = {
  all: "All evidence",
  fills: "Fills",
  orders: "Orders",
  safety: "Safety",
  transitions: "Adaptation transitions",
  disposal: "Terminal disposal",
};

function matchesFilter(entry: EvidenceEntry, filter: EventFilter): boolean {
  switch (filter) {
    case "fills":
      return entry.kind === "fill";
    case "orders":
      return entry.kind === "order_placed" || entry.kind === "order_cancelled";
    case "safety":
      return entry.kind === "safety";
    case "transitions":
      return entry.kind === "transition";
    case "disposal":
      return entry.kind === "disposal";
    default:
      return true;
  }
}

export type GridTradeExpansion =
  | { status: "idle" }
  | { status: "loading"; start: number; end: number }
  | { status: "ready"; start: number; end: number; bars: ExactBar[] }
  | { status: "error"; start: number; end: number; message: string }
  | { status: "unavailable"; message: string };

const IDLE_EXPANSION: GridTradeExpansion = { status: "idle" };

export function GridTradeEvidence({
  section,
  expansion = IDLE_EXPANSION,
  onExpand,
  onCollapse,
}: {
  section: GridTradeSection;
  expansion?: GridTradeExpansion;
  onExpand?: (range: { start: number; end: number }) => void;
  onCollapse?: () => void;
}) {
  const sectionPoints: GridTradeCandlePoint[] = itemsOf(section.candles);
  const points = useMemo(
    () =>
      mergeExactBars(
        sectionPoints,
        expansion.status === "ready" ? { start: expansion.start, end: expansion.end, bars: expansion.bars } : null,
      ),
    [sectionPoints, expansion],
  );
  const pointCount = points.length;
  const index = useMemo(() => indexEvidence(section), [section]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [layers, setLayers] = useState<Record<Layer, boolean>>(DEFAULT_LAYERS);
  const [viewport, setViewport] = useState<Viewport>(() => fullViewport(pointCount));
  const [filter, setFilter] = useState<EventFilter>("all");
  const [query, setQuery] = useState("");
  const [newest, setNewest] = useState(false);
  const [page, setPage] = useState(0);
  const [lineView, setLineView] = useState(false);
  const explorer = useRef<HTMLDivElement>(null);
  const [inViewOnly, setInViewOnly] = useState(true);
  const [selectedEpoch, setSelectedEpoch] = useState<string>("all");
  const [hovered, setHovered] = useState<number | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const chartRef = useRef<SVGSVGElement | null>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const dragStart = useRef<{ x: number; start: number; end: number } | null>(null);
  const pinchDistance = useRef<number | null>(null);

  useEffect(() => {
    setViewport(fullViewport(sectionPoints.length));
    setSelectedId(null);
    setHovered(null);
  }, [section]);

  useEffect(() => {
    if (expansion.status !== "ready") return;
    const first = pointIndexForBar(points, expansion.start);
    const last = pointIndexForBar(points, expansion.end);
    if (first >= 0 && last >= first) setViewport(clampViewport({ start: first, end: last }, points.length));
  }, [expansion, points]);

  const current = clampViewport(viewport, pointCount);
  const visibleStart = points[current.start];
  const visibleEnd = points[current.end];
  const visiblePoints = points.slice(current.start, current.end + 1);
  const visibleBarStart = visibleStart?.start_bar_index ?? 0;
  const visibleBarEnd = visibleEnd?.end_bar_index ?? -1;

  const priceMin = visiblePoints.length ? Math.min(...visiblePoints.map((point) => point.low)) : 0;
  const priceMax = visiblePoints.length ? Math.max(...visiblePoints.map((point) => point.high)) : 1;
  const slot = PLOT_WIDTH / Math.max(1, current.end - current.start + 1);
  const xForPoint = (pointIndex: number) => LEFT + (pointIndex - current.start + 0.5) * slot;
  const candleWidth = Math.max(1, Math.min(18, slot * 0.7));
  const maxVolume = Math.max(1, ...visiblePoints.map((point) => point.volume));
  const equityValues = visiblePoints.map((point) => point.equity_at_end);
  const equityMin = equityValues.length ? Math.min(...equityValues) : 0;
  const equityMax = equityValues.length ? Math.max(...equityValues) : 1;
  const yForEquity = (value: number) =>
    EQUITY_TOP + ((equityMax - value) / (equityMax - equityMin || 1)) * EQUITY_HEIGHT;

  const fills: GridTradeFill[] = itemsOf(section.fills);
  const fillsInView = fills.filter((fill) => fill.bar_index >= visibleBarStart && fill.bar_index <= visibleBarEnd);
  const fillMarkerGroups = new Map<number, number>();
  const markers = fillsInView.map((fill) => {
    const pointIndex = pointIndexForBar(points, fill.bar_index);
    const order = fillMarkerGroups.get(fill.bar_index) ?? 0;
    fillMarkerGroups.set(fill.bar_index, order + 1);
    return { fill, pointIndex, order };
  });
  const sameBarCounts = new Map<number, number>();
  fills.forEach((fill) => sameBarCounts.set(fill.bar_index, (sameBarCounts.get(fill.bar_index) ?? 0) + 1));
  const markerPosition = (fill: (typeof fills)[number], order: number) => {
    const count = sameBarCounts.get(fill.bar_index) ?? 1;
    const offset = (order - (count - 1) / 2) * MARKER_SPACING;
    return xForPoint(pointIndexForBar(points, fill.bar_index)) + offset;
  };

  const epochRanges = useMemo(() => {
    const records = itemsOf(section.epochs);
    const byEpoch = new Map<string, { id: string; index: number; startBar: number }>();
    for (const record of records) {
      if (record.bar_index == null) continue;
      const existing = byEpoch.get(record.grid_plan_epoch_id);
      if (!existing || record.bar_index < existing.startBar) {
        byEpoch.set(record.grid_plan_epoch_id, { id: record.grid_plan_epoch_id, index: record.epoch_index, startBar: record.bar_index });
      }
    }
    const sorted = [...byEpoch.values()].sort((left, right) => left.startBar - right.startBar);
    const lastBar = section.sampling.source_bar_count - 1;
    const transitions = itemsOf(section.adaptation_transitions).filter((item) => {
      const status = (item.status ?? "").toLowerCase();
      return item.decision_outcome === "REQUEST_TRANSITION" && (status.includes("failed") || status.includes("activated"));
    });
    return sorted.map((epoch, position) => {
      const nextEpochBar = position + 1 < sorted.length ? sorted[position + 1].startBar - 1 : lastBar;
      const transitionBar = transitions
        .filter((item) => (item.from_epoch_index == null || item.from_epoch_index === epoch.index)
          && item.bar_index != null && item.bar_index > epoch.startBar && item.bar_index <= nextEpochBar)
        .reduce((earliest, item) => Math.min(earliest, item.bar_index as number), Number.POSITIVE_INFINITY);
      return { ...epoch, endBar: Math.min(nextEpochBar, Number.isFinite(transitionBar) ? transitionBar - 1 : nextEpochBar) };
    });
  }, [section]);

  const visibleEpochs = epochRanges.filter((epoch) => selectedEpoch === "all" || epoch.id === selectedEpoch);
  const gridBounds = visibleEpochs.flatMap((epoch) => {
    if ((!layers.epochs && !layers.rungs) || epoch.endBar < visibleBarStart || epoch.startBar > visibleBarEnd) return [];
    const record = itemsOf(section.epochs).find((item) => item.grid_plan_epoch_id === epoch.id && item.lower != null && item.upper != null);
    return [record?.lower, record?.upper].filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  });
  const plannedLevelCount = visibleEpochs.reduce((total, epoch) => {
    const record = itemsOf(section.epochs).find((item) => item.grid_plan_epoch_id === epoch.id && item.planned_prices?.length);
    return total + (record?.planned_prices?.length ?? 0);
  }, 0);
  const plottedMin = gridBounds.length ? Math.min(priceMin, ...gridBounds) : priceMin;
  const plottedMax = gridBounds.length ? Math.max(priceMax, ...gridBounds) : priceMax;
  const gridPadding = (plottedMax - plottedMin) * 0.04 || 1;
  const yMin = plottedMin - gridPadding;
  const yMax = plottedMax + gridPadding;
  const yForPrice = (price: number) => PRICE_TOP + ((yMax - price) / (yMax - yMin)) * PRICE_HEIGHT;

  const rungLines = useMemo(() => {
    const lines: Array<{ key: string; epochId: string; epochIndex: number; price: number; startBar: number; endBar: number; rung: string; side: string }> = [];
    for (const rung of itemsOf(section.rungs)) {
      const range = epochRanges.find((epoch) => epoch.id === rung.grid_plan_epoch_id);
      if (!range) continue;
      for (const price of rung.placed_prices ?? []) {
        lines.push({
          key: `${rung.grid_plan_epoch_id}:${rung.rung_id}:${price}`,
          epochId: rung.grid_plan_epoch_id,
          epochIndex: range.index,
          price: num(price),
          startBar: range.startBar,
          endBar: range.endBar,
          rung: rung.rung_id,
          side: rung.side,
        });
      }
    }
    return lines;
  }, [section, epochRanges]);

  const connectors = useMemo(() => {
    return itemsOf(section.cycles)
      .map((cycle) => {
        const origin = fills.find((fill) => (cycle.origin_fill_event_ids ?? []).includes(fill.fill_event_id));
        const closing = fills.find((fill) => (cycle.closing_fill_event_ids ?? []).includes(fill.fill_event_id));
        return origin && closing ? { cycle, origin, closing } : null;
      })
      .filter((item): item is { cycle: GridTradeCycle; origin: GridTradeFill; closing: GridTradeFill } => item !== null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [section, fills]);

  const bands = adaptationBands(section);
  const safetyItems: GridTradeSafetyEvent[] = itemsOf(section.safety_events);

  const selected = selectedId ? index.get(selectedId) ?? null : null;
  const selectedFillOrder = selected?.fill ? markers.find((marker) => marker.fill.fill_event_id === selected.id)?.order ?? 0 : 0;

  const tableEntries = useMemo(() => {
    const all = [...index.values()].sort((left, right) => ((left.barIndex ?? -1) - (right.barIndex ?? -1)) * (newest ? -1 : 1));
    return all.filter((entry) => {
      if (query && ![entry.title, entry.id, entry.timestamp, entry.side, entry.fill?.price, entry.order?.price]
        .join(" ").toLowerCase().includes(query.trim().toLowerCase())) return false;
      if (!matchesFilter(entry, filter)) return false;
      if (inViewOnly && entry.barIndex != null) return entry.barIndex >= visibleBarStart && entry.barIndex <= visibleBarEnd;
      return true;
    });
  }, [index, filter, inViewOnly, visibleBarStart, visibleBarEnd, query, newest]);
  const pages = Math.max(1, Math.ceil(tableEntries.length / TABLE_CAP));
  const currentPage = Math.min(page, pages - 1);
  const renderedEntries = tableEntries.slice(currentPage * TABLE_CAP, (currentPage + 1) * TABLE_CAP);
  useEffect(() => {
    const selectedIndex = tableEntries.findIndex(entry => entry.id === selectedId);
    setPage(selectedIndex < 0 ? 0 : Math.floor(selectedIndex / TABLE_CAP));
  }, [selectedId, tableEntries]);

  const inspect = (id: string) => {
    const entry = index.get(id);
    setSelectedId(id);
    if (entry && !matchesFilter(entry, filter)) setFilter("all");
    if (query && !tableEntries.includes(entry!)) setQuery("");
    if (entry?.barIndex != null) {
      const pointIndex = pointIndexForBar(points, entry.barIndex);
      const sparseRange = current.end - current.start > 512;
      if (pointIndex >= 0 && (sparseRange || pointIndex < current.start || pointIndex > current.end)) {
        const start = sparseRange ? pointIndexForBar(points, Math.max(0, entry.barIndex - 200)) : pointIndex - Math.floor((current.end - current.start) / 2);
        const end = sparseRange ? pointIndexForBar(points, Math.min(section.sampling.source_bar_count - 1, entry.barIndex + 200)) : pointIndex + Math.ceil((current.end - current.start) / 2);
        setViewport(clampViewport({ start: Math.max(0, start), end: Math.max(start, end) }, pointCount));
      }
      setAnnouncement(`Selected ${entry.title} at source bar ${entry.barIndex}.`);
    } else {
      setAnnouncement(`Selected ${entry?.title ?? id}.`);
    }
  };

  const navigateTrade = (offset: number) => {
    const orderedFills = [...fills].sort((left, right) => left.bar_index - right.bar_index || left.sequence_in_order - right.sequence_in_order);
    if (!orderedFills.length) return;
    const selectedIndex = orderedFills.findIndex((fill) => fill.fill_event_id === selectedId);
    const targetIndex = selectedIndex < 0
      ? offset > 1 ? orderedFills.length - 1 : 0
      : Math.max(0, Math.min(orderedFills.length - 1, selectedIndex + offset));
    inspect(orderedFills[targetIndex].fill_event_id);
  };

  const zoomToGrid = () => {
    const ranges = visibleEpochs.map((epoch) => ({
      start: pointIndexForBar(points, epoch.startBar),
      end: pointIndexForBar(points, epoch.endBar),
    })).filter((range) => range.start >= 0 && range.end >= range.start);
    if (!ranges.length) return;
    const first = Math.min(...ranges.map((range) => range.start));
    const last = Math.max(...ranges.map((range) => range.end));
    const start = points[first].start_bar_index;
    const end = points[last].end_bar_index;
    if (onExpand && section.exact_source?.status === "computed" &&
        end - start + 1 <= section.exact_source.max_bars_per_request &&
        points.slice(first, last + 1).some((point) => point.kind === "aggregate")) {
      onExpand({ start, end });
    }
    setViewport(clampViewport({ start: first, end: last }, pointCount));
    setAnnouncement("Chart zoomed to the selected grid plan epoch range.");
  };

  const applyPreset = (preset: RangePreset) => {
    setViewport(presetViewport(preset, pointCount));
    setAnnouncement(`Range set to ${RANGE_PRESET_LABELS[preset]}.`);
  };

  const onWheel = (event: WheelEvent) => {
    if (pointCount === 0) return;
    event.preventDefault();
    const rect = (event.currentTarget as Element).getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const anchor = current.start + ratio * (current.end - current.start);
    setViewport(zoomViewport(current, pointCount, Math.round(anchor), event.deltaY < 0 ? 0.8 : 1.25));
  };

  const hasChart = pointCount > 0;
  const wheelListener = useRef<(event: WheelEvent) => void>(() => undefined);
  wheelListener.current = onWheel;
  useEffect(() => {
    const svg = chartRef.current;
    if (!svg) return;
    // Non-passive so zooming never also scrolls the page.
    const listener = (event: WheelEvent) => wheelListener.current(event);
    svg.addEventListener("wheel", listener, { passive: false });
    return () => svg.removeEventListener("wheel", listener);
  }, [hasChart]);

  const onPointerDown = (event: PointerEvent<SVGSVGElement>) => {
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    event.currentTarget.setPointerCapture?.(event.pointerId);
    if (pointers.current.size === 1) dragStart.current = { x: event.clientX, start: current.start, end: current.end };
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      pinchDistance.current = Math.hypot(a.x - b.x, a.y - b.y);
    }
  };

  const onPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    const plotX = (event.clientX - rect.left) * WIDTH / rect.width - LEFT;
    setHovered(plotX >= 0 && plotX <= PLOT_WIDTH
      ? Math.min(current.end, current.start + Math.floor(plotX / slot)) : null);
    if (!pointers.current.has(event.pointerId)) return;
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      const distance = Math.hypot(a.x - b.x, a.y - b.y);
      if (pinchDistance.current && distance > 0) {
        const factor = pinchDistance.current / distance;
        setViewport(zoomViewport(current, pointCount, Math.round((current.start + current.end) / 2), factor));
      }
      pinchDistance.current = distance;
      return;
    }
    if (dragStart.current) {
      const pointsPerPixel = (current.end - current.start + 1) / (rect.width || 1);
      const delta = Math.round((dragStart.current.x - event.clientX) * pointsPerPixel);
      setViewport(panViewport({ start: dragStart.current.start, end: dragStart.current.end }, pointCount, delta));
    }
  };

  const onPointerUp = (event: PointerEvent<SVGSVGElement>) => {
    pointers.current.delete(event.pointerId);
    pinchDistance.current = null;
    dragStart.current = pointers.current.size === 1 ? { x: [...pointers.current.values()][0].x, start: current.start, end: current.end } : null;
  };

  const onChartKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const span = current.end - current.start;
    if (event.key === "ArrowLeft") setViewport(panViewport(current, pointCount, -Math.max(1, Math.round(span / 10))));
    else if (event.key === "ArrowRight") setViewport(panViewport(current, pointCount, Math.max(1, Math.round(span / 10))));
    else if (event.key === "+" || event.key === "=") setViewport(zoomViewport(current, pointCount, Math.round((current.start + current.end) / 2), 0.7));
    else if (event.key === "-") setViewport(zoomViewport(current, pointCount, Math.round((current.start + current.end) / 2), 1.4));
    else if (event.key === "Home") setViewport(fullViewport(pointCount));
    else if (event.key === "Escape") setSelectedId(null);
    else return;
    event.preventDefault();
  };

  const toggleLayer = (layer: Layer) => setLayers((previous) => ({ ...previous, [layer]: !previous[layer] }));
  const unavailable = (["fills", "orders", "cycles", "terminal_disposal", "inventory_checkpoints", "accounting_checkpoints", "adaptation_states", "adaptation_transitions", "safety_events", "epochs", "rungs", "obligations"] as const).flatMap((key) => {
    const dimension = section[key];
    return dimension.status === "unavailable" ? [{ key, reason: dimension.reason_code, detail: dimension.detail }] : [];
  });
  const hoveredPoint = hovered != null ? points[hovered] : undefined;

  if (pointCount === 0) {
    return <p role="status">The canonical run recorded no candles for this result.</p>;
  }

  return (
    <div className="grid-trade-explorer" ref={explorer}>
      <section className="grid-activity" aria-label="Strategy activity">
        <strong>Strategy activity</strong>
        <span>{section.sampling.source_bar_count.toLocaleString("en-US")} bars</span>
        <span>Orders placed · {section.orders.status === "computed" ? itemsOf(section.orders).length : "Unavailable"}</span>
        <span>{section.fills.status === "computed" ? `Buy fills · ${fills.filter(fill => fill.side === "BUY").length}   Sell fills · ${fills.filter(fill => fill.side === "SELL").length}` : section.fills.detail}</span>
        <span>{section.cycles.status === "computed" ? `${itemsOf(section.cycles).length} completed cycles` : "Cycles unavailable"}</span>
        {itemsOf(section.adaptation_transitions).filter(item => item.status === "failed").slice(-1).map(item =>
          <button type="button" className="button button--ghost" key={item.transition_id} onClick={() => inspect(item.transition_id)}>
            Failed transition at bar {item.bar_index} · {item.reason?.replaceAll("_", " ")}
          </button>)}
      </section>
      <p className="grid-trade-explorer__sampling" role="status">{samplingDisclosure(section)}</p>
      {expansion.status !== "idle" && (
        <div className="grid-trade-explorer__expansion" role={expansion.status === "error" ? "alert" : "status"}>
          {expansion.status === "loading" && <span>Loading exact source bars {expansion.start} to {expansion.end} from the immutable artifact…</span>}
          {expansion.status === "ready" && (
            <>
              <span>Exact source bars {expansion.start} to {expansion.end} are shown. Event markers in this range are unchanged.</span>{" "}
              <button type="button" className="button button--ghost" onClick={onCollapse}>Collapse to aggregate</button>
            </>
          )}
          {(expansion.status === "error" || expansion.status === "unavailable") && <span>{expansion.message}</span>}
        </div>
      )}
      <div className="grid-trade-explorer__toolbar" role="toolbar" aria-label="Chart range and layers">
        <div className="grid-trade-explorer__presets" role="group" aria-label="Range presets">
          {(Object.keys(RANGE_PRESET_LABELS) as RangePreset[]).map((preset) => (
            <button key={preset} type="button" className="button button--ghost" onClick={() => applyPreset(preset)}>
              {RANGE_PRESET_LABELS[preset]}
            </button>
          ))}
          <button type="button" className="button button--ghost" onClick={() => applyPreset("all")}>Reset view</button>
          <button type="button" className="button button--ghost" aria-pressed={lineView} onClick={() => setLineView(!lineView)}>Close line</button>
          {document.fullscreenEnabled && <button type="button" className="button button--ghost" onClick={() => {
            if (document.fullscreenElement) void document.exitFullscreen();
            else void explorer.current?.requestFullscreen();
          }}>Fullscreen</button>}
        </div>
        <div className="grid-trade-explorer__navigation" role="group" aria-label="Grid and trade navigation">
          <button type="button" className="button button--ghost" onClick={zoomToGrid} disabled={visibleEpochs.length === 0} title={visibleEpochs.length === 0 ? "Grid epoch time ranges are unavailable" : "Zoom to the selected grid epoch range"}>Zoom to grid</button>
          <button type="button" className="button button--ghost" onClick={() => navigateTrade(-fills.length)} disabled={fills.length === 0} aria-label="First trade">First trade</button>
          <button type="button" className="button button--ghost" onClick={() => navigateTrade(-1)} disabled={fills.length === 0} aria-label="Previous trade">Previous</button>
          <span className="grid-trade-explorer__count">{section.fills.status === "computed" ? `${fills.length} fills` : "Fills unavailable"}</span>
          <button type="button" className="button button--ghost" onClick={() => navigateTrade(1)} disabled={fills.length === 0} aria-label="Next trade">Next</button>
          <button type="button" className="button button--ghost" onClick={() => navigateTrade(fills.length)} disabled={fills.length === 0} aria-label="Last trade">Last trade</button>
        </div>
        <fieldset className="grid-trade-explorer__layers">
          <legend>Layers</legend>
          {(Object.keys(LAYER_LABELS) as Layer[]).map((layer) => (
            <label key={layer}>
              <input
                type="checkbox"
                aria-label={LAYER_LABELS[layer]}
                checked={layers[layer]}
                onChange={() => toggleLayer(layer)}
                disabled={(layer === "rungs" && !itemsOf(section.rungs).length && !plannedLevelCount)
                  || (layer === "orders" && !itemsOf(section.orders).length)
                  || (layer === "fills" && !fills.length)
                  || (layer === "connectors" && !connectors.length)
                  || (layer === "epochs" && !epochRanges.length)
                  || (layer === "bands" && !bands.length)
                  || (layer === "safety" && !safetyItems.length)}
              /> {LAYER_LABELS[layer]} <span className="grid-trade-explorer__count">{layer === "rungs" ? `${section.rungs.status === "computed" ? itemsOf(section.rungs).length + " managed" : "Managed unavailable"} · ${plannedLevelCount} planned` : layer === "fills" ? (section.fills.status === "computed" ? `${fills.length} recorded` : "unavailable") : layer === "connectors" ? (section.cycles.status === "computed" ? `${itemsOf(section.cycles).length} cycles` : "unavailable") : layer === "epochs" ? (section.epochs.status === "computed" ? `${epochRanges.length} recorded` : "unavailable") : ""}</span>
            </label>
          ))}
        </fieldset>
        {epochRanges.length > 1 && (
          <div className="field">
            <label htmlFor="grid-trade-epoch">Grid plan epoch</label>
            <select id="grid-trade-epoch" value={selectedEpoch} onChange={(event) => setSelectedEpoch(event.target.value)}>
              <option value="all">All epochs</option>
              {epochRanges.map((epoch) => (
                <option key={epoch.id} value={epoch.id}>Epoch {epoch.index}</option>
              ))}
            </select>
          </div>
        )}
      </div>
      {(section.orders.status === "unavailable" || section.rungs.status === "unavailable" || (section.rungs.status === "computed" && itemsOf(section.rungs).length === 0)) && (
        <p className="grid-trade-explorer__evidence-note" role="status">
          {section.orders.status === "unavailable" && <>Order layer unavailable: {explainReason(section.orders.reason_code, section.orders.detail)} </>}
          {section.rungs.status === "unavailable" && <>Managed rung evidence unavailable: {explainReason(section.rungs.reason_code, section.rungs.detail)} {plannedLevelCount > 0 && "Backend supplied planned levels remain visible with dashed lines."}</>}
          {section.rungs.status === "computed" && itemsOf(section.rungs).length === 0 && (plannedLevelCount > 0 ? "No managed rung records were returned. Backend supplied planned levels remain visible with dashed lines." : "No grid rung records were returned by the backend. The chart does not infer levels from the epoch configuration.")}
        </p>
      )}

      <div
        className="grid-trade-explorer__chart"
        role="group"
        tabIndex={0}
        aria-label="Price, volume, and grid evidence chart. Arrow keys pan, plus and minus zoom, Home resets, Escape clears the selection."
        aria-describedby="grid-trade-chart-help"
        onKeyDown={onChartKey}
      >
        <p id="grid-trade-chart-help" className="muted">
          Showing source bars {visibleBarStart} to {visibleBarEnd}. Wheel or pinch to zoom, drag to pan. Markers are also listed in the event table.
        </p>
        <svg
          ref={chartRef}
          viewBox={`0 0 ${WIDTH} 410`}
          focusable="false"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={onPointerUp}
          onPointerLeave={() => setHovered(null)}
          className="grid-trade-explorer__svg"
        >
          {layers.bands && bands.map((band, position) => {
            const startPoint = pointIndexForBar(points, band.startBar);
            const endPoint = pointIndexForBar(points, Math.max(band.startBar, band.endBar));
            if (startPoint < 0 || endPoint < 0 || endPoint < current.start || startPoint > current.end) return null;
            const x1 = LEFT + (Math.max(startPoint, current.start) - current.start) * slot;
            const x2 = LEFT + (Math.min(endPoint, current.end) - current.start + 1) * slot;
            return (
              <g key={`band-${position}`} aria-hidden="true">
                <rect x={x1} y={PRICE_TOP} width={Math.max(0, x2 - x1)} height={PRICE_HEIGHT} className={`grid-trade-band grid-trade-band--${position % 2 ? "b" : "a"}`} />
                {x2 - x1 > 90 && <text x={x1 + 4} y={PRICE_TOP + 14} className="grid-trade-label">{band.state.replaceAll("_", " ")}</text>}
              </g>
            );
          })}
          {layers.safety && safetyItems.filter((item) => item.kind === "blocked_exposure_interval" && item.bar_index != null && item.last_bar_index != null).map((item) => {
            const startPoint = pointIndexForBar(points, item.bar_index as number);
            const endPoint = pointIndexForBar(points, item.last_bar_index as number);
            if (startPoint < 0 || endPoint < 0 || endPoint < current.start || startPoint > current.end) return null;
            const x1 = LEFT + (Math.max(startPoint, current.start) - current.start) * slot;
            const x2 = LEFT + (Math.min(endPoint, current.end) - current.start + 1) * slot;
            return <rect key={item.event_id} x={x1} y={PRICE_TOP} width={Math.max(0, x2 - x1)} height={PRICE_HEIGHT} className="grid-trade-blocked" aria-hidden="true" />;
          })}
          {layers.epochs && epochRanges.map((epoch) => {
            const pointIndex = pointIndexForBar(points, epoch.startBar);
            if (pointIndex < current.start || pointIndex > current.end) return null;
            const x = xForPoint(pointIndex) - slot / 2;
            return (
              <g key={`epoch-${epoch.id}`}>
                <line x1={x} x2={x} y1={PRICE_TOP} y2={VOLUME_TOP + VOLUME_HEIGHT} className="grid-trade-epoch-line" />
                <text x={x + 4} y={PRICE_TOP + PRICE_HEIGHT - 4} className="grid-trade-label">E{epoch.index}</text>
              </g>
            );
          })}
          {layers.epochs && visibleEpochs.map((epoch) => {
            const record = itemsOf(section.epochs).find((item) => item.grid_plan_epoch_id === epoch.id && item.lower != null && item.upper != null);
            if (record?.lower == null || record.upper == null) return null;
            const startPoint = pointIndexForBar(points, epoch.startBar);
            const endPoint = pointIndexForBar(points, epoch.endBar);
            if (startPoint < 0 || endPoint < 0 || endPoint < current.start || startPoint > current.end) return null;
            const x1 = LEFT + (Math.max(startPoint, current.start) - current.start) * slot;
            const x2 = LEFT + (Math.min(endPoint, current.end) - current.start + 1) * slot;
            const upper = yForPrice(record.upper);
            const lower = yForPrice(record.lower);
            return <g key={`bounds-${epoch.id}`} className="grid-trade-boundaries">
              <rect x={x1} y={upper} width={Math.max(0, x2 - x1)} height={lower - upper} />
              <line x1={x1} x2={x2} y1={upper} y2={upper} />
              <line x1={x1} x2={x2} y1={lower} y2={lower} />
              {lower - upper > 24 && <>
                <text x={x1 + 20} y={upper - 4}>E{epoch.index} upper {record.upper}</text>
                <text x={x1 + 20} y={lower + 11}>E{epoch.index} lower {record.lower}</text>
              </>}
            </g>;
          })}
          {layers.rungs && visibleEpochs.flatMap((epoch) => {
            const record = itemsOf(section.epochs).find((item) => item.grid_plan_epoch_id === epoch.id && item.planned_prices?.length);
            if (!record?.planned_prices?.length) return [];
            const startPoint = pointIndexForBar(points, epoch.startBar);
            const endPoint = pointIndexForBar(points, epoch.endBar);
            if (startPoint < 0 || endPoint < 0 || endPoint < current.start || startPoint > current.end) return [];
            const x1 = LEFT + (Math.max(startPoint, current.start) - current.start) * slot;
            const x2 = LEFT + (Math.min(endPoint, current.end) - current.start + 1) * slot;
            return record.planned_prices.map((price, position) => {
              const value = num(price);
              if (!Number.isFinite(value) || value < yMin || value > yMax) return null;
              const y = yForPrice(value);
              const adjacent = record.planned_prices?.[position + 1] ?? record.planned_prices?.[position - 1];
              const showLabel = (!adjacent || Math.abs(yForPrice(num(adjacent)) - y) >= 12)
                && value !== record.lower && value !== record.upper;
              return <g key={`planned-${epoch.id}-${position}`} className="grid-trade-planned-level">
                <line x1={x1} x2={x2} y1={y} y2={y} />
                {showLabel && <text x={x1 + 4} y={y - 3}>E{epoch.index} planned {price}</text>}
                <title>{`Epoch ${epoch.index} planned grid level at ${price}`}</title>
              </g>;
            });
          })}
          {layers.rungs && rungLines.filter((line) => selectedEpoch === "all" || line.epochId === selectedEpoch).map((line) => {
            const startPoint = pointIndexForBar(points, line.startBar);
            const endPoint = pointIndexForBar(points, line.endBar);
            if (startPoint < 0 || endPoint < 0 || endPoint < current.start || startPoint > current.end || Number.isNaN(line.price)) return null;
            if (line.price < yMin || line.price > yMax) return null;
            const x1 = LEFT + (Math.max(startPoint, current.start) - current.start) * slot;
            const x2 = LEFT + (Math.min(endPoint, current.end) - current.start + 1) * slot;
            return (
              <line
                key={line.key}
                x1={x1}
                x2={x2}
                y1={yForPrice(line.price)}
                y2={yForPrice(line.price)}
                className={`grid-trade-rung grid-trade-rung--${line.side.toLowerCase()}`}
              >
                <title>{`Epoch ${line.epochIndex} rung ${line.rung} at ${line.price}`}</title>
              </line>
            );
          })}
          {layers.candles && lineView && <polyline fill="none" stroke="#155c8b" strokeWidth="1.5"
            points={visiblePoints.map((point, offset) => `${xForPoint(current.start + offset)},${yForPrice(point.close)}`).join(" ")} />}
          {layers.candles && !lineView && visiblePoints.map((point, offset) => {
            const x = LEFT + (offset + 0.5) * slot;
            const top = yForPrice(Math.max(point.open, point.close));
            const bottom = yForPrice(Math.min(point.open, point.close));
            const up = point.close >= point.open;
            return (
              <g
                key={point.point_id}
                className={point.kind === "aggregate" ? "grid-trade-candle grid-trade-candle--aggregate" : "grid-trade-candle"}
                role={expandableRange(point) && onExpand ? "button" : undefined}
                tabIndex={expandableRange(point) && onExpand ? 0 : undefined}
                aria-label={
                  point.kind === "aggregate"
                    ? `Aggregate of ${point.bar_count} source bars, bars ${point.start_bar_index} to ${point.end_bar_index}${expandableRange(point) && onExpand ? ". Press to expand to exact source bars" : ". Exact expansion is unavailable for this range"}`
                    : undefined
                }
                onClick={() => {
                  const range = expandableRange(point);
                  if (range && onExpand) onExpand(range);
                }}
                onKeyDown={(event) => {
                  const range = expandableRange(point);
                  if (range && onExpand && (event.key === "Enter" || event.key === " ")) {
                    event.preventDefault();
                    onExpand(range);
                  }
                }}
              >

                <line x1={x} x2={x} y1={yForPrice(point.high)} y2={yForPrice(point.low)} className="grid-trade-wick" />
                <rect
                  x={x - candleWidth / 2}
                  y={top}
                  width={candleWidth}
                  height={Math.max(1, bottom - top)}
                  className={up ? "grid-trade-body grid-trade-body--up" : "grid-trade-body grid-trade-body--down"}
                />
              </g>
            );
          })}
          {layers.volume && visiblePoints.map((point, offset) => {
            const x = LEFT + (offset + 0.5) * slot;
            const height = (point.volume / maxVolume) * VOLUME_HEIGHT;
            return <rect key={`v-${point.point_id}`} x={x - candleWidth / 2} y={VOLUME_TOP + VOLUME_HEIGHT - height} width={candleWidth} height={height} className={point.kind === "aggregate" ? "grid-trade-volume grid-trade-volume--aggregate" : "grid-trade-volume"} />;
          })}
          {layers.equity && visiblePoints.length > 1 && (
            <polyline
              className="grid-trade-equity"
              points={visiblePoints.map((point, offset) => `${LEFT + (offset + 0.5) * slot},${yForEquity(point.equity_at_end)}`).join(" ")}
            />
          )}
          {layers.connectors && connectors.filter((item) => item.origin.bar_index <= visibleBarEnd && item.closing.bar_index >= visibleBarStart).map((item) => (
            <line
              key={item.cycle.cycle_id}
              x1={markerPosition(item.origin, markers.find((marker) => marker.fill.fill_event_id === item.origin.fill_event_id)?.order ?? 0)}
              y1={yForPrice(num(item.origin.price))}
              x2={markerPosition(item.closing, markers.find((marker) => marker.fill.fill_event_id === item.closing.fill_event_id)?.order ?? 0)}
              y2={yForPrice(num(item.closing.price))}
              className="grid-trade-connector"
            >
              <title>{`Paired cycle ${item.cycle.cycle_id}`}</title>
            </line>
          ))}
          {layers.fills && markers.map(({ fill, order }) => {
            const x = markerPosition(fill, order);
            const y = yForPrice(num(fill.price));
            const isBuy = fill.side === "BUY";
            const isSelected = selectedId === fill.fill_event_id;
            const size = 7;
            const path = isBuy
              ? `M ${x} ${y - size} L ${x + size} ${y + size} L ${x - size} ${y + size} Z`
              : `M ${x} ${y + size} L ${x + size} ${y - size} L ${x - size} ${y - size} Z`;
            return (
              <g
                key={fill.fill_event_id}
                role="button"
                tabIndex={0}
                aria-label={`${isBuy ? "Buy" : "Sell"} fill ${fill.sequence_in_order} of order ${fill.order_id} at ${fill.price}, source bar ${fill.bar_index}`}
                aria-pressed={isSelected}
                className={`grid-trade-marker grid-trade-marker--${isBuy ? "buy" : "sell"}${isSelected ? " grid-trade-marker--selected" : ""}`}
                onClick={(event) => { event.stopPropagation(); inspect(fill.fill_event_id); }}
                onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); inspect(fill.fill_event_id); } }}
              >
                <path d={path} />
                <text x={x} y={isBuy ? y + 20 : y - 12} className="grid-trade-marker-label">{fill.reason === "bootstrap" ? "B₀" : isBuy ? "B" : "S"}{fill.fill_kind === "partial" ? "·p" : ""}</text>
                <title>{`${isBuy ? "Buy" : "Sell"} ${fill.base_quantity} at ${fill.price}`}</title>
              </g>
            );
          })}
          {layers.orders && section.orders.status === "computed" && itemsOf(section.orders).map((order) => {
            const pointIndex = pointIndexForBar(points, order.placed_bar_index);
            if (pointIndex < current.start || pointIndex > current.end || order.price == null) return null;
            const x = xForPoint(pointIndex);
            const y = yForPrice(num(order.price));
            return <g key={`order-${order.placed_event_id}`} role="button" tabIndex={0}
              aria-pressed={selectedId === order.placed_event_id}
              aria-label={`${order.side === "BUY" ? "Buy" : "Sell"} order ${order.order_id} at ${order.price}, ${order.final_state ?? "state not recorded"}, source bar ${order.placed_bar_index}`}
              className={`grid-trade-order-marker grid-trade-order-marker--${order.side.toLowerCase()}`}
              onClick={() => inspect(order.placed_event_id)}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  inspect(order.placed_event_id);
                }
              }}>
              <rect x={x - 5} y={y - 5} width="10" height="10" />
              <title>{`${order.side} order ${order.order_id} · ${order.final_state ?? "state not recorded"}`}</title>
            </g>;
          })}
          {layers.safety && safetyItems.filter((item) => item.kind !== "blocked_exposure_interval" && item.bar_index != null).map((item) => {
            const pointIndex = pointIndexForBar(points, item.bar_index as number);
            if (pointIndex < current.start || pointIndex > current.end) return null;
            const x = xForPoint(pointIndex);
            const y = PRICE_TOP + 10;
            return (
              <g
                key={item.event_id}
                role="button"
                tabIndex={0}
                aria-label={`Safety event ${item.kind.replaceAll("_", " ")} at source bar ${item.bar_index}`}
                aria-pressed={selectedId === item.event_id}
                className="grid-trade-marker grid-trade-marker--safety"
                onClick={() => inspect(item.event_id)}
                onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); inspect(item.event_id); } }}
              >
                <path d={`M ${x - 6} ${y - 6} L ${x + 6} ${y + 6} M ${x + 6} ${y - 6} L ${x - 6} ${y + 6}`} />
                <text x={x + 8} y={y + 4} className="grid-trade-marker-label">!</text>
              </g>
            );
          })}
          {hoveredPoint && (
            <line x1={xForPoint(hovered as number)} x2={xForPoint(hovered as number)} y1={PRICE_TOP} y2={EQUITY_TOP + EQUITY_HEIGHT} className="grid-trade-crosshair" aria-hidden="true" />
          )}
          <text x={4} y={PRICE_TOP + 10} className="grid-trade-label">{yMax.toFixed(2)}</text>
          {[0, 0.25, 0.5, 0.75, 1].map((fraction) => {
            const point = visiblePoints[Math.round(fraction * (visiblePoints.length - 1))];
            const time = fraction === 1 ? point?.end_timestamp : point?.start_timestamp;
            return time && <text key={fraction} x={LEFT + PLOT_WIDTH * fraction} y={VOLUME_TOP + VOLUME_HEIGHT + 12}
              textAnchor={fraction === 0 ? "start" : fraction === 1 ? "end" : "middle"}
              className="grid-trade-label">{new Date(time).toISOString().slice(0, 16).replace("T", " ")} UTC</text>;
          })}
          <text x={4} y={PRICE_TOP + PRICE_HEIGHT} className="grid-trade-label">{yMin.toFixed(2)}</text>
          {layers.equity && <text x={4} y={EQUITY_TOP + 10} className="grid-trade-label">equity</text>}
        </svg>
        {hoveredPoint && (
          <div className="grid-trade-tooltip" aria-hidden="true">
            <strong>{hoveredPoint.kind === "exact" ? "Exact candle" : `Aggregate of ${hoveredPoint.bar_count} bars`}</strong>
            <span>Bars {hoveredPoint.start_bar_index}–{hoveredPoint.end_bar_index}</span>
            <span>O {hoveredPoint.open} H {hoveredPoint.high} L {hoveredPoint.low} C {hoveredPoint.close}</span>
            <span>Volume {hoveredPoint.volume}</span>
          </div>
        )}
      </div>
      <p className="visually-hidden" aria-live="polite">{announcement}</p>
      {visibleEpochs.map(epoch => {
        const record = itemsOf(section.epochs).find(item => item.grid_plan_epoch_id === epoch.id);
        if (!record?.planned_prices?.length) return null;
        return <details key={epoch.id} className="grid-price-list">
          <summary>Epoch {epoch.index} · {record.planned_prices.length} planned levels · bars {epoch.startBar}–{epoch.endBar}</summary>
          <p>These are plan prices in {section.identity.quote_asset}. An order requires separate execution evidence.</p>
          <ol start={0}>{record.planned_prices.map((price, i) => <li key={i}>{price}</li>)}</ol>
        </details>;
      })}
      <p className="muted">{cycleEvidenceLabel(section)}</p>
      {unavailable.length > 0 && (
        <aside className="grid-trade-explorer__unavailable card" aria-labelledby="grid-trade-unavailable-heading">
          <h4 id="grid-trade-unavailable-heading">Unavailable evidence</h4>
          <ul>
            {unavailable.map((item) => (
              <li key={item.key}>
                <strong>{item.key.replaceAll("_", " ")}</strong>: {explainReason(item.reason, item.detail)}
              </li>
            ))}
          </ul>
        </aside>
      )}

      <div className="grid-trade-explorer__evidence">
        <section className="grid-trade-explorer__table-wrap" aria-labelledby="grid-trade-events-heading">
          <div className="grid-trade-explorer__table-head">
            <h4 id="grid-trade-events-heading">Evidence events</h4>
            <input type="search" aria-label="Search evidence" placeholder="Find event, time or price" value={query} onChange={event => setQuery(event.target.value)} />
            <button type="button" className="button button--ghost" onClick={() => setNewest(!newest)}>{newest ? "Newest first" : "Oldest first"}</button>
            <div className="field">
              <label htmlFor="grid-trade-filter">Show</label>
              <select id="grid-trade-filter" value={filter} onChange={(event) => setFilter(event.target.value as EventFilter)}>
                {(Object.keys(EVENT_FILTER_LABELS) as EventFilter[]).map((value) => (
                  <option key={value} value={value}>{EVENT_FILTER_LABELS[value]}</option>
                ))}
              </select>
            </div>
            <label className="grid-trade-explorer__checkbox">
              <input type="checkbox" checked={inViewOnly} onChange={() => setInViewOnly((value) => !value)} /> Only the visible range
            </label>
          </div>
          <p className="muted">{tableEntries.length} matching events.</p>
          {pages > 1 && <div>
            <button type="button" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>Previous page</button>
            <span> {currentPage + 1} of {pages} </span>
            <button type="button" disabled={currentPage === pages - 1} onClick={() => setPage(currentPage + 1)}>Next page</button>
          </div>}
          <div className="grid-trade-explorer__scroll">
            <table className="grid-trade-explorer__table">
              <caption className="visually-hidden">Backend evidence events with exact identities</caption>
              <thead>
                <tr>{["Inspect", "Bar", "Event", "Side", "Price", "Time (UTC)", "Quantity", "Value", "Fee", "Rung"].map(label => <th key={label} scope="col">{label}</th>)}</tr>
              </thead>
              <tbody>
                {renderedEntries.map((entry) => {
                  const price = entry.fill?.price ?? entry.order?.price ?? null;
                  return (
                    <tr key={entry.id} aria-selected={selectedId === entry.id} className={selectedId === entry.id ? "is-selected" : undefined}>
                      <td>
                        <button type="button" className="button button--ghost" aria-pressed={selectedId === entry.id} aria-label={`Inspect ${entry.title}`} onClick={() => inspect(entry.id)}>
                          {selectedId === entry.id ? "Inspecting" : "Inspect"}
                        </button>
                      </td>
                      <td className="tnum">{entry.barIndex ?? "—"}</td>
                      <td>{entry.title}</td>
                      <td>{entry.side ? (entry.side === "BUY" ? "Buy" : "Sell") : "—"}</td>
                      <td className="tnum">{price ?? "—"}</td>
                      <td>{entry.timestamp ? new Date(entry.timestamp).toISOString().slice(0, 19).replace("T", " ") : "—"}</td>
                      <td>{entry.fill?.base_quantity ?? entry.order?.quantity ?? "—"}</td>
                      <td>{entry.fill?.quote_quantity ?? "—"}</td>
                      <td>{entry.fill ? entry.fill.fee.status === "computed" ? `${entry.fill.fee.amount} ${entry.fill.fee.asset}` : "Unavailable" : "—"}</td>
                      <td>{entry.fill?.rung_id ?? entry.order?.rung_id ?? "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>

        <aside className="grid-trade-explorer__inspector card" aria-labelledby="grid-trade-inspector-heading" aria-live="polite">
          <h4 id="grid-trade-inspector-heading">Evidence inspector</h4>
          {!selected && <p>Select a chart marker or an event row to inspect its exact backend references.</p>}
          {selected && <Inspector section={section} entry={selected} order={selectedFillOrder} />}
        </aside>
      </div>
    </div>
  );
}

function Inspector({ section, entry, order }: { section: GridTradeSection; entry: EvidenceEntry; order: number }) {
  const candlePoints = itemsOf(section.candles);
  const point = entry.barIndex != null && candlePoints.length ? candlePoints[pointIndexForBar(candlePoints, entry.barIndex)] : undefined;
  const adaptation = nearestAdaptationState(section, entry.barIndex);
  const rows: Array<[string, string | null | undefined]> = [];
  rows.push(["Event identity", entry.id]);
  rows.push(["Source bar", entry.barIndex == null ? "Not bound to a bar" : String(entry.barIndex)]);
  rows.push(["Time", entry.timestamp ?? "Not recorded"]);
  if (point) rows.push(["Source candle", `${point.point_id} (${point.kind === "exact" ? "exact" : `aggregate of ${point.bar_count} bars`}): O ${point.open} H ${point.high} L ${point.low} C ${point.close}`]);
  rows.push(["Adaptation state", adaptation ? `${adaptation.regime_state ?? "not recorded"} (record ${adaptation.epoch_record_id})` : "Not recorded for this bar"]);

  if (entry.fill) {
    const fill = entry.fill;
    rows.push(["Event type", "Engine fill"]);
    rows.push(["Side", fill.side === "BUY" ? "Buy" : "Sell"]);
    rows.push(["Price", fill.price]);
    rows.push(["Base quantity", fill.base_quantity]);
    rows.push(["Quote amount", fill.quote_quantity]);
    rows.push(["Order", `${fill.order_id} (fill ${fill.sequence_in_order}, marker ${order + 1} on this bar)`]);
    rows.push(["Ledger entry", fill.ledger_entry_id ?? "Not bound to an allocation ledger entry"]);
    rows.push(["Grid plan epoch", fill.grid_plan_epoch_id ?? "Not bound to a managed grid order"]);
    rows.push(["Rung", fill.rung_id ?? "Not bound to a managed grid order"]);
    rows.push(["Lot", fill.lot_id ?? "Not recorded"]);
    rows.push(["Fill kind", fillKindLabel(fill.fill_kind)]);
    rows.push(["Engine reason", fillReasonLabel(fill.reason)]);
    rows.push([
      "Fee asset",
      fill.fee.status === "computed"
        ? `${fill.fee.asset} (simulated fee denomination)`
        : `Unavailable: ${explainReason(fill.fee.reason_code, fill.fee.detail)}`,
    ]);
    rows.push(["Fee amount", fill.fee.status === "computed" ? fill.fee.amount : "Withheld without a proven fee asset"]);
    if (fill.fee.status === "unavailable") rows.push(["Fee reason", explainReason(fill.fee.reason_code, fill.fee.detail)]);
    const obligation = fill.paired_obligation_id ? itemsOf(section.obligations).find((item) => item.obligation_id === fill.paired_obligation_id) : undefined;
    const cycle = obligation ? itemsOf(section.cycles).find((item) => item.pair_obligation_id === obligation.obligation_id) : undefined;
    rows.push(["Paired obligation", obligation ? `${obligation.obligation_id}; residual ${obligation.residual_base_quantity}` : fill.paired_obligation_id ?? "None recorded"]);
    rows.push(["Paired result", cycle
      ? `${cycle.cycle_id}: realized ${cycle.realized_quote_result} quote`
      : section.cycles.status === "unavailable"
        ? cycleEvidenceLabel(section)
        : "No completed cycle recorded for this fill"]);
  } else if (entry.order) {
    const order = entry.order;
    rows.push(["Event type", entry.kind === "order_cancelled" ? "Managed order cancelled" : "Managed order placed"]);
    rows.push(["Order", order.order_id]);
    rows.push(["Side", order.side === "BUY" ? "Buy" : "Sell"]);
    rows.push(["Price", order.price]);
    rows.push(["Quantity", order.quantity]);
    rows.push(["Grid plan epoch", order.grid_plan_epoch_id ?? "Not managed"]);
    rows.push(["Rung", order.rung_id ?? "Not managed"]);
    rows.push(["Lifecycle state", order.final_state ?? "Not recorded"]);
    rows.push(["Cancellation", order.cancelled_event_id ? `${order.cancel_reason ?? "reason not recorded"} at bar ${order.cancelled_bar_index}` : "Not cancelled"]);
    rows.push(["Fill events", (order.fill_event_ids ?? []).length ? (order.fill_event_ids ?? []).join(", ") : "No fills"]);
  } else if (entry.safety) {
    rows.push(["Event type", entry.safety.kind.replaceAll("_", " ")]);
    rows.push(["Last bar", entry.safety.last_bar_index == null ? "Not applicable" : String(entry.safety.last_bar_index)]);
    rows.push(["Reason", entry.safety.reason ?? "Not recorded"]);
    rows.push(["Source reference", entry.safety.source_reference]);
  } else if (entry.transition) {
    rows.push(["Event type", "Adaptation transition"]);
    rows.push(["From epoch", String(entry.transition.from_epoch_index ?? "Not recorded")]);
    rows.push(["To epoch", String(entry.transition.to_epoch_index ?? "Not recorded")]);
    rows.push(["Decision", entry.transition.decision_outcome ?? "Not recorded"]);
    rows.push(["Reason", entry.transition.reason ?? "Not recorded"]);
  } else if (entry.disposalStatus) {
    rows.push(["Event type", "Terminal disposal"]);
    rows.push(["Status", entry.disposalStatus.replaceAll("_", " ")]);
    rows.push(["Triggering events", entry.disposalEventIds?.length ? entry.disposalEventIds.join(", ") : "None recorded"]);
    const disposal = itemsOf(section.terminal_disposal)[0];
    rows.push(["Final base holdings", disposal ? `${disposal.final_base_holdings} (${disposal.final_base_holdings_status.replaceAll("_", " ")})` : "Unavailable"]);
    rows.push(["Residuals", disposal?.residual_classifications == null ? "Unavailable" : disposal.residual_classifications.join(", ") || "None"]);
  }

  const explanation = entry.fill
    ? `${fillReasonLabel(entry.fill.reason)} ${fillKindLabel(entry.fill.fill_kind)}`
    : entry.order
      ? "The order was placed by the canonical grid strategy and tracked by the allocation projection."
      : entry.safety
        ? `Safety evidence: ${entry.safety.kind.replaceAll("_", " ")} recorded by the canonical run.`
        : entry.transition
          ? "An adaptation transition recorded by the canonical regime policy."
          : "Terminal disposal is reported only from recorded engine fills and liquidation records, never from final holdings.";

  return (
    <>
      <h5 className="grid-trade-explorer__inspector-title">{entry.title}</h5>
      <dl className="grid-trade-explorer__facts">
        {rows.map(([label, value]) => (
          <div key={label}><dt>{label}</dt><dd className="tnum">{value ?? "Not recorded"}</dd></div>
        ))}
      </dl>
      <p className="muted">{explanation}</p>
    </>
  );
}
