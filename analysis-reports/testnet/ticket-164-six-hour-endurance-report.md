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

## Continuation with the approved 15-second Kline policy

The policy commit `e37264a411af8f85c530ce8b04448f8a3cb2de8b` allows 15.000 seconds
inclusive on the validated Testnet strategy Kline stream. The recorded
connector reproduces the 4.875-second refusal with the old policy and
admits the same delay with the approved policy on normal delivery and
deferred replay. It verifies 14.999, 15.000 and 15.001 seconds, depth
bootstrap, unchanged depth and quote queue behavior, and original source
and receipt timestamps. The 27 connector tests passed. The wider
selection also exercised final stale-input refusals, rotation, monitor,
checkpoint and STOP. Its in-progress bootstrap fixture was corrected and
passed in the final connector run.

The new Testnet preview passed its admission checks. It reviewed one
ETHUSDT maker BUY of 0.0106 ETH at 1,413.96 USDT, with 14.987976 USDT
notional. Preview clock evidence was placement-ready with a −17.5 ms
corrected residual and 455 ms combined uncertainty. The launcher used
the same 21,600-second profile and approved capital and order limits.

START applied at 06:28:42.607 CET. The runner failed during its first
monitor capture, before any dispatch. On a 21,600-second profile,
distributions sample every sixth observation. The monitor created an
empty numeric bucket on sample one and tried to compute its minimum in
the startup snapshot. This raised `IndexError: list index out of range`.
The terminal capture repeated the failure. There was no queue-age
refusal in this continuation and no first-hour checkpoint score.

The first STOP latched at 06:28:46.076 CET. The supervisor separately
verified standard authenticated STOP, with the final account snapshot at
06:29:01.218 CET. The read-only journal retained one admitted placement
intent with zero dispatch attempts and zero submitted notional. The
dispatch interlock was latched in `FROZEN_READY`, with 150 USDT available,
zero reservations, bindings, fills, cycles, and unresolved financial
facts. STOP reported zero open orders and unresolved commands or
bindings. The journal integrity check returned `ok`.

The offline monitor regression reproduces the exact failure on the old
code. The repair creates distribution buckets only when a value is
sampled, while the startup artifact still preserves its current
observations. The observation wrapper now retains an unexpected snapshot
exception as a critical monitor error so reporting cannot interrupt
standard STOP. The recorded decoder-to-monitor lifecycle uses the
21,600-second configuration and verifies exception containment. The
focused monitor and application selection passed 27 tests and three
subtests, with 62 cases deselected by the filter. The
corrected startup monitor remains externally unverified. A fresh
external session requires renewed authorization after the admitted
START and critical monitor failure.

The preserved artifact stem is
`ethusdt-15-150-ticket164-six-hour-kline15-20261211`.

| Suffix | SHA-256 |
|---|---|
| `.config.json` | `3bf82e14a44e944b4ede952ad494d5ce317e91da49ee16403a984dcce9e0bf43` |
| `.preview.json` | `69b840c02aca01efe0919828c84e43858fca73330e7dbaeac62403c386a964af` |
| `.stop-recovery.json` | `5084b67ef171dfc11ff3b315befba28b8586040e1406330bee4815359a2f743a` |

## Continuation after fc283ce on December 11, 2026

The previous journal still binds native order `2083201` to client order
`gl6814e774f61537c6f8e8f0d021d657a5`, canceled unfilled with reconciliation
complete. Its second intent remains undispatched behind STOP. The
read-only journal hash matched the previous report. The 3.312-second
attempt remains unscored. No competing local Testnet application
process was found. The new journal passed through the normal authenticated
account and open-order preflight before reaching canonical maker validation.

### Active market boundary

