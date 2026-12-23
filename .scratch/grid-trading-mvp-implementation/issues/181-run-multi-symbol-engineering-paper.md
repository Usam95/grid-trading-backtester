# 181 — Run multi-symbol Engineering Paper with shared allocation

**Type:** runtime / accounting

**Blocked by:** 108, 179

**Status:** resolved

## Objective and acceptance

Extend the bounded local Engineering Paper composition beyond the single BTCUSDT preset. Reuse canonical decision and accounting logic and the Testnet campaign patterns. Keep the existing Ticket 108 diagnostic independently runnable.

- [x] Support one, two and five concurrent symbol grids with separate market generations, warmups, price/quantity filters, timers, grid plan epochs, policies and evidence. Use one authoritative simulated account with per-grid allocation and a shared quote asset. Reject unsupported mappings and infeasible allocations before START.
- [x] Durably reserve and settle base and quote assets and fees exactly once. Concurrent intents cannot overspend shared quote holdings, oversell base holdings or claim another grid’s inventory. Reconcile account totals to all grids, reserves and unallocated holdings after partial fills, paired rung sells, cancellations, stops and crashes.
- [x] Provide explicit preflight, confirmation, bounded duration, per-grid and account STOP, incident scope and frozen recovery. Account STOP dominates every grid. Preserve the three-second freshness checks, quiet-feed dispatch inhibition and separate active/paused coverage. Validate combined REST weight, connection and queue budgets before admitting symbols.
- [x] Prove single-grid parity, two grids competing for the last available allocation, divergent prices producing different decisions, one stale grid, simultaneous closes, restart with pending effects and five-symbol load. Verify zero credentials and zero venue dispatch. Emit the Ticket 179 manifest and capture interfaces for Ticket 183.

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

### Public Paper checkpoint through 69b36a8b

The campaign preflight reserves 25 USDT outside each grid's committed
allocation. In the five-grid probe this leaves 375 USDT in the five
runtime journals and 125 USDT outside them. The control database holds
exclusive grants and STOP decisions. Each journal alone owns its grid's
postings. A guard checks grants, run bindings, STOP and freshness before
local dispatch. Recovery preserves pending effects behind the interlock.

Run from a clean committed source tree with the locked environment and
`gridlab/src` on PYTHONPATH. Each invocation needs a fresh output directory.

```text
python -m gridlab.runtime.paper_campaign_probe OUTPUT --count 5 --confirm-local-paper
```

The diagnostic requests 90 seconds including warmup. No credentials or
venue orders were used. At 36da3aef a missed closed minute correctly
blocked handoff. At fc2a3d5d REST backfill succeeded but both initial
commands failed the canonical capital envelope. At 5eeaef94 two grids
received simulated acknowledgements and three of five did in a separate
run. At e03c1d9a the single-grid probe recorded the actual source close
and a quiet interval. It stopped without dispatch.

At 69b36a8b all five orders were acknowledged once by the simulator.
ETH stopped early. A depth-derived quote expired before durable admission
at 3.330500 s event age and 2.765000 s receipt age. The campaign failed.
All five sources recorded a close and the manifests remain incomplete.
All five journals recovered FROZEN_READY with OPEN simulated orders.
The control database recorded stopped. No settlement or resume is inferred.
The local evidence under `.scratch/t181-opening-five` contains 5,492,004
gzip bytes and 75,169,792 SQLite bytes. This short run cannot size Linux.

Verification used pytest with `-o addopts= -q --tb=short`. The initial
181 modules plus 108 Paper launch and 180 paired capture passed 121 tests.
The backfill subset passed 67. After the reserve correction 54 tests passed
and three stale fixture expectations failed. The corrected preflight
module passed all eight. The terminal stream module passed three and the
108 Binance runner, 181 runner and guard modules passed 33. These checks
overlap. Full-window coverage, pending-order reconciliation, paired
manifest binding and stable simultaneous operation still block resolution.

### Answer — Bounded five-grid recovery and coverage

The original opening probe hit 3.3305 seconds of quote age. Isolated
processes and bootstrap catch-up retain the three-second guard. Two
90-second public-only probes completed at 7ba3c2b2 and 9f7de389 in
`.scratch/t181-recovery-five` and `.scratch/t181-coverage-five`.
Each grid acknowledged one simulated order in one attempt, cancelled it
at STOP and reached FROZEN_READY with three posting batches and no fills.
Two recoveries of copies from the first probe preserved 500 USDT and
the posting counts. No authenticated orders were sent.

The second probe recorded these trade freshness intervals in milliseconds.
They exclude startup before runner observation and terminal settlement.

| Symbol | Active | Paused | Unready |
|---|---:|---:|---:|
| BTCUSDT | 46310 | 4702 | 2051 |
| ETHUSDT | 44594 | 5829 | 1858 |
| BNBUSDT | 46542 | 7110 | 4988 |
| SOLUSDT | 50953 | 1937 | 5141 |
| XRPUSDT | 21738 | 30924 | 526 |

All five sources reported quiet intervals. No full-window or simultaneous
readiness claim follows. Ticket 181 pytest with the original opening
journals passed 84 cases and fenced one spawned worker. Both worker cases
passed in isolation in 7.67 seconds. Crash tests cover proven no effect,
atomic rollback and refusal to release unknown dispatches. Paired capture
and longer-duration qualification remain open.

See the [implementation order](../map.md#concurrent-azure-engineering-paper-and-testnet-collection).

## Answer

The bounded local Engineering Paper composition supports one, two and five
grids. Fixed grants, per-grid runtime journals and the account STOP fence
reconcile against one simulated capital envelope. Unknown dispatches remain
frozen. Tests for simultaneous BTC and ETH paired rung sells applied each
close twice and recovered exactly 1017.5822 USDT from 1000 initial USDT,
with one completed cycle per grid. These are synthetic settlement fixtures.

`prepare_paired_manifest` derives the Paper descriptor from the confirmed
preview, actual seed inputs, external fee reserves and calibration. Supply
the independent Testnet descriptor, dependency digest and experiment ID.
`run_isolated_campaign` accepts this pairing with its own digest in addition
to the Paper confirmation. A changed build fails before directory creation.
Each worker writes the manifest binding into its hourly capture. The
coordinator stores the digest and Paper descriptor in paired-binding.json.
Tests used a fixture Testnet descriptor and real Paper journal opening
with supervision substituted. The public probes above were unpaired.

Launch admission now includes calibration, exchange rules, initial candles,
one handoff backfill, safety refreshes, aggregate polling and two bounded
1000-level depth snapshot attempts. Five grids reserve 25 connections and
5853 request weight per minute. This is a conservative Paper-only budget.
The source weights follow Binance Spot [general](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/general)
and [market](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market)
routes. Older preview identities remain readable for recovery.

The history, preflight, runner, stream, manifest, workers and checkpoint
modules passed 29 cases. Both plan cases passed, including distinct
executable rung ranges. Five existing settlement cases passed and the
new simultaneous close case passed after fixing its decimal fixture.
No authenticated venue calls were made. Linux packaging belongs to 110,
full paired capture to 180 and concurrent host qualification to 183.
