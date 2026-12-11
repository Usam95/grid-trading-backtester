# Ticket 164 post-hour review

## Evidence and source

Review started from clean `a272c06cb38df58f37fd96a807a3ebd4dc525889` on
`codex/ticket-164-binance-spot-testnet`. Only documentation changed between
`4365000` and that revision. See the [consolidated historical report](ticket-164-extended-strategy-execution-report.md).

M3 accepted native maker order `2007244`, preserved its original binding
and 300-second deadline across explicit restart, and canceled it unfilled
through standard STOP. The subsequent hour applied START at
2026-12-10 22:35:29.736 UTC. Its original deadline was 23:35:29.736 UTC,
STOP applied at 23:35:29.995 UTC, and the final authenticated account
observation was at 23:35:35.776 UTC. The STOP artifact and closed journal
both reconcile to 150 USDT free with zero reserved, open managed orders,
unresolved outcomes, fills, commissions or cycles.

The hour's launcher manifest pins source `51dcb898a88ab5c8ae651d5ec7ba2b2ffbfc958c`.
The contemporaneous launcher required a clean worktree at that revision.
The historical process emitted no per-module hash. Its terminal monitor
recorded `AttributeError` and one failure sample. The closed Kline
envelope lacked the direct timestamp read by that source. `4365000`
already corrected the field to the canonical Kline event; that correction
did not participate in the recorded hour.

The sanitized artifact stem is
`ethusdt-15-150-ticket164-continuous-hour-20261210` in the canonical
checkout's `.studio/testnet`. The two journal reviews used SQLite URI
`mode=ro`, a read transaction, existing state and committed rows. The
journal was in DELETE mode with no WAL sidecar and integrity check `ok`.
No artifact was rewritten.

## Exact original window

The durable reconstruction walks processed records in journal order and
uses the commit as the earliest durable publication boundary. For quotes it
keeps non-regressing received timestamps in the recorded active generation,
clips validity to the earliest of its event or receipt time plus five
seconds, and handles generation closures. For the account age component
it uses the full account snapshot's processed and received times.
The combined partition cuts at every quote/account expiry and recovery
and clips to the original 3,600 seconds. Re-running that reconstruction
from the raw retained timestamps reproduced 3,527.882 s both current,
59.061 s quote-only unavailable, 7.865 s account-age-only unavailable,
and 5.192 s both unavailable. The four totals sum to 3,600.000 s.
This proxy has no residual unknown time under its durable publication model.
The longest both-current interval was 185.142 s, and the 72.118 s union
exceeds a 36.000 s budget by 36.118 s.

The active runtime requires a current generation-matched executable quote
at placement dispatch and uses current quotes for managed capital where
base holdings are present. It keeps existing resting orders during quote
renewal. Fresh full-account reconciliation is needed for placement and
independently at STOP. Active background account overlap is scheduled
periodically; the dispatcher checks its age before releasing work. The
five-second requirements also apply during final START admission. A resting
order's continued presence does not itself prove continuous placement
readiness. The read-only diagnostic also checks its market generation,
Kline freshness and clock policy in its separate scored window. Its full
99.70% result is not directly comparable to this durable two-input proxy.
The hour-wide technical score remains unknown. **97.9967% is conditional
on the two reconstructed conditions being necessary over the same window.**

All rows below cover 300.000 s. Times are UTC on 2026-12-10. “First/last”
give the first gap start and last gap end. The final column counts committed
WS quote / REST quote / full account snapshots as evidence coverage. All
rows lack the native active clock and transport series. Supplemental
live journal sampling began at 591.753 s, so the first row and nearly all
the second rely fully on reconstruction.

| Start | Quote only (s) | Account only (s) | Both (s) | Both valid (s) | Longest gap (s) | First / last gap | Commits WS / REST / account |
|---|---:|---:|---:|---:|---:|---|---|
| 22:35:29.736 | 4.381 | 0 | 0 | 295.619 | 3.735 | 22:35:29.736 / 22:40:17.661 | 87 / 72 / 95 |
| 22:40:29.736 | 1.339 | 0.761 | 0 | 297.900 | 0.598 | 22:42:21.644 / 22:45:26.722 | 98 / 64 / 95 |
| 22:45:29.736 | 0.421 | 0 | 0 | 299.579 | 0.421 | 22:47:28.786 / 22:47:29.207 | 83 / 73 / 97 |
| 22:50:29.736 | 3.318 | 0.625 | 0.243 | 295.814 | 1.524 | 22:50:34.349 / 22:54:43.290 | 83 / 72 / 94 |
| 22:55:29.736 | 2.401 | 0.356 | 0 | 297.243 | 1.261 | 22:55:40.946 / 22:59:16.397 | 80 / 67 / 93 |
| 23:00:29.736 | 5.990 | 0 | 0 | 294.010 | 1.516 | 23:00:33.184 / 23:05:18.267 | 100 / 61 / 93 |
| 23:05:29.736 | 4.100 | 0.454 | 0.014 | 295.432 | 2.563 | 23:05:57.767 / 23:09:03.259 | 79 / 67 / 92 |
| 23:10:29.736 | 1.528 | 2.554 | 0 | 295.918 | 2.554 | 23:11:01.923 / 23:15:10.506 | 84 / 65 / 94 |
| 23:15:29.736 | 2.407 | 0.763 | 0 | 296.830 | 0.781 | 23:16:10.537 / 23:20:18.277 | 72 / 70 / 93 |
| 23:20:29.736 | 2.039 | 0 | 0 | 297.961 | 0.585 | 23:21:11.590 / 23:25:24.435 | 73 / 68 / 91 |
| 23:25:29.736 | 18.129 | 1.235 | 3.809 | 276.827 | 8.013 | 23:26:02.841 / 23:30:02.262 | 61 / 66 / 91 |
| 23:30:29.736 | 13.008 | 1.117 | 1.126 | 284.749 | 2.016 | 23:30:37.231 / 23:35:17.042 | 81 / 64 / 89 |

