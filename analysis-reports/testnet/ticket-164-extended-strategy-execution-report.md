# Ticket 164 — External M3 qualification and extended strategy execution

## Result

**External M3 did not qualify.** Confirmed START submitted one genuine canonical ETHUSDT strategy order and Binance Spot Testnet accepted it. The adapter persisted the wrong venue order identity. Authenticated reconciliation and the normal STOP reopen refused it. The STOP interlock was latched before any further placement. Targeted cleanup canceled the only managed order, and authenticated order, trade and balance evidence verified zero fills, zero commissions and zero managed orders open at the venue. Local reconciliation remains incomplete.

The controlled restart checkpoint and explicit continuation were not reached. The one-hour phase required M3 to pass. Extended durations were not implemented or run in this continuation. No second placement session, production activity, or additional five-minute read-only diagnostic occurred.

## Source and configuration

The run used clean source `912a5daea223eb4ad1abddad483c19f082090c60` on `codex/ticket-164-binance-spot-testnet` and a fresh isolated database. The effective configuration was strategy mode, ETHUSDT, 15 USDT rung principal, 150 USDT initial quote allocation, zero initial ETH, 5 USDT fee headroom, 160 USDT maximum managed capital, 25 USDT per order, four open managed orders and eight new placement intents. Readiness and active limits were each 300 seconds. Testnet clock policy v2 applied its inclusive 800 ms effective bound and independent 500 ms measured-residual gate, with five-second BBO freshness and `recvWindow=5000`.

The fresh plan passed canonical economic and funding checks. Its economic analysis evaluated 49.6835 USDT of total commitments against the 150 USDT quote envelope. The evaluated adjacent cycle margin was 0.198151416 USDT after its modeled fees. The exact initial intent was a maker BUY of 0.01040000 ETH at 1,431.64000000 USDT for 14.889056 USDT. The preview clock was placement-ready with a 9 ms corrected residual and 471 ms combined uncertainty. START used the exact saved digest.

## Lifecycle and final accounting

Times are CET on 2026-12-10.

| Time | Measured event |
|---|---|
| 21:45:51.277 | Fresh digest-bound preview saved. |
| 21:47:07.610 | Operator START applied. Original active deadline was 21:52:07.610. |
| 21:47:08.293 | Binance accepted the canonical maker BUY as native order `1995199`. One dispatch attempt and one placement intent were durable. |
| 21:47:10.016 | Active account overlap hit `authenticated Testnet observation conflicts with bound venue order ID`. The runtime applied STOP 2.406 s after START. A cancellation request entered the local queue. No additional placement followed. |
| After the failed active session | Explicit CLI STOP reopened the saved run and failed at `authenticated Testnet order query does not match its durable binding` before it could dispatch a cancellation. |
| 21:49:20.724 | Targeted Testnet cancellation returned HTTP 200. It targeted only the exact reviewed client ID and authenticated native order ID. The order was open at the venue for 132.431 s. |
| After cancellation | Authenticated query by native ID returned terminal `CANCELED` and the order-scoped trade query returned zero executions. The final authenticated ETH and USDT free and locked balances matched the pre-placement snapshot. No liquidation was attempted. |

The retained local outbox has one placement acknowledgement. It stores the managed client ID in its venue ID field. The local allocation still records 135.110944 USDT available and 14.889056 USDT reserved, totaling 150 USDT, with no ETH, fills or commissions. The invalid identity blocks admission of the terminal exchange evidence. One authenticated order observation and one local cancellation request remain unprocessed. The original journal was preserved with the STOP latch in place. The application has no supported audit-preserving binding correction for that journal, so its local reservation and terminal state remain unresolved.

## Root cause and correction

The order acknowledgement classifier preferred `clientOrderId` to Binance's `orderId` and fell back to the requested client ID. The REST observation correctly supplied the native ID. The durable binding check refused the mismatch as designed. The cancellation classifier had the same namespace error and could use the distinct cancellation request ID as the order identity. The offline reproduction returned the placement client ID and the cancellation request ID where both should have returned `1995199`.

