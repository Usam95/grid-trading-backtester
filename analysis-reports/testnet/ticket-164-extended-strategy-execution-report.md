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