### Late interruptions

Measured proxy unavailability increased from 6.902 s in the first
quarter to 40.463 s in the last. The 8.013 s quote gap from
23:28:26.229 to 23:28:34.242 UTC exhausted the retained REST-depth quote;
a 3.809 s account-age gap overlapped it. Quote-only gaps also occurred at
23:29:35.539–23:29:37.840 and 23:30:37 onward. The 3.735 s startup
interval is a clipped durable quote validity gap. The journal cannot
establish that the active loop saw the same intrainterval state.

The retained BBOs distinguish receipt and commit. WS BBO has no separate
exchange event timestamp; REST depth quote event time is the request-bound
timestamp. Quote WS and REST receipt-to-commit p95 were 3.297 s and
0.672 s respectively. The longest interval between committed WS quote
receipts was 30.218 s. Those commit observations establish evidence
gaps; delayed persistence alone does not establish stale live input.
Historical request timing, rate-limit headers, receive queue, consumption
time, gate decisions and continuous monotonic clock observations are absent.

Periodic account overlap and Kline REST work already run in background
futures on approximately three- and ten-second schedules. The writer
still consumes and commits completed overlap on the main path, along with
public and private ingress, synchronous clock renewal and any fill-triggered
reconciliation. Scheduling is independent of whether the working order
remains unfilled. Main-thread contention, irregular quote publication and
overlap completing after its freshness window are plausible. The historical
evidence does not isolate a cause, prove REST failures or rate-limit
backoff, or tie the observed late gap to GL-07. The corrected monitor
records monotonic background scheduling/start/completion/consumption,
public processing and queue measurements, freshness, transport and clock
evidence for the next run.

## Resting order

The accepted `LIMIT_MAKER BUY` `2010269` was 0.0105 ETH at
1,425.69 USDT/ETH, with 14.969745 USDT submitted notional. Authenticated
acceptance was at 22:35:34.143 UTC, and the cancellation exchange update
was at 23:35:30.422 UTC (3,596.279 seconds resting). The run admitted
only the reviewed rung 0 intent with paired rung 1 at 1,461.80. Economics
also evaluated rung 1 BUY and rung 2 SELL, and listed two theoretical
initial BUYs. The exact preview authorized only the rung 0 placement.
The journal contains no second live intent whose suppression or gating
could be attributed to occupancy, capital, risk or another cause.

There were 1,789 retained BBOs during the resting interval and 62 ingressed
closed Kline records including REST overlap. The smallest retained best
bid was 1,438.59, with an ask of 1,438.74, at 23:00:47.762 UTC. The bid
remained 12.90 USDT, 1,290 ticks or 90.4825 bp above the limit, and none of
the sampled BBOs put the working order at the best bid. Continuous time
at the bid is unknown because the retained observations are sparse. No
observed candle low reached the limit. The first and last candles only
partially overlap the precise resting interval. The journal retained no
eligible-trade tape for this comparison. The authenticated order and trade
records prove a zero-fill cancellation. These market observations are
consistent with an unfilled resting order.

Canonical replay over 60 closed Klines reproduces 53 expected eligible
evaluations and seven expected refusals (three unconfirmed, three confirmed
downtrends and one confirmed uptrend). The failed monitor did not record
these live evaluations. Replay classification does not require placements.

## Confirmed defects and focused verification

