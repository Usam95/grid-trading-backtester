# 180 — Record replay inputs for Paper and Testnet

**Type:** runtime / capture

**Blocked by:** 179

**Status:** open

## Objective and acceptance

Use the existing public connector and authoritative runtime journals. Add bounded capture around both runtimes. The December 17 campaign retained orders and outcomes but disabled trade streams. A market recorder must cover the entire window, including periods with no orders.

- [ ] Capture each selected symbol from warmup through terminal reconciliation. Retain individual public trades and reconciled aggregate trades with source IDs, maker side, ranges and REST cursor proof. Preserve best bid/offer, depth snapshots and ordered diffs with bridge checks, candle updates, corrections and closed candles. Retain raw inputs as well as normalized values, including clock samples and applicable rule changes. Validate Testnet endpoint support and report any unavailable required source as incomplete.
- [ ] Retain trigger order, timers, safety gates and decisions, policy changes, adaptation state, grid plan epochs, order intents, send/ack/cancel times, accepted terms, partial fills, fees by asset, paired rung sell links, terminal disposal, allocation postings, balances and reconciliation outcomes. Preserve redacted private execution facts and order correlations without credentials, signatures or reusable authorization material.
- [ ] Bind reconnects, duplicates, resets, missing sequences, backlog and dropped frames to the affected grid, source and interval. Detect divergent overlaps and maintain proven continuity across backfill. Never count an unproven interval as complete. Keep evidence capture separate from dispatch authority and bound queues, memory, disk and request weights across symbols.
- [ ] Test fan-out with interleaved symbols, changing rules, a partial fill, cancellation, a quiet feed, restart and a deliberate gap. Verify event values against source fixtures, prove no cross-symbol leakage, and measure capture lag under bursts. Verify recording failure is visible and follows the declared safe-stop policy.

## Implementation record

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