An accepted placement acknowledgement now requires the matching `clientOrderId` and a native `orderId`. A terminal cancellation acknowledgement requires the managed `origClientOrderId` and the native `orderId`. Missing or invalid identities and `PENDING_CANCEL` remain ambiguous and cannot publish a definitive acknowledgement. Authenticated cancellation stream events use the original client ID when it is present. The strict REST comparison, durable binding checks and no-resubmit behavior remain unchanged. The fix applies to future acknowledgements. Existing journal facts retain their original recorded identity. [Binance Spot Testnet REST order contracts](https://developers.binance.com/en/docs/products/spot/testnet/rest-api#cancel-order-trade) · [Testnet user-data order events](https://developers.binance.com/en/docs/products/spot/testnet/user-data-stream#order-update)

## M3 and extended results

| Metric | M3, bounded to 5 min | Extended 1 hour |
|---|---|---|
| Technical readiness | Active time series unavailable. The separate prior read-only result was 99.70%. | Blocked by M3 |
| Strategy evaluations | One eligible preview and a successful START recheck. No sustained evaluation count captured. | Blocked by M3 |
| Orders submitted / accepted | 1 / 1 | No session |
| Orders filled | 0 partial or complete | No session |
| Orders cancelled | 1, independently verified at the venue | No session |
| Completed grid cycles | 0 | No session |
| Total commissions | 0 | No session |
| Realized P&L | 0 USDT from zero executions | No session |
| Unrealized P&L | 0 USDT from zero allocated ETH and zero fills | No session |
| Clock interruptions | No clock refusal recorded at preview or START. Active count unavailable. | No session |
| WebSocket reconnects | No measured count | No session |
| Peak memory usage | Unmeasured | No session |
| Accounting discrepancies | Zero scoped venue balance deltas. One unreleased local reservation and one stale open binding remain. | No session |
| Remaining open orders | 0 at the venue. One stale local open binding. | No session |
| Unresolved outcomes | Exchange order and cancellation known. Durable reconciliation incomplete. | No session |

The application latched STOP before the restart checkpoint. There is no external restart, continuation, fill handling, follow-on order, or long-duration stability evidence from this run. CPU, memory, queue series, database growth over time, market regime transitions and drawdown were not measured. The final preserved database size was 1,806,336 bytes. All accounting and P&L values in this report are Testnet diagnostics. A six-hour qualification depends on successful M3 and one-hour results, including continuous monitoring and clean durable STOP.

## Offline verification

The failing adapter fixtures reproduced the namespace error. The final adapter, signing and authenticated transport selection passed **85 tests**. The two recorded application scenarios `fill_restart_stop` and `rest_depth_fallback_m3_lifecycle` passed through placement, authenticated overlap, restart and STOP using the production acknowledgement classifier and distinct client and venue IDs. The recorded fixture exercises partial and complete fills, commissions, deduplication and the paired rung sell. No further external qualification order was submitted.

## Preserved evidence

The artifacts are under `.studio/testnet/` in the canonical workspace and are excluded from Git. The filename stem is `m3-eth-15-150-20261210-external-912a5da`.

| Artifact suffix | Contents |
|---|---|
| `.config.json` | Redacted effective environment, active limits and capital configuration |
| `.preview.json` | Reviewed exact terms, digest and canonical economics |
| `.recovery-before.json` and `.recovery-pre-cancel.json` | Authenticated native identity and pre-cancel `NEW` status |
| `.recovery-terminal.json` | Exact order cancellation acknowledgement, terminal query and empty trade history |
| `.recovery-account.json` | Authenticated ETH and USDT balance deltas compared with the pre-placement snapshot and unresolved local obligations |
| `.sqlite3` | Original isolated journal, retained with STOP latched |

Terminal evidence SHA-256 `48cd9333e29fab07344b0dcc7a348db6f88a576d03694e4d71bf9950a2d54f00`. Account evidence SHA-256 `c14593a78a1df3ffd3b202e64f463ab028eaec91d8b7d32f38b633b698577756`. Original journal SHA-256 `2e1dd0803682304f173bc2e6f0f0eb46bf276e382d1a504edf0fb98c450d962f`.

## Audited recovery of the previous journal

The continuation began at `da32687`. The original bytes were copied to
`.immutable-original.sqlite3`, marked read-only and verified against the
original SHA-256 above. The new `recover-terminal-identity` action verified
both authenticated lookup paths for order `1995199`, an empty scoped trade
page, absence from open orders and a fresh account snapshot. On an independent
`.recovery-test.sqlite3` copy, it released 14.889056 USDT. Repeating the
command returned the same audit identity with `applied: false`.

The affected journal then recovered through the same command using fresh
authenticated evidence. The 21 previous runtime journal entries and their
ingress payloads remained intact. Four normal ingress transitions extended
the history to 25 entries. The binding is `1995199 / CANCELED`, the allocation
has 150 USDT available and zero reserved, and the STOP interlock remains
latched. There are zero fills, zero unprocessed items, one identity correction
record, and no outstanding exchange order or local cancellation. The queued
cancel was accounted for as `PROVEN_NO_EFFECT` with zero dispatch attempts.
SQLite integrity check returned `ok`.

The recovery proof is `.affected-journal-recovered.json`, SHA-256
`b29ce532b8b03e6db62fbfbfcd8d9d36073f3453e66c42e616111303fca9c1c5`.
The repaired journal SHA-256 was
`2e20f7f4f3fe991927a288c6b5b8da2e4b9a3f32a1fe35d641128a64ee70a1f2`
after verification. This recovery made no exchange write or history rewrite.

## One fresh external M3 attempt after identity recovery

**M3 remains unqualified.** The one authorized attempt ran from clean source
`2cfaa6cb007e2cb4c97d755774a930fdd5e96ed8` with the same ETHUSDT strategy
limits. The fresh preview passed economics and approved one maker BUY of
0.01050000 ETH at 1,427.29000000 USDT for 14.986545 USDT. The preview clock
was placement-ready at a 21.5 ms corrected residual and 462 ms combined
uncertainty. The application confirmed the exact preview digest.

The durable quote used by the START process was recorded at 22:35:41.422 CET.
The operator START transition applied at 22:35:46.453 CET. The quote was
already 5.031 seconds old at that boundary, 31 ms over the unchanged
five-second limit. The subsequent safety evaluation refused
`active_bbo_generation, active_bbo_bid, active_bbo_observed_at` because the
durable accounting snapshot withheld the stale mark. The first STOP interlock
latched at 22:35:46.719 CET, 0.266 seconds after START applied. The durable
budget and outbox show zero placement intents, transmissions, bindings,
reservations and executions. The restart checkpoint was never reached.

The original STOP command reached authenticated recovery but exited when the
CLI required plan authorization even though admission had failed. The revised
STOP path can complete authenticated account reconciliation without creating
an adapter when the checked journal has no plan authorization, order command,
or unresolved state. Using that path on the same refused run, final STOP
reported account reconciliation ready, zero managed open orders, zero
unresolved bindings or commands, and zero order actions.

The admission correction checks readiness again after durable operator
confirmation and before setting the final decision timestamp. If recent
startup work consumed the remaining time on the quote, account or strategy
sample, it re-observes evidence through the existing startup pipeline and
original deadline. It retains the five-second quote limit and exact
preview-bound order terms. A stale quote at the final safety boundary now
reports the evidence age, limit and observation identity. The timing
correction has recorded verification. This attempt supplied no fresh external
accepted order or restart evidence, so the one-hour phase remains gated.

The new run artifacts use the stem
`m3-eth-15-150-20261210-external-identity-recovery`. Its preview JSON
SHA-256 is `19c45f9bbfe59d491dad420493a16a3be6f97e300b6a7a60a6098f57dfdc43f7`.
The original refused journal is retained as a read-only
`.before-final-stop.sqlite3`, SHA-256
`712ce69a13050abf84c0d8b8b22d2afbac082618a1d7cc3b595ea28c3ba1a646`.
The standard `.stop-reconciled.json` report SHA-256 is
`6e418c0b7ea99b4641e3d517c587e553f12de7d44c0db9ec6ca5d36898365fdb`.

## External M3 qualification on 2026-12-10

**M3 passed on attempt 3.** Two earlier attempts ended before any
placement intent or reservation. Attempt 1 rejected a depth frame that
the REST snapshot already covered. The corrected bridge skips such frames
and still enforces freshness on frames it actually uses. Attempt 2
refused an incomplete Kline window. A controlled minute-rollover fixture
reproduced the shortage when two of the bounded results were newer than
the pre-request time cutoff. The startup and recovery requests now use
a fresh server-time sample and allow one additional result before filtering.
The dispatch path also rechecks the common quote immediately before releasing
a strategy placement and waits for a new quote if the five-second mark expired.

On attempt 3 the Testnet acknowledged one ETHUSDT maker BUY at
1,425.35 USDT for 0.0105 ETH, 14.966175 USDT notional, with native order ID
`2007244`. START applied at 23:11:49.025 CET. Explicit continuation at
23:12:17.635 CET reused the existing binding, plan and active deadline.
STOP at 23:16:49.082 CET canceled the order. Reconciliation recorded zero
open orders, unresolved commands, reservations, fills and commissions,
with 150 USDT free in the managed allocation. The independent journal
integrity check returned `ok`. This session empirically qualified
placement, restart and cancellation. The filled lifecycle remains supported
by recorded evidence.

The three local artifact sets use the stem
`m3-eth-15-150-20261210-qualification-147217b-attemptN`. The final external
M3 evidence is in attempt 3's `.start.json` and `.restart.json` and its
isolated journal.

## Extended strategy duration and monitoring

The 3,600-second profile uses one confirmed START and its durable active
deadline. The runner also enforces a monotonic deadline for the remaining
active time. The 21,600-, 86,400- and 259,200-second profiles are exercised
offline. The readiness deadline remains 300 seconds, and all placement,
capital, freshness and reconciliation limits still apply.

The extended observer writes atomic snapshots at five-minute intervals
and at the terminal boundary. It reports market, strategy, execution,
accounting and process observations. Periodic account and Kline REST
collections have at most one outstanding request each. Their results
pass through the runtime's existing evidence validation and durable
ingress. Standard STOP supplies final authenticated reconciliation
independently of monitoring output.

The one-hour runtime at `51dcb89` exposed an integration defect in the
observer. It read `event_time` on the Binance envelope instead of its
canonical closed-Kline event. The resulting `AttributeError` prevented
native interval snapshots. The active loop continued applying the existing
safety checks. Read-only journal and process samplers captured supplemental
five-minute evidence while it ran.

A recorded application regression reproduced the missed snapshot. The
observer now uses the canonical timestamp and generation for the closed-Kline
check, as the readiness diagnostic does. An observer exception produces an
explicit `monitor_sample_failed` sample and preserves the snapshot schedule.
The CLI also selects an evidence path beside the journal by default on
extended START and restart, keeping ongoing evidence collection active when
the operator omits a custom monitor path. The correction passed the recorded
interval and failure-path checks. It awaits external observation.

## One-hour external outcome on 2026-12-10 and 2026-12-11

**The continuous order lifecycle completed. Endurance readiness remains
unqualified.** The single authorized ETHUSDT strategy run used revision
`51dcb898a88ab5c8ae651d5ec7ba2b2ffbfc958c` and an isolated Binance Spot
Testnet journal. It applied START at 23:35:29.736 CET and reached its
3,600-second deadline at 00:35:29.736 CET. The runner reported
`active_window_expired`. The monitor reached its terminal boundary after
3,599.938 monotonic seconds. Standard STOP latched at 00:35:29.995 CET and
the final authenticated account snapshot was observed at 00:35:35.776 CET.
The CLI returned exit 0.

| Execution and accounting | External M3 | Continuous hour |
|---|---:|---:|
| Binance maker BUY | `2007244` | `2010269` |
| Size (ETH) | 0.0105 | 0.0105 |
| Limit price (USDT/ETH) | 1,425.35 | 1,425.69 |
| Submitted notional (USDT) | 14.966175 | 14.969745 |
| Placement intents / accepted placements | 1 / 1 | 1 / 1 |
| Controlled restarts | 1 | 0 |
| Confirmed cancels | 1 | 1 |
| Executions / completed grid cycles | 0 / 0 | 0 / 0 |
| Final free quote / reserved quote (USDT) | 150 / 0 | 150 / 0 |

The hour's placement outcome was `RESOLVED_ACCEPTED` through authenticated
order evidence. One standard cancel was `CONFIRMED_ACCEPTED`. The final
binding is `CANCELED`, had no reconciliation requirement, and retained the
same native order ID. There were zero executed base and quote quantities,
zero commissions, zero realized cycle result and zero marked allocation
change. With zero base holdings, placing and later releasing the quote
reservation left the managed allocation at 150 USDT including reserved
quote. No execution average applies. Final reconciliation found zero open
managed orders, unresolved commands, unresolved bindings and unmanaged
balance deltas. The independent journal check returned `ok`, with 2,997
journal entries, zero pending ingress, the STOP interlock latched and
accounting invariants passing.

### Recoverable readiness and strategy evidence

The native observer ended with `AttributeError` and produced one terminal
failure sample. The hour therefore has no complete technical-readiness
score or comparable result against the earlier 99.70% read-only diagnostic.
Its native percentage is a rendering of missing samples and is unusable as a
readiness score. Supplemental read-only journal sampling began at 591.753 s,
then wrote evidence at five-minute boundaries. Post-run reconstruction from
durable commit and source timestamps covers the full window, including the
first two intervals.

| Reconstructed condition | Available | Unavailable | Longest uninterrupted available |
|---|---:|---:|---:|
| Durable quote freshness | 98.2152% | 64.253 s | 300.626 s |
| Durable account snapshot receipt age | 99.6373% | 13.057 s | 553.037 s |
| Both of the above | 97.9967% | 72.118 s | 185.142 s |

The union consists of 59.061 s of quote expiry alone, 7.865 s of account
receipt expiry alone, and 5.192 s of overlap. The journal reconstructed
78 quote and 19 account-age interruptions. The largest quote gap was
8.013 s, from 00:28:26.229 to 00:28:34.242 CET. An account receipt gap of
3.809 s fell inside it. The last ten minutes contributed 36.071 s of quote
unavailability. These measurements cover the persisted two-input subset.
Full readiness, independent feed continuity and the cause of the late
degradation require the missing active clock, transport and processing
telemetry.

The active public generation remained the one reconciled at START in the
durable journal. There were 976 committed WebSocket BBOs and 814 committed
REST-depth quotes. REST supplied 45.47% of the committed quote observations.
The p50/p95 receive-to-commit delay was 0.859/3.297 s for WebSocket BBOs
and 0.125/0.672 s for selected REST-depth quotes. The longest gap between
committed WebSocket quote receipts was 30.218 s. The hour recorded 1,117
full account snapshot commits and 60 closed WebSocket Klines plus two
overlapping REST Kline commits. WebSocket Kline cadence was p50 59.983 s,
p95 60.865 s and max 61.043 s. Close-to-commit delay was p50 0.561 s,
p95 2.175 s and max 3.316 s. These counts describe committed observations.
Total REST requests, used-weight headroom and the full-stream continuity
series were unavailable.

The exact preview passed in `RANGE_NORMAL` with
`qualified_sideways_range`. Deterministic replay of the retained policy
and 60 unique closed Klines found 53 with the previewed eligible state.
The seven expected refusals were three unconfirmed classifications, three
confirmed downtrends and one confirmed uptrend. Their canonical refusal
codes were `CLASSIFICATION_UNCONFIRMED` (three) and
`STRATEGY_ELIGIBILITY_CHANGED` (four). Replay measures what the
classification evaluator would have reported at the Kline commits. The
live authorized order remained the only placement, and no new strategy
eligibility or execution authority was inferred from the replay.

### Clock and resources

| Clock evidence, ms unless noted | Preview | Terminal |
|---|---:|---:|
| Raw local deviation | −384.362 | −523.121 |
| Corrected residual | −36.5 | −17 |
| Calibration / validation RTT | 391 / 516 | 438 / 406 |
| Calibration / combined validation uncertainty | 243 / 501 | 250 / 453 |
| Effective bound observed | 537.5 | 470 |
| Calibration / validation age (s) | 24.500 / 1.031 | 53.187 / 52.781 |

Both observations were placement-ready under the 800 ms effective and
500 ms measured residual limits. The hour-wide clock distribution was
unavailable. The 591 process samples span active seconds 625.169 through
3,599.221. Mean CPU over that sampled interval was 57.04% of one core.
Windows reported a peak working set of 297,914,368 bytes (284.1 MiB) and
29–33 sampled threads. SQLite grew from 65,527,808 bytes at 591.753 s to
379,654,144 bytes after STOP (362.1 MiB). Sampled WAL size was zero.

### Verification and next qualification

Focused checks covered all four extended profiles offline, rejection of
unsupported and smoke durations, the legacy and extended deadlines,
restart with fresh evidence after the original readiness window, and
recorded monitor capture and error snapshots. The corrected monitor is
committed at `4365000`. The external run used the preceding source.

Before a separately authorized six-hour run, verify the corrected native
monitor across the full window, including the clock distributions, REST
request-weight headroom and independent WebSocket continuity. Investigate
the observed late-session quote and account gaps with those signals and
check disk capacity against the measured journal growth. The six-hour,
24-hour and 72-hour profiles have only offline verification.

The preserved artifacts use the stem
`ethusdt-15-150-ticket164-continuous-hour-20261210` in the canonical
checkout's `.studio/testnet`. Key artifact SHA-256 digests are recorded
below for reproducibility.

| Artifact suffix | SHA-256 |
|---|---|
| `.preview.json` | `c1e1d8282927c38573cb1eac62c577c8b53b49721653dd812ce8996b52ef5a3b` |
| `.stop-final.json` | `db5096ad3f9e52053b50b13b395e1f834793e2a3c54fc112f7581e75b6485a9b` |
| `.monitor.json` | `004b7d1d9317df53bf1d71cab94649b870d9e06f6181f875940aa6d05620c33b` |
| `.durable-analysis.json` | `2049d623fadb92b3d46410b97b0e6537de99c98381cbc6179431576ba2ccea03` |
| `.strategy-replay.json` | `32d54d347f9921c151b8f288d6de4087d32c35c46465107de466ed2be68aa72a` |
