# Ticket 164 six-hour endurance preflight

## Result on 2026-12-11

**No-go at preflight.** The single Binance Spot Testnet preview was
refused before START. The 21,600-second window never armed. The first-hour
checkpoint, full-session readiness, hourly breakdown and live monitor series
are unscored because no active interval exists. The five-minute M3 pass and
the previous one-hour STOP remain separate, earlier evidence.

The supervisor verified a clean
`codex/ticket-164-binance-spot-testnet` at
`68a1993b904373f06d88b8a942a1d16e92218bb1`. Its fresh journal used
ETHUSDT strategy mode, 15 USDT principal per rung, 150 USDT initial quote,
zero initial ETH, 5 USDT fee headroom and 160 USDT maximum managed capital.
The cap was 25 USDT per order, four open managed orders and eight
placement intents. The clock limits remained 800 ms effective and
500 ms corrected residual, with a five-second executable quote limit.
The supervisor used the Windows process-scoped wake request for preflight
and released it at exit.

## Admission refusal

Preflight started at 01:18:43.515 CET. Preview exited with code 3 and
reported `STALE_MARKET_EVENT` in
`final_startup_market_mark_refresh`. The connector's
`market_stream_delivery` check measured 4,875 ms monotonic queue age
for an `ethusdt@kline_1m` frame against its 2,000 ms limit. The refusal
occurred in the 35.906-second startup attempt. The clock sample was
placement-ready with a +4 ms corrected residual, 406 ms validation RTT
and 448 ms combined validation uncertainty. This separates the actual
queue-age refusal from clock-quality or strategy eligibility refusal.

The largest observed handoff residence was 8,233 ms. This is a separate
queue measurement and is not added to the Kline frame's 4,875 ms age.
The initial depth bridge took 15,468 ms. The raw queue peaked at four
frames and 1,502 bytes. The instrumented signed GETs returned 2xx, with
no recorded retry or backoff and peak reported one-minute used weight
of 124. These observations establish that the consumer received stale
market evidence. They do not isolate producer cadence, a blocked
connector or delayed runtime processing as the primary reason it aged.
No clock, quote or queue threshold was changed to obtain admission.

## STOP and accounting

The read-only journal check before cleanup found null `active_since`,
zero order intents, outbox records, bindings, reservations and unresolved
financial facts, and 150 USDT in the available allocation. Standard
authenticated STOP applied at 01:20:22.966 CET and exited 0. Its
`rest_overlap_complete` and `complete` fields were true, with account
reconciliation ready and `order_actions: none`.

| Outcome | Verified value |
|---|---:|
| START transitions / active duration | 0 / 0 s |
| Orders submitted, accepted, canceled or filled | 0 |
| Fills, partial executions and grid cycles | 0 |
| Available USDT / reserved USDT / ETH inventory | 150 / 0 / 0 |
| Open managed orders / unresolved commands / unresolved bindings | 0 / 0 / 0 |
| Commissions / realized result / marked allocation change | 0 / 0 / 0 |

The settled journal retained only the applied STOP operator command. Its
read-only integrity check returned `ok`. There was no active runtime
resource, strategy or profitability series to assess.

## Offline verification and qualification decision

The corrected runtime passed the focused split-SELL, same-timestamp
reconciliation, contradictory-metadata, monitor coverage and
21,600-second deadline tests. Controlled tests cover continuation after
a passing first-hour checkpoint and STOP after a failed checkpoint.
The complete focused selection had 254 passing tests, one identical
legacy v1 fingerprint failure reproduced at the pre-change baseline,
and three passing subtests. The seven reconciliation cases and the
identity-recovery fixture targeted rerun passed. Exact commands, earlier
interval analysis and baseline caveats are in the [post-hour review](ticket-164-post-hour-review.md).

**No-go for the next endurance or 24-hour qualification pending fresh
admission evidence.** The startup trace supplies a reproducible condition
for a focused recorded-input test. Correlate Kline producer receipt,
enqueue, consumer-age rejection and generation replacement during final
refresh before tuning the startup path. A subsequent authorized run must
reach START with fresh market evidence and produce valid startup and
first-hour monitor evidence before it continues. No qualifying external
fill or profitability evidence was added by this attempt.

Artifacts are in the canonical checkout's `.studio/testnet` under
`ethusdt-15-150-ticket164-six-hour-20261211`.

| Suffix | SHA-256 |
|---|---|
| `.config.json` | `f820666ebbb93b397cebf31f42a277dc23b836fd5ecaa154a71dfab8eadbd1f7` |
| `.preview.json` | `c2244e09e36e3483934d0e0efcdfd809341dfff8b3d038a11b55140bb45af73b` |
| `.stop-final.json` | `78a488173a786ef3dff3933a31e649c52e741858b8705403dceed5d3a46e8afc` |
