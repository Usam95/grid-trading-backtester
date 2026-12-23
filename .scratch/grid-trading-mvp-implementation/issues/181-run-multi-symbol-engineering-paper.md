# 181 — Run multi-symbol Engineering Paper with shared allocation

**Type:** runtime / accounting

**Blocked by:** 108, 179

**Status:** claimed

## Objective and acceptance

Extend the bounded local Engineering Paper composition beyond the single BTCUSDT preset. Reuse canonical decision and accounting logic and the Testnet campaign patterns. Keep the existing Ticket 108 diagnostic independently runnable.

- [ ] Support one, two and five concurrent symbol grids with separate market generations, warmups, price/quantity filters, timers, grid plan epochs, policies and evidence. Use one authoritative simulated account with per-grid allocation and a shared quote asset. Reject unsupported mappings and infeasible allocations before START.
- [ ] Durably reserve and settle base and quote assets and fees exactly once. Concurrent intents cannot overspend shared quote holdings, oversell base holdings or claim another grid’s inventory. Reconcile account totals to all grids, reserves and unallocated holdings after partial fills, paired rung sells, cancellations, stops and crashes.
- [ ] Provide explicit preflight, confirmation, bounded duration, per-grid and account STOP, incident scope and frozen recovery. Account STOP dominates every grid. Preserve the three-second freshness checks, quiet-feed dispatch inhibition and separate active/paused coverage. Validate combined REST weight, connection and queue budgets before admitting symbols.
- [ ] Prove single-grid parity, two grids competing for the last available allocation, divergent prices producing different decisions, one stale grid, simultaneous closes, restart with pending effects and five-symbol load. Verify zero credentials and zero venue dispatch. Emit the Ticket 179 manifest and capture interfaces for Ticket 183.

## Implementation record

### Offline checkpoint on 06a1831e

Added the Paper campaign modules for preflight, separate canonical initial
epochs, shared SQLite allocation postings, bounded controls, settlement and
Ticket 179 manifest assembly. One, two and five grid fixtures start against
one simulated account. The default total is 500 USDT for these fixtures.
The single BTCUSDT test uses the original 400 USDT grid allocation.

The seven `gridlab/tests/test_ticket181_*.py` modules passed 28 cases,
then the campaign module passed eight including the additional stale-writer
test. The tests cover exact fee and inventory outcomes, partial cancellation,
paired rung sells, competing funding, atomic rollback, quiet and stale
dispatch inhibition, STOP and replay. A resumed flat account fences the
old writer and requires fresh observations. Ruff checked the new modules.

The execution fixtures exercise canonical posting logic. They do not prove
real-feed simulator delivery. Integrated positive command admission, runtime
market ingestion, durable simulator settlement with pending effects, dynamic
adaptation, measured five-symbol load and end-to-end recording still need
verification. Recovery with pending effects remains frozen. No Testnet or
production orders are authorized by this checkpoint.

Append the tested revision, commands, observed results, limitations and evidence links before resolution. See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).