The focused recorded test admits and acknowledges an initial order
through the production Binance Testnet adapter and durable SQLite
runtime. It then feeds an accepted depth snapshot, a subsequent normalized
book ticker and an unsupported record to the actual active loop. The
snapshot preserves bridge provenance without advancing the executable
quote or altering the binding, counters, allocation or transport requests.
The next book ticker reaches the validated quote and accounting path.
The unsupported type raises an explicit error and the recorded STOP
cancels the original order exactly once. A separate controlled
connector test verifies emission of the accepted snapshot after a quiet
depth bridge. The tests use recorded dependencies. They passed as part
of 24 focused tests and three subtests.

| Enabled Testnet record | Active handling |
|---|---|
| Generation started or closed | Bind a new generation through Kline overlap, or close and flag the market gap. A start for the same generation changes nothing. |
| Accepted depth snapshot | The connector owns the bridge. The runner records the generation, symbol, bridge status, update ID, receipt and consumption times, and payload hash. |
| Public market event | Validated BBO and closed Kline enter durable ingress. Depth diffs support connector continuity. The runner leaves executable freshness to the validated quote, including the bounded REST fallback. |
| Connector incident | A fatal incident raises and invokes STOP. Nonfatal incidents do not grant trading authority. |

The configured Testnet feed disables the aggregate and raw trade streams
and does not install the optional aggregate reconciliation pipeline that
emits the auxiliary aggregate-REST and depth-derived observation records.
An unsupported object remains fatal. The monitor can now record its
type and receipt at the consumer without retaining the object's contents.

### Fresh preview and reconciliation

- Source `e17a741d849bf69e2d650c689db2b650e74ea500`, profile
  `ethusdt-fill-observation-6h` / `five-250`. Five geometric rungs,
  ±2.5% normal and ±3.0% high-volatility/maximum half-width, zero upward
  shift, 15 USDT principal per BUY, 150 USDT quote allocation, zero
  initially allocated ETH, 5 USDT fee headroom, 160 USDT managed capital,
  25 USDT per order, four open managed orders and 60 placements.
- Configuration identity
  `sha256:17567ee17102b1fa69eb0517ba73c08de095e84e0b7a0bfa2371bb59896858e1`.
  Journal run ID
  `sha256:c1c81a4b872ec9777ffe2cd6b3ce5670b680d6f16f9717312175aa78e1761124`.
  No confirmed preview digest was issued.
- At 08:30:12.867 CET the durable ETHUSDT bid and ask were 1,447.64 and
  1,447.65 USDT. The selected 1,448.74 USDT maker BUY breached the
  strictly-below-ask gate by 1.09 USDT. The preview emitted
  `FILL_PROFILE_BUY_NOT_PASSIVE` with both exact prices and exited 4.
  Clock evidence was placement-ready with −4 ms corrected residual,
  422 ms validation RTT and 453 ms validation uncertainty.
- START was never applied, so the active start and six-hour deadline
  were never established. Active duration and sample count were zero.
  No first-hour decision, endurance score, or external evidence of active
  snapshot handling was produced.
- STOP applied at 08:30:28.260 CET. Authenticated REST reconciliation
  found zero open orders, unresolved commands or unresolved order
  bindings. The read-only journal passed integrity and allocation
  invariants and contained zero admitted intents, dispatch attempts,
  native or client order bindings, partial or full fills, paired SELLs,
  commissions or cycles. The allocation held 150 USDT available,
  zero reserved and zero ETH inventory.

The artifact stem is `ethusdt-fill-observation-6h-20261211-e17a741` in
the canonical checkout's local `.studio/testnet`. The current campaign
ended at the preview gate.

| Suffix | SHA-256 |
|---|---|
| `.config.json` | `84d496fe99baa1879bbf8e52abdb282f2cd0242181c85f1c9cbe214d3230ae2f` |
| `.preview.json` | `cfb5f8642bbb0d1dd0438a0411f49cfd7b786022f87a62fb24874e7224788ba5` |
| `.stop-recovery.json` | `1477c6011102c9b629c6b876f96159c4dfccd7f170a34f989cb02e77033286fc` |
