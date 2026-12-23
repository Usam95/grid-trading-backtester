# 181 — Run multi-symbol Engineering Paper with shared allocation

**Type:** runtime / accounting

**Blocked by:** 108, 179

**Status:** open

## Objective and acceptance

Extend the bounded local Engineering Paper composition beyond the single BTCUSDT preset. Reuse canonical decision and accounting logic and the Testnet campaign patterns. Keep the existing Ticket 108 diagnostic independently runnable.

- [ ] Support one, two and five concurrent symbol grids with separate market generations, warmups, price/quantity filters, timers, grid plan epochs, policies and evidence. Use one authoritative simulated account with per-grid allocation and a shared quote asset. Reject unsupported mappings and infeasible allocations before START.
- [ ] Durably reserve and settle base and quote assets and fees exactly once. Concurrent intents cannot overspend shared quote holdings, oversell base holdings or claim another grid’s inventory. Reconcile account totals to all grids, reserves and unallocated holdings after partial fills, paired rung sells, cancellations, stops and crashes.
- [ ] Provide explicit preflight, confirmation, bounded duration, per-grid and account STOP, incident scope and frozen recovery. Account STOP dominates every grid. Preserve the three-second freshness checks, quiet-feed dispatch inhibition and separate active/paused coverage. Validate combined REST weight, connection and queue budgets before admitting symbols.
- [ ] Prove single-grid parity, two grids competing for the last available allocation, divergent prices producing different decisions, one stale grid, simultaneous closes, restart with pending effects and five-symbol load. Verify zero credentials and zero venue dispatch. Emit the Ticket 179 manifest and capture interfaces for Ticket 183.

## Implementation record

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