| Finding | Baseline evidence | Correction and verification |
|---|---|---|
| GL-01 | A valid cycle completed but a 0.04000 terminal fragment at 104.00 failed a synthetic minimum of 5 when the intended SELL was 0.10414 base units. | Validate the full admitted SELL quantity. Retain trade-level and cumulative accounting checks. Recorded settlement covers full and split executions, exact balances and fees, duplicate settlement, replacement authorization, placement budget and STOP. A canonical decision control covers 0.010 ETH at 1,530 under a 10 USDT minimum with a terminal 0.001 ETH execution. |
| GL-04 | Both same-millisecond delivery orders stranded 9.9033600 USDT in the reproduced fixture. The +1 ms case passed. | Compatible terminal evidence takes precedence over working status. Account for distinct trade facts, and allow authenticated order-query evidence to settle a matching terminal fact even at identical exchange time. Later partial state cannot reopen a terminal binding. |
| GL-09 | Contradictory symbol or original quantity with matching 0/0 cumulative values released a 9.9993600 USDT reservation through actual durable ingress. | Retain contradiction and reconciliation requirement separately from cumulative equality. The reservation remains held until matching authoritative evidence supports settlement. A reconciled binding can support cleanup while the original safety STOP stays latched. |
| GL-07 | One account check at 64 or 128 posting batches decoded 65 or 129 objects including the projection tail, with five SELECTs. Single observed calls took 13.112 and 10.734 ms. | Direct primary-key lookup of immutable first funding decodes two objects for either size, still with five SELECTs. Single observed calls took 6.602 and 6.194 ms. Replay still decodes every batch at the explicit rebuild boundary. These timings are focused fixture results and cannot attribute the historical gaps. |
| Monitor | The old observer scored reasons without a separate unknown category. The prior timestamp defect had already been corrected. | The monitor partitions monotonic time, clips at evidence expiry and the configured deadline, captures startup/heartbeat/periodic/terminal results and records failure without treating missing coverage as healthy. The six-hour runner owns its first-hour go/no-go and standard STOP. |

The exact hour fixture supplies 36 s known unavailable and five seconds
unknown, leaving 3,559 s ready and no score. Complete clock coverage produces
3,564 s ready and exactly 99%. Adding 0.001 s of non-overlapping downtime
fails the gate. Retained duration, STOP and reconciliation fixtures separate
deadline qualification from execution and accounting outcomes.

The native verification used the canonical checkout's Python environment
from the feature worktree:

```powershell
& $python -m pytest gridlab/tests/test_ticket164_testnet_application.py gridlab/tests/test_ticket164_testnet_runtime.py gridlab/tests/test_ticket164_testnet_order_reconciliation.py gridlab/tests/test_ticket164_testnet_reconciliation_cost.py gridlab/tests/test_ticket164_testnet_active_monitor.py gridlab/tests/test_ticket164_testnet_transport.py gridlab/tests/test_ticket164_testnet_clock.py gridlab/tests/test_ticket164_testnet_bbo.py gridlab/tests/test_ticket164_extended_config.py gridlab/tests/test_ticket164_extended_duration_contract.py gridlab/tests/test_ticket117_order_decisions.py -o addopts= -q -p no:cacheprovider --tb=short
```

Result: 254 passed, one failed, three subtests passed and no skips. The
failure was `test_v1_order_decision_identity_remains_byte_stable`. A fresh
Git archive of the unmodified `a272c06` source produced the identical
v1 fingerprint mismatch when run with
`-k v1_order_decision_identity_remains_byte_stable`. The legacy fingerprint
expectation is outside this Testnet change. A separate run of
`test_ticket164_testnet_order_reconciliation.py` passed all seven tests
including the normalized-only metadata cases and authoritative cleanup.
The supporting identity-recovery, admission, readiness and public-market
selection passed 20 tests. Its identity-recovery fixture initially ran a
live-mark valuation when asserting a latched STOP. Switching those
assertions to the existing STOP snapshot removed the wall-clock dependency.
The focused identity-recovery rerun passed.

GL-02, GL-03, GL-05, GL-06 and GL-08 remain research/historical-engine work.
Affected historical output families include drawdown-dependent rankings.
This review did not rerun or requalify those results.

## Validation plan

The baseline one-hour validation plan uses one pinned corrected source,
a fresh isolated journal and the ETHUSDT 15/150 profile. The safety bounds
remain 160 USDT managed capital, 25 USDT per order, four open managed orders,
eight placement intents, 5 USDT fee headroom, zero initial ETH, 800 ms
effective clock bound, 500 ms measured residual and five-second quote age.
Require startup monitor evidence before dispatch, preserve periodic and
terminal reports, and run standard STOP plus authenticated reconciliation.
Report readiness, execution, fill coverage and accounting independently.
A zero-fill run can establish lifecycle stability while leaving external
fill accounting unobserved.

The later conditional authorization uses the same profile with an original
21,600-second limit and an enforced 3,600-second intermediate checkpoint.
It may continue past the checkpoint only with complete evidence, at least
99% measured readiness, current safety/account facts and sufficient disk
headroom. The full-session limit is 216 s unavailable. Any actual external
execution outcome belongs in the separate endurance report.
