# 180 — Record replay inputs for Paper and Testnet

**Type:** runtime / capture

**Blocked by:** 179

**Status:** claimed

## Objective and acceptance

Use the existing public connector and authoritative runtime journals. Add bounded capture around both runtimes. The December 17 campaign retained orders and outcomes but disabled trade streams. A market recorder must cover the entire window, including periods with no orders.

- [ ] Capture each selected symbol from warmup through terminal reconciliation. Retain individual public trades and reconciled aggregate trades with source IDs, maker side, ranges and REST cursor proof. Preserve best bid/offer, depth snapshots and ordered diffs with bridge checks, candle updates, corrections and closed candles. Retain raw inputs as well as normalized values, including clock samples and applicable rule changes. Validate Testnet endpoint support and report any unavailable required source as incomplete.
- [ ] Retain trigger order, timers, safety gates and decisions, policy changes, adaptation state, grid plan epochs, order intents, send/ack/cancel times, accepted terms, partial fills, fees by asset, paired rung sell links, terminal disposal, allocation postings, balances and reconciliation outcomes. Preserve redacted private execution facts and order correlations without credentials, signatures or reusable authorization material.
- [ ] Bind reconnects, duplicates, resets, missing sequences, backlog and dropped frames to the affected grid, source and interval. Detect divergent overlaps and maintain proven continuity across backfill. Never count an unproven interval as complete. Keep evidence capture separate from dispatch authority and bound queues, memory, disk and request weights across symbols.
- [ ] Test fan-out with interleaved symbols, changing rules, a partial fill, cancellation, a quiet feed, restart and a deliberate gap. Verify event values against source fixtures, prove no cross-symbol leakage, and measure capture lag under bursts. Verify recording failure is visible and follows the declared safe-stop policy.

## Implementation record

### Public-feed recording checkpoint

Run `python -m gridlab.runtime.paired_capture PATH --origin
production_public --symbol BTCUSDT --seconds 45` or select `testnet`.
Use an unused output path. Run the same command with just the path for
offline verification. This public-only recorder attaches no credentials and
starts no campaign. It bounds byte count and request cadence, records
monotonic ordering using Ticket 179 payload wrappers, and leaves incomplete
captures readable after a failure. Verification checks generation, symbol,
source hashes, terminal boundary, and exact REST/WebSocket aggregate overlap.
Use `--manifest PATH` to bind a capture to a Ticket 179 experiment, run and
grid, and pass the same manifest to offline verification.

The initial capture surfaced a parser defect. Testnet REST records carried
the production endpoint in provenance even though the transport queried
Testnet. The poller now binds the environment to REST parsing, and both
record construction and verification reject cross-origin provenance.

- Production public BTCUSDT retained 5,926 WebSocket records and 227
  reconciled aggregates with 219 exact overlaps. No closed candle was
  retained during that window, and the feed reported quiet periods.
- The corrected Testnet BTCUSDT retry retained 29 WebSocket records and
  verified aggregate IDs 1523228 and 1523229 against both sources with
  Testnet REST provenance. Quiet trades and a stale depth-derived BBO
  ended the generation before a closed candle was retained.
- Raw files remain local in the Ticket 180 worktree at
  `.scratch/ticket180-production_public.jsonl` and
  `.scratch/ticket180-testnet-provenance.jsonl`. The first Testnet file
  predates the provenance fix and is unsuitable for replay. Both corrected
  verification reports mark their public windows incomplete.

Still required for acceptance: integrate capture with both authoritative
runtime paths from warmup through terminal reconciliation, capture clock/rule changes and the full
runtime event and private outcome families, and qualify concurrent
multi-symbol budgets, continuity, burst handling and safe stop.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
