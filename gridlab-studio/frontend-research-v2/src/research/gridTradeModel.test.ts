import { describe, expect, it } from "vitest";

import {
  adaptationBands,
  clampViewport,
  explainReason,
  indexEvidence,
  itemsOf,
  pointIndexForBar,
  presetViewport,
  samplingDisclosure,
  zoomViewport,
  type GridTradeSection,
} from "./gridTradeModel";
import { evidenceFixture } from "../test/gridTradeFixture";

describe("grid trade evidence model", () => {
  it("indexes each same-candle fill under its own backend identity", () => {
    const section = evidenceFixture();
    const index = indexEvidence(section);
    const sameBar = itemsOf(section.fills).filter((fill) => fill.bar_index === 2);
    expect(sameBar.map((fill) => fill.fill_event_id)).toEqual(["fill-event:1", "fill-event:2"]);
    for (const fill of sameBar) {
      expect(index.get(fill.fill_event_id)?.fill).toBe(fill);
    }
    expect(index.get("fill-event:3")?.kind).toBe("fill");
    expect(index.has("unknown-event")).toBe(false);
  });

  it("maps a bar to the exact or aggregate point that contains it", () => {
    const points = itemsOf(evidenceFixture().candles);
    expect(pointIndexForBar(points, 4)).toBe(4);
    expect(pointIndexForBar(points, 99)).toBe(-1);
  });

  it("keeps viewport math inside the returned point range and never below the minimum span", () => {
    expect(clampViewport({ start: -10, end: 3 }, 100)).toEqual({ start: 0, end: 13 });
    expect(clampViewport({ start: 90, end: 200 }, 100)).toEqual({ start: 0, end: 99 });
    expect(clampViewport({ start: 4, end: 4 }, 100, 8)).toEqual({ start: 4, end: 11 });
    const zoomed = zoomViewport({ start: 0, end: 99 }, 100, 50, 0.5);
    expect(zoomed.end - zoomed.start).toBeGreaterThanOrEqual(7);
    expect(zoomed.start).toBeLessThanOrEqual(50);
    expect(zoomed.end).toBeGreaterThanOrEqual(50);
    expect(presetViewport("last_100_points", 1000)).toEqual({ start: 900, end: 999 });
    expect(presetViewport("all", 6)).toEqual({ start: 0, end: 5 });
  });

  it("discloses aggregation and explains unavailable reason codes without inventing facts", () => {
    const section = evidenceFixture();
    expect(samplingDisclosure(section)).toContain("All 6 source bars are returned as exact candles.");
    const aggregated = {
      ...section,
      sampling: { ...section.sampling, source_bar_count: 9000, retained_point_count: 4096, exact_point_count: 4000, aggregate_point_count: 96, bucket_size_bars: 3 },
    } as GridTradeSection;
    expect(samplingDisclosure(aggregated)).toContain("96 aggregate points");
    expect(explainReason("fill_not_bound_to_allocation_projection")).toContain("withheld");
    expect(explainReason("unknown_code", "Backend detail.")).toBe("Backend detail.");
  });

  it("derives adaptation bands only from recorded state records", () => {
    expect(adaptationBands(evidenceFixture())).toEqual([]);
    const section = evidenceFixture();
    const withStates = {
      ...section,
      adaptation_states: {
        status: "computed",
        source_identity: "a",
        items: [
          { epoch_record_id: "epoch-record:0", bar_index: 0, regime_state: "RANGE_NORMAL" },
          { epoch_record_id: "epoch-record:1", bar_index: 3, regime_state: "TREND_UP" },
        ],
      },
    } as unknown as GridTradeSection;
    expect(adaptationBands(withStates)).toEqual([
      { startBar: 0, endBar: 2, state: "RANGE_NORMAL" },
      { startBar: 3, endBar: 5, state: "TREND_UP" },
    ]);
  });
});
