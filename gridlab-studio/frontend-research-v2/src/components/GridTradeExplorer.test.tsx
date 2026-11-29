import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { GridTradeEvidence } from "./GridTradeExplorer";
import { evidenceFixture } from "../test/gridTradeFixture";

function chart() {
  return within(screen.getByRole("img", { name: /Evidence chart/ }));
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

  it("selects a table row, marks the chart marker, and shows the exact non-quote fee", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    fireEvent.click(screen.getByRole("button", { name: "Inspect Buy fill 2 of order o1" }));

    expect(chart().getByRole("button", { name: /Buy fill 2 of order o1/ }).getAttribute("aria-pressed")).toBe("true");
    const inspector = screen.getByRole("complementary", { name: "Evidence inspector" });
    expect(within(inspector).getByText("0.0005 BTC")).toBeTruthy();
    expect(within(inspector).getByText("fill-event:2", { selector: "dd" })).toBeTruthy();
  });

  it("operates a chart marker from the keyboard and surfaces an unbound fee as withheld", () => {
    render(<GridTradeEvidence section={evidenceFixture()} />);
    const marker = chart().getByRole("button", { name: /Sell fill 1 of order o2/ });
    marker.focus();
    expect(document.activeElement).toBe(marker);
    fireEvent.keyDown(marker, { key: "Enter" });

    const inspector = screen.getByRole("complementary", { name: "Evidence inspector" });
    expect(within(inspector).getByText(/^Unavailable: This engine fill could not be matched one-to-one/)).toBeTruthy();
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
