import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { GridTradeEvidence } from "./GridTradeExplorer";
import {
  exactBarsMatchRange,
  expandableRange,
  itemsOf,
  mergeExactBars,
} from "../research/gridTradeModel";
import { evidenceFixture, exactBarsFor, withAggregatePoint } from "../test/gridTradeFixture";

function chart() {
  return within(screen.getByRole("group", { name: /Price, volume, and grid evidence chart/ }));
}

describe("GridTradeEvidence explorer", () => {
  it("discloses exact candles and draws one marker per backend fill, including same-candle fills", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    expect(screen.getByText(/All 6 source bars are returned as exact candles/)).toBeTruthy();

    const markers = chart().getAllByRole("button", { name: /fill .* of order/ });
    expect(markers.map((marker) => marker.getAttribute("aria-label"))).toEqual([
      "Buy fill 1 of order o1 at 96, source bar 2",
      "Buy fill 2 of order o1 at 95.5, source bar 2",
      "Sell fill 1 of order o2 at 104, source bar 4",
    ]);
  });

  it("keeps recorded grid boundaries visible and renders exact order evidence as selectable markers", () => {
    const section = evidenceFixture();
    if (section.epochs.status === "computed") section.epochs.items![0].planned_prices = ["92", "98", "102", "108"];
    const { container } = render(<GridTradeEvidence section={section} />);
    expect(chart().getByText("E0 upper 110")).toBeTruthy();
    expect(chart().getByText("E0 lower 90")).toBeTruthy();
    expect(container.querySelector(".grid-trade-rung--buy")).toBeTruthy();
    expect(chart().getByText("E0 planned 92")).toBeTruthy();
    const order = chart().getByRole("button", { name: /Buy order o1 at 96, CANCELLED/ });
    fireEvent.click(order);
    expect(screen.getByRole("heading", { name: /Buy order o1 placed/ })).toBeTruthy();
    expect(screen.getByText("CANCELLED", { selector: "dd" })).toBeTruthy();
  });

  it("offers grid and first/previous/next/last fill navigation with honest empty/unavailable states", () => {
    const { rerender } = render(<GridTradeEvidence section={evidenceFixture()} />);
    fireEvent.click(screen.getByRole("button", { name: "Zoom to grid" }));
    fireEvent.click(screen.getByRole("button", { name: "First trade" }));
    expect(screen.getByText("fill-event:1", { selector: "dd" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next trade" }));
    expect(screen.getByText("fill-event:2", { selector: "dd" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Last trade" }));
    expect(screen.getByText("fill-event:3", { selector: "dd" })).toBeTruthy();

    const section = evidenceFixture();
    section.orders = { status: "unavailable", reason_code: "source_identity_mismatch", detail: "Order identity does not match." };
    section.fills = { status: "unavailable", reason_code: "source_identity_mismatch", detail: "Fill identity does not match." };
    section.rungs = { status: "computed", coverage: "complete", source_identity: "empty", items: [] };
    rerender(<GridTradeEvidence section={section} />);
    expect(screen.getByText(/Order layer unavailable: The canonical source records disagree about identity/)).toBeTruthy();
    expect(screen.getByText(/No grid rung records were returned/)).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: /Grid rungs/ }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("checkbox", { name: /Fill markers/ }).hasAttribute("disabled")).toBe(true);
  });

  it("switches to the close line and searches events without removing chart markers", () => {
    const { container } = render(<GridTradeEvidence section={evidenceFixture()} />);
    fireEvent.click(screen.getByRole("button", { name: "Close line" }));
    expect(container.querySelector(".grid-trade-candle")).toBeNull();
    expect(container.querySelector("polyline")).toBeTruthy();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "fill-event:2" } });
    expect(screen.queryByRole("button", { name: "Inspect Buy fill 1 of order o1" })).toBeNull();
    expect(screen.getByRole("button", { name: "Inspect Buy fill 2 of order o1" })).toBeTruthy();
    expect(chart().getAllByRole("button", { name: /fill .* of order/ })).toHaveLength(3);
  });

  it("zooms to a useful source-bar window when a sparse fill is selected from a full-history view", () => {
    const section = evidenceFixture();
    const candles = Array.from({ length: 600 }, (_, bar) => ({
      point_id: `bar:${bar}`,
      kind: "exact" as const,
      start_bar_index: bar,
      end_bar_index: bar,
      bar_count: 1,
      start_timestamp: `2026-01-01T00:${String(bar % 60).padStart(2, "0")}:00Z`,
      end_timestamp: `2026-01-01T00:${String(bar % 60).padStart(2, "0")}:00Z`,
      open: 100,
      high: 101,
      low: 99,
      close: 100,
      volume: 1,
      equity_at_end: 1000,
      event_anchor_ids: bar === 300 ? ["fill-event:1"] : [],
    }));
    if (section.candles.status === "computed") section.candles.items = candles;
    section.sampling = { ...section.sampling, source_bar_count: 600, retained_point_count: 600, exact_point_count: 600, aggregate_point_count: 0 };
    if (section.fills.status === "computed") section.fills.items = [section.fills.items![0]];
    if (section.fills.status === "computed") section.fills.items![0].bar_index = 300;
    render(<GridTradeEvidence section={section} />);
    fireEvent.click(screen.getByRole("button", { name: "First trade" }));
    expect(screen.getByText(/Showing source bars 100 to 500\./)).toBeTruthy();
  });

  it("selects a table row, marks the chart marker, and states that the fee asset is unavailable rather than assumed", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    fireEvent.click(screen.getByRole("button", { name: "Inspect Buy fill 2 of order o1" }));

    expect(chart().getByRole("button", { name: /Buy fill 2 of order o1/ }).getAttribute("aria-pressed")).toBe("true");
    const inspector = screen.getByRole("complementary", { name: "Evidence inspector" });
    expect(within(inspector).getByText(/Unavailable: The canonical fill records a fee amount without an asset/, { selector: "dd" })).toBeTruthy();
    expect(within(inspector).getByText("Withheld without a proven fee asset", { selector: "dd" })).toBeTruthy();
    expect(within(inspector).getByText("fill-event:2", { selector: "dd" })).toBeTruthy();
  });

  it("keeps SVG event markers exposed as keyboard-operable controls outside the decorative drawing", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    const chartGroup = screen.getByRole("group", { name: /Price, volume, and grid evidence chart/ });
    expect(within(chartGroup).getByRole("button", { name: /Buy fill 1 of order o1/ })).toBeTruthy();
    expect(screen.getByRole("table")).toBeTruthy();
  });

  it("merges only bounded, contiguous, fully covered ranges into exact points", () => {
    const base = evidenceFixture();
    const points = itemsOf(withAggregatePoint(base).candles);
    expect(expandableRange(points[0])).toEqual({ start: 0, end: 1 });
    expect(expandableRange(points[2])).toBeNull();
    expect(expandableRange({ ...points[0], bar_count: 5000, kind: "aggregate" })).toBeNull();
    expect(exactBarsMatchRange(exactBarsFor(base, 0, 1), 0, 1)).toBe(true);
    expect(exactBarsMatchRange(exactBarsFor(base, 0, 1).slice(1), 0, 1)).toBe(false);
    const merged = mergeExactBars(points, { start: 0, end: 1, bars: exactBarsFor(base, 0, 1) });
    expect(merged.map((point) => point.point_id).slice(0, 2)).toEqual(["bar:0", "bar:1"]);
    expect(merged.length).toBe(points.length + 1);
  });

  it("expands one aggregate point by requesting exactly its source range", () => {
    const onExpand = vi.fn();
    render(<GridTradeEvidence section={withAggregatePoint(evidenceFixture())} onExpand={onExpand} />);
    fireEvent.click(chart().getByRole("button", { name: /Aggregate of 2 source bars, bars 0 to 1/ }));
    expect(onExpand).toHaveBeenCalledWith({ start: 0, end: 1 });
  });

  it("renders returned exact bars in place of the aggregate and keeps the range disclosed", () => {
    const base = evidenceFixture();
    const section = withAggregatePoint(base);
    render(
      <GridTradeEvidence
        section={section}
        expansion={{ status: "ready", start: 0, end: 1, bars: exactBarsFor(base, 0, 1) }}
        onExpand={() => undefined}
        onCollapse={() => undefined}
      />,
    );
    expect(chart().queryByRole("button", { name: /Aggregate of 2 source bars/ })).toBeNull();
    expect(screen.getByText(/Exact source bars 0 to 1 are shown/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Collapse to aggregate" })).toBeTruthy();
  });

  it("announces a failed or unavailable exact expansion instead of rendering fabricated candles", () => {
    const { rerender } = render(
      <GridTradeEvidence
        section={withAggregatePoint(evidenceFixture())}
        expansion={{ status: "error", start: 0, end: 1, message: "The backend could not return the bars." }}
      />,
    );
    expect(screen.getByRole("alert").textContent).toContain("The backend could not return the bars.");
    rerender(
      <GridTradeEvidence
        section={withAggregatePoint(evidenceFixture())}
        expansion={{ status: "unavailable", message: "The exact-source budget is exceeded." }}
      />,
    );
    expect(screen.getByText("The exact-source budget is exceeded.")).toBeTruthy();
    expect(chart().queryAllByRole("button", { name: /Aggregate of 2 source bars/ })).toHaveLength(0);
  });

  it("operates a chart marker from the keyboard and surfaces an unbound fee as withheld", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    const marker = chart().getByRole("button", { name: /Sell fill 1 of order o2/ });
    marker.focus();
    expect(document.activeElement).toBe(marker);
    fireEvent.keyDown(marker, { key: "Enter" });

    const inspector = screen.getByRole("complementary", { name: "Evidence inspector" });
    expect(within(inspector).getAllByText(/This engine fill could not be matched one-to-one/, { selector: "dd" })).toHaveLength(2);
    expect(within(inspector).getByText(/Fill kind unknown: no placement record binds the order quantity\./, { selector: "dd" })).toBeTruthy();
  });

  it("hides fill markers when the fill layer is off while the event table keeps every fill", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    fireEvent.click(screen.getByRole("checkbox", { name: "Fill markers" }));
    expect(chart().queryAllByRole("button", { name: /fill .* of order/ })).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Inspect Buy fill 1 of order o1" })).toBeTruthy();
  });

  it("lists unavailable dimensions with their backend reason instead of rendering empty evidence", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    const unavailable = screen.getByRole("complementary", { name: "Unavailable evidence" });
    expect(within(unavailable).getByText("cycles")).toBeTruthy();
    expect(within(unavailable).getAllByText(/could not bind this dimension/).length).toBeGreaterThan(0);
    expect(screen.queryByText("Paired result")).toBeNull();
  });

  it("keeps a partial fill inspectable when paired-cycle evidence is unavailable", () => {
    const section = evidenceFixture();
    section.cycles = {
      status: "unavailable",
      reason_code: "accounting_projection_unavailable",
      detail: "Paired cycles are unavailable: partial_grid_fills_are_not_supported.",
    };
    render(<GridTradeEvidence section={section} />);
    expect(screen.getByText(/Paired-cycle evidence unavailable: .*partial_grid_fills_are_not_supported/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Inspect Buy fill 1 of order o1" }));
    const inspector = within(screen.getByRole("complementary", { name: "Evidence inspector" }));
    expect(inspector.getByText("0.5", { selector: "dd" })).toBeTruthy();
    expect(inspector.getByText("96", { selector: "dd" })).toBeTruthy();
    expect(inspector.getByText(/Partial fill: the order still has remaining quantity/, { selector: "dd" })).toBeTruthy();
    expect(inspector.getByText(/Paired-cycle evidence unavailable: .*partial_grid_fills_are_not_supported/, { selector: "dd" })).toBeTruthy();
  });

  it("distinguishes a computed zero cycle count from unavailable cycle evidence", () => {
    const section = evidenceFixture();
    section.cycles = { status: "computed", coverage: "complete", source_identity: "cycles:empty", items: [] };
    render(<GridTradeEvidence section={section} />);
    expect(screen.getByText("Paired-cycle evidence computed: 0 completed cycles.")).toBeTruthy();
    expect(screen.queryByText(/Paired-cycle evidence unavailable:/)).toBeNull();
  });

  it("filters the event table to safety records and inspects the exact safety identity", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "safety" } });
    fireEvent.click(screen.getByRole("checkbox", { name: /Only the visible range/ }));
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("row")).toHaveLength(2);
    fireEvent.click(within(table).getByRole("button", { name: /Inspect Safety: late fill/ }));
    const inspector = screen.getByRole("complementary", { name: "Evidence inspector" });
    expect(within(inspector).getByText("late-fill-record:0", { selector: "dd" })).toBeTruthy();
    expect(within(inspector).getByText("epoch-record:0", { selector: "dd" })).toBeTruthy();
  });
});
