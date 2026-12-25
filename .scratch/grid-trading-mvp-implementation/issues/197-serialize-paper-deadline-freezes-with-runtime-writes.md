# 197 — Serialize Paper deadline freezes with runtime writes

Type: runtime correctness / Paper shutdown concurrency
Status: resolved
Label: ready-for-agent
Blocked by: None

## Observed failure

Pilot 33's durable campaign outcome is `failed`. At approximately its one-hour
deadline, the Paper worker raised `sqlite3.OperationalError: database is
locked` while `SQLiteModeIsolatedRuntime.admit_transport_observation_batch`
executed `BEGIN IMMEDIATE`. Pilot 33's command ledger contains only preview
and confirmation, with no operator STOP. The exception identifies the write
that failed to acquire SQLite's lock but not the transaction that owned it.

The runner's duration timer calls `freeze_operation()` on a separate thread
under `boundary_poll_lock`. The market flush path can call batch admission and
processing without that lock. This creates a falsifiable race: if the timer
freeze overlaps a runner-owned SQLite write, serializing those operations at
the runner boundary must eliminate the overlap and the lock failure in a
deterministic regression. Other service writers, a slow admission transaction,
and WSL SQLite behavior remain alternative explanations until ruled out.

## Acceptance criteria

- [x] A deterministic runner regression reproduces the timer and market-write
  overlap and fails with a SQLite-lock-equivalent error before the fix.
- [x] Timer-driven Paper freeze cannot overlap an in-flight runner-owned
  SQLite write transaction; a pending batch is not admitted after the expired
  budget is observed.
- [x] Durable freeze timestamps are captured at the actual serialized freeze
  boundary. Existing operating-duration accounting, capture behavior, and
  dispatch interlocks remain correct.
- [x] A non-Paper runtime and operator-initiated external freeze retain their
  existing behavior; the short operating-boundary guard does not cover network
  calls or hold a database transaction across processing.
- [x] The focused runner and isolated-runtime regressions pass without
  increasing SQLite's lock timeout or weakening freshness, deadline, or
  admission limits.

## Boundaries

- Preserve Pilot 33 and all other run evidence; do not clean up campaign data.
- Do not change the five-second Paper market freshness policy or the one-hour
  duration target.
- Do not change SQLite journal mode, global connection timeout, or external
  service behavior without evidence that this ticket's runner race is not the
  cause.
- No Azure resource or spend changes are in scope.

## Answer

Resolved on `codex/ticket-197-paper-budget-race`. The one-hour timer now closes
the Paper runner-write gate before polling durable boundaries. The existing
`boundary_poll_lock` serializes timer freeze against runner-owned generation
binding, market-batch admission/processing and Paper dispatch, safety-source
evidence writes, and closed-kline processing. A waiting market batch is
discarded when the deadline has expired. The actual durable freeze timestamp is
captured after the active bounded write section completes. Non-Paper timing and
operator-driven external freeze behavior remain unchanged; SQLite's five-second
connection timeout, the one-hour target, and five-second market freshness rules
are unchanged.

The focused regression first failed with `sqlite3.OperationalError: database is
locked` when the timer froze during an active market admission. After the fix,
the same interleaving completes with one serialized freeze. Its second case
fires the deadline while a market batch is pending and proves that batch is not
admitted. The retained Pilot 33 trace does not identify its actual lock owner,
so this test proves and removes the matching local race but does not establish
that it was the only possible external writer.

Verification passed:

```text
pytest gridlab/tests/test_ticket108_binance_runner.py -q  # 33 passed
pytest gridlab/tests/test_ticket21_online_runtime.py -q   # 31 passed
ruff check gridlab/src/gridlab/runtime/binance_runner.py gridlab/tests/test_ticket108_binance_runner.py
git diff --check
```

A fresh one-hour Paper run is still required to validate this fix against live
public market data.
