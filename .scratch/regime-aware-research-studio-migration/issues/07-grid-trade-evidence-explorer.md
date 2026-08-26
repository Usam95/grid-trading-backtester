# 07 — Add the interactive grid and trade evidence explorer

**What to build:** Connect the approved visual-analysis design to real backend
evidence so the operator can zoom, pan, inspect, and understand where the grid,
orders, fills, paired cycles, adaptation transitions, inventory, and performance
changed for one selected result.

**Blocked by:** 06 — Consolidate completed work in Results.

**Status:** ready-for-agent

## Current problem

Numerical summaries are insufficient for the operator to develop confidence in
the strategy behaviour. Existing result tables and simple charts do not provide
one synchronized, evidence-linked view of price, grid plan epochs, trades, and
causal events. The visual sketch is illustrative and must now be backed by
canonical records rather than reconstructed browser guesses.

## Required behaviour

- Add a typed backend chart/evidence contract for a selected immutable result.
  It supplies downsampled candles/volume plus exact event references for grid plan
  epochs, rung prices, managed orders, partial and complete fills, fees, paired
  rung cycles, terminal disposal, inventory/accounting checkpoints, adaptation
  states/transitions, and material safety events where available.
- Preserve source identities and event/ledger references. Downsampling may reduce
  market-series points but must not erase material execution or safety events.
- Render candlesticks or an equally faithful price series, grid rungs by epoch,
  buy/sell fill markers, paired-cycle connectors, regime/adaptation bands,
  volume, crosshair, tooltips, wheel/pinch zoom, drag pan, range presets, reset,
  and independently toggleable layers.
- Selecting a marker or table row highlights both and opens an evidence inspector
  with time, side, price, base quantity, quote amount, fee asset/amount, order and
  rung identities, epoch, adaptation state, paired obligation/result, and a
  plain-language explanation derived from backend reason codes.
- At wider ranges, aggregate visual clutter without losing exact drill-down.
  Disclose aggregation and allow expansion. Never invent a trade marker from an
  equity curve or candle crossing.
- Link price, volume, equity/P&L/drawdown, inventory, and event views by time range
  where those backend series exist.
- Ensure keyboard operation, non-colour distinctions, accessible event details,
  responsive layout, and reduced-motion compatibility.

## Acceptance criteria

- [ ] The explorer displays real result candles, grid plan epochs, and canonical
  fills and proves each marker resolves to exact backend evidence.
- [ ] Zoom, pan, presets, layer toggles, crosshair, table/chart selection, and
  evidence inspection work on desktop and narrow viewports.
- [ ] Partial fills, multiple fills in one candle, fees in non-quote assets,
  epoch changes, cancelled orders, terminal disposal, and safety events are
  represented without misleading reconstruction.
- [ ] Market downsampling retains all material execution/event references and
  clearly reports source versus returned point counts.
- [ ] A missing evidence dimension is shown as unavailable, not synthesized.
- [ ] Performance remains usable on a full-history result under a declared point
  and event budget.
- [ ] Backend contract/property tests, frontend interaction/accessibility tests,
  and a real-backend browser workflow cover zoom and event drill-down.

## Non-goals

- Do not turn this into an order-entry or strategy-control chart.
- Do not put TradingView, venue, or database authority in the browser.
- Do not visualize multiple candidates as overlapping trade-marker clouds.

## Verification and handoff

Verify event-to-ledger identity, downsampling invariants, edge-case fills, and
large-result performance. Capture browser evidence at desktop and narrow widths
and state whether the tested result is synthetic, fixture-backed, or produced by
the canonical engine.

