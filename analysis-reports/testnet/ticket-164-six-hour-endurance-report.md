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

## Live campaign with an authenticated BUY fill on December 11, 2026

The public Testnet quote at 09:46:38.540 CET was 1,447.71 bid and
1,447.72 ask against a 1,447.52 last completed close. This public sample
timed the normal application preview. It did not supply the canonical
gate's execution evidence. The approved `five-250` profile and limits
from the previous campaign were used. The pinned source was
`48f7d3d8cc689499b5f2c189372ac46ed9617c4e`, configuration
`sha256:fcbada870df9579f0b348a7c1cc6d684974543494799d61ba3ad10e0f1a03dc7`,
preview digest
`sha256:7e2ee0652a4005461a04a20524e776960398e29bb02f0862a53d37181ce1dccb`,
and run ID
`sha256:b6e37a9e2306dc1e1dea344d78e2b322ff9a6321be8a78faed93f90e8aade38c`.

START applied at 09:47:23.038500 CET. The original first-hour checkpoint
was due at 10:47:23.038500 CET and the six-hour deadline at
15:47:23.038500 CET. The terminal monitor recorded **2,079.125 seconds**
elapsed with 1,352 samples, six five-minute reports, and no monitor
exception. Its ready, known unavailable, and unknown observed durations
were 1,536.6175, 25.845, and 516.6625 seconds respectively. The longest
observed uninterrupted ready interval was 15.062 seconds. The remaining
19,520.875 seconds of the configured window were unobserved, so no
readiness percentage or 99% decision was produced. The first-hour
checkpoint was never reached.

The monitor already measured 249.1785 seconds of unknown coverage at
the 30-minute boundary, before the host network interruption. Across
the observed portion all unknown intervals carried
`monitor_coverage_expired`. This indicates that a subsequent sample
arrived after the preceding sample's defensible evidence lifetime.
The observer caps that lifetime at 1.25 seconds and can shorten it to
the remaining quote, account, Kline or clock freshness. Known
unavailability comprised 24.282 seconds of unavailable executable
quote, 1.25 seconds of stale account snapshot, and 0.313 seconds awaiting
initial monitored dispatch. Through the last five-minute network
report, book ticker interarrival p95 was 16.313 seconds, raw queue
residence max was 31 ms, handoff residence p95 was 2.750 seconds, and
REST fallback recorded 430 accepted and 57 superseded or expired
observations. These counters and interval labels locate the coverage
problem without identifying the cause of each individual sample gap.

### Interruption and STOP

Windows Kernel-Power recorded Modern Standby network disconnection at
10:17:40.9451515 CET and exit from Modern Standby at
10:22:00.4933586 CET. The disconnect-to-exit interval was 259.5482071
seconds. The monitor recorded a 266.562-second gap between elapsed
1,812.563 and 2,079.125 seconds. Both public and private continuity
were lost. Clock calibration reached 308.375 seconds of age against
its 90-second limit. The durable stop reason was
`testnet_private_stream_gap_requires_reconciliation:testnet_private_stream_interrupted`.
The runner raised `active Testnet account snapshot does not reconcile
with the allocation journal` while applying the active account refresh.
The power events and simultaneous evidence gap identify the host
interruption. The exception itself does not identify which account
assertion failed. Subsequent authenticated recovery reconciled the
account and found zero unmanaged balance changes.

The first durable STOP applied at 10:22:02.370500 CET. The venue
canceled the outstanding BUY and paired SELL by 10:22:03.622 CET.
Authenticated REST overlap completed at 10:22:25.021 CET, with zero
open managed orders, unresolved commands, unresolved order bindings,
and locked ETH or USDT. The active loop recorded zero accepted snapshot
markers, so this run supplies no external evidence of that specific
record route. The previous 3.312-second run remains separately
unscored.

### Authenticated fills and terminal allocation

| Native order | Client order ID | Exact terms | Result |
|---|---|---|---|
| `2103654` | `glddd74715ebd4c517defa3183c312ca93` | BUY 0.0103 ETH at 1,447.06 USDT | Filled once, trade `156359` |
| `2103657` | `glbe6ec824e0444ec56b678b3a27731055` | BUY 0.0106 ETH at 1,411.33 USDT | Canceled unfilled |
| `2103748` | `gl516771392f97cf7ccd0e19b82ddb6724` | Paired SELL 0.0103 ETH at 1,465.28 USDT | Canceled unfilled |

The filled BUY had venue NEW time 09:47:23.656 CET and venue fill time
09:47:46.333 CET, 22.677 seconds apart. The private WebSocket reported
the fill at 09:47:46.538500 CET, and the journal admitted the inventory-backed
paired SELL consequence at 09:47:49.163500 CET. Binance reported
commission of 0.00000000 ETH on the trade. There were three placement
intents with one placement dispatch each, two cancellation dispatches,
44.9572 USDT submitted notional and 57 unused placement slots. There
were zero partial fills, SELL fills or completed cycles.

Independent journal integrity and allocation checks passed. Terminal
managed balances were 135.095282 USDT available and 0.0103 ETH in
inventory with 14.904718 USDT cost basis, zero reservations, and zero
realized cycle result. The inventory and unfilled SELL obligation
remain attributable to the original lot. No liquidation was attempted.
The last stored bid of 1,445.57 USDT preceded standby and cannot serve
as a fresh terminal mark. Authenticated account reconciliation verified
both relevant native balances had zero locked quantity.

The artifact stem is `ethusdt-fill-observation-6h-20261211-completion-01`
under the canonical checkout's local `.studio/testnet`. It includes
configuration, public timing probe, preview, monitor startup/intervals/
terminal, redacted host continuity evidence, authenticated STOP and
the isolated SQLite journal. The authorized campaign ended at terminal
STOP. External BUY and paired SELL admission have evidence. External
SELL execution, completed cycle coverage and six-hour qualification
remain pending.

| Suffix | SHA-256 |
|---|---|
| `.preview.json` | `4d0698e9a7ce70f9a372320126e399c594655aab1a5cd88fa89cf0d36b8b74bd` |
| `.monitor.json` | `90c1d90306de988a125c11f5a22686b9449de7d3c8ad3d7311f664b3b045ec46` |
| `.host-continuity.json` | `8bc3255698fe161be6bb52c2d1347f75fb45c98ba133a95ac5fc37cae169fb66` |
| `.stop-recovery.json` | `a8723447caca844ed9b1e30896dd05e917f20989a8dfd7511fc6efefc32cdcb9` |

## Readiness evidence and retained-lot diagnosis

The continuation worktree was clean at `00b3814`. Local `main` was
`24ba809674620dcd036a10a0d047f49fc56c54d1`. Its merge contains the
launched revision `48f7d3d8cc689499b5f2c189372ac46ed9617c4e`. The
execution report at `00b3814` is a descendant on the feature branch.
The merge carries separate import and test-stub cleanup. The effective
run was `ethusdt-fill-observation-6h` / `five-250` with 150 USDT quote,
zero initial ETH, 15 USDT principal, 5 USDT fee headroom, a 160 USDT
managed-capital limit, 25 USDT per order, four open orders and 60
placement intents. Local process inspection found no competing Testnet
application writer. The diagnostic work used the feature worktree and
the original database in query-only mode.

### Accounting and the next allocation

The original fill at posting position 4 debited 14.904718 USDT from
reserved quote and credited 0.0103 ETH to inventory, giving an exact
price of 1,447.06 USDT per ETH. Its authenticated commission was
0.00000000 ETH. Posting position 5 reserved that lot for its paired
SELL. Positions 6 and 7 released the second BUY's 14.960098 USDT
reservation and the SELL's 0.0103 ETH reservation after the venue
canceled both orders. The BUY fill is trade `156359` against order
`2103654`. The two canceled orders were `2103657` and `2103748`.
The original run, client and native order identities, timestamps and
the STOP sequence remain in the journal and the preceding report.

The redacted BASE reference at
`gridlab/tests/fixtures/ticket164_retained_lot_replay.json` reproduces all
seven posting batches in an isolated allocation journal. A second
copy replays them from an empty journal and verifies the same
projection. It preserves 135.095282 USDT available, the original
0.0103 ETH lot with 14.904718 USDT acquisition basis, zero reservations,
zero sold quantity, no completed cycles and zero realized cycle result.
Authenticated STOP independently establishes zero open orders or
unknown outcomes. The last durable bid of 1,445.57 USDT at
09:17:33.479500 UTC was stale at terminal STOP. Closing equity is
incomplete under the executable best-bid valuation policy.

The normal fresh preview checks configured allocations against whole
account free balances and requires complete account overlap with no open
orders. The recorded preview test exercises nonzero account base
holdings with an explicit zero-base allocation and verifies that the
new run receives zero base inventory. Exclusive ownership of quote
assets across independent journals requires separate evidence. The
named profile refuses both a 135.095282 USDT quote envelope and a
nonzero opening base allocation. The proposed disposition for review
is to keep **135.095282 USDT and the 0.0103 ETH lot** in the stopped
allocation with its original cost and paired obligation. A new named
run would require **150 USDT of separately identified, unencumbered
quote and zero ETH** under a distinct allocation. The retained lot
must remain excluded from its funding evidence. This proposal assigns
no inventory or funds and authorizes no new run.

### Disjoint scoring ledger

The authoritative coordinate is elapsed monotonic time from durable
START at **08:47:23.038500 UTC**. The first-hour and six-hour boundaries
were 09:47:23.038500 and 14:47:23.038500 UTC. Startup before START was
outside the score. The initial 0.313 seconds inside the window carried
both `awaiting_initial_monitored_dispatch` and missing initial monitor
evidence. The scoring precedence counts that interval once as known
refused and preserves both labels. The runner requested a sample every
1.000 second. The evidence hold was capped at 1.250 seconds and could
end earlier at the executable quote, account, strategy input, Kline close
or clock deadline. Those source limits were five seconds for quote and
account, 15 seconds for strategy input receipt, 75 seconds for Kline
close and 90 seconds for clock sample age. Clock quality separately
applied the 800 ms effective rule and measured residual and RTT checks.

| Elapsed phase | Known ready (s) | Known refused (s) | Unknown (s) | Total (s) |
|---|---:|---:|---:|---:|
| 0–1,800 | 1,524.976500 | 25.845000 | 249.178500 | 1,800.000000 |
| 1,800–1,812.563 | 11.641000 | 0.000000 | 0.922000 | 12.563000 |
| 1,812.563–2,079.125 | 0.000000 | 0.000000 | 266.562000 | 266.562000 |
| **Observed total** | **1,536.617500** | **25.845000** | **516.662500** | **2,079.125000** |

The derived `ticket-164-completion-01-forensics.readiness-intervals.json`
contains 1,211 consecutive intervals and references to original journal
commit times, source receipts and sequence positions. It retains the six
original cumulative snapshots and cross-checks each prefix at its cutoff.
Only the disjoint terminal intervals contribute to the total. The
19,520.875 seconds after terminal cutoff are outside the observed
partition and remain unobserved against the original six-hour budget.
The stated 249.178500 seconds are unique unknown duration in the first
1,800 seconds. Reading each original cumulative summary twice produced
a byte-identical disjoint ledger.

The first 30 minutes had **86.15675% evidence coverage**. If all later
time had been covered, the first-hour and six-hour coverage ceilings
would still have been 93.078375% and 98.846396%. The corresponding 99%
readiness budgets are 36 and 216 seconds. These ceilings express the
maximum possible coverage with no further losses. The contract returns null if the window
contains any unknown duration. The attempt remains unscored.

| Source in the first 1,800 s | Durable observations | Union within receipt-age limits (s) |
|---|---:|---:|
| Executable quote via WebSocket | 461 | 718.874000 |
| Executable quote via REST | 428 | 1,507.742500 |
| Executable quote via either route | 889 | 1,775.152500 |
| Full account snapshot receipts | 573 | 1,798.167500 |
| Durably admitted closed Klines | 30 | 449.727000 |
| Authenticated private execution or order events | 4 | Not identifiable from receipt frequency |
| Calibrated clock and validation | Sparse monitor snapshots | No continuous historical series |

These are source-specific journal receipt-age windows, starting at
durable processing time. They establish neither that the monitor
selected the receipt nor that the full safety contract was healthy.
Unchanged Kline windows could be re-observed through validated REST
overlap without a new durable closed-bar entry. A quiet private socket
can also be healthy without producing an order or execution event.
The interval file retains the source details that were available and
marks the rest as unreconstructible. Journal and host joins use a
nominal START UTC anchor. The terminal monitor's recorded wall time is
355.417 ms earlier than that projection, so subsecond receipt joins
are approximate. The classification and duration arithmetic uses
original elapsed microseconds independently of the UTC mapping.

### Failure attribution and correction

All unknown intervals in the observed partition carry
`monitor_coverage_expired`. No intervals were discarded and no write
failures were reported. The expiry label records a sample arriving
after the previous sample's support ended. It cannot alone identify
an absent source receipt, a slow sample, or elapsed time while the
runner was busy. The first 30-minute report contains 1,343 samples,
about 0.746 per second. At the full 1.250-second hold, those samples
could cover at most 1,678.750 seconds, plus the 0.313-second known
startup refusal. Thus at least 120.937 seconds of coverage loss in
that prefix follow from the observed sample count and hold limit,
even before considering earlier individual source expiry. On the
nominal UTC join, 236.980 seconds of unknown intervals overlapped
both durable quote and account receipt-age windows. The saved
network summaries show handoff pressure and sparse book ticker
updates. Per-gap runner wait, clock refresh, database operation and
document write timings are unavailable in the saved summaries.

The final gap is distinguishable. Windows logged idle-timeout entry
into Modern Standby at 09:13:32.5169253 UTC. The 25-minute cutoff had
already accumulated 198.220000 seconds of unknown coverage before
that entry. The durable journal stopped at 09:17:34.979500 UTC and
Windows recorded Modern Standby network disconnection at
09:17:40.9451515 UTC, followed by standby exit at
09:22:00.4933586 UTC. The runtime observed private continuity loss
and latched STOP when processing resumed. The private-gap closure
uses the last received private event as its recorded generation end.
Windows records the subsequent system interruption independently.
The exception raised during account overlap gives no finer
subcondition. The later authenticated overlap passed and reconciled
both canceled orders and the retained lot.

The controlled observer exposed a distinct timing defect. Evidence
with 125 ms of remaining life at observation could be credited for
another 125 ms after the observer spent 250 ms computing facts. The
test reproduced 1.375 seconds ready against the independently expected
1.250. Commit `70d938c` consumes elapsed observation time from the
remaining lifetime before crediting it. It also retains bounded gap
diagnostics with sample timing, source deadlines and receipt provenance,
allocation processing position, runner/clock/refresh/dispatch durations
and snapshot write time. Coverage fills only through observed support.
The historical attempt remains unscored. The causal mix of the
earlier gaps requires new observations with this instrumentation.

The focused selection passed **36 tests and three subtests**. It covers
startup before the first downsampled bucket, a quiet recorded observer,
overlapping refusal and missing evidence, the five-minute boundary and
cumulative cutoff reuse, delayed callbacks and slow snapshot writes,
missing terminal coverage, exactly 36 seconds versus 36.001 seconds,
private continuity loss followed by the normal STOP interlock, late
execution reconciliation and the retained-lot replay. The controlled
private-stream callback reproduces the 266.562-second gap without
external orders. The controlled cases exercise local behavior with
recorded I/O and clocks. External endurance qualification remains pending.

### Windows power scope

The host supports disconnected Modern Standby (S0) and hibernation.
The balanced plan reports an AC automatic sleep timeout of 0 seconds
and a battery timeout of 600 seconds. No plan settings were changed.
Kernel-Power event 105 confirmed AC connection at 09:37:14.3981796 UTC.
Windows accepted a process-scoped `PowerRequestSystemRequired` for the
rehearsal at 09:38:58.556019 UTC. The wrapper sampled AC status once per
second and used the actual active observer and monitor with recorded
healthy facts. It had no exchange connection or order transport.

`powercfg /requests` and `powercfg /sleepstudy` returned a Windows
permissions error. The API result, the Windows System event log and
the wall-clock monitor provide separate evidence. Microsoft documents
that a system-required request protects against inactivity and that
user-initiated sleep can end it. For an unattended local run, use AC
power and leave the lid open, hold the request only for the run, and
keep the continuity STOP interlock enabled.
[Windows power requests](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-powersetrequest)
[Windows power diagnostics](https://learn.microsoft.com/en-us/windows-hardware/design/device-experiences/powercfg-command-line-options)

The rehearsal completed at 10:13:58.571088 UTC after **2,100.015
monotonic seconds** and 2,100.015069 UTC seconds. AC stayed online.
The monitor wrote seven five-minute reports plus the terminal report
with 2,092 samples, zero unknown seconds and no write failures.
The longest host loop delay was 0.125 seconds, and the request cleared
and its handle closed successfully. Windows logged idle-timeout
Modern Standby entry at 09:48:11.8743943 UTC. The monitor continued
through that event and through the prior failure point. The System
event extract shows no network-disconnect event in the rehearsal
window. This wall-clock test covers the host and observer with
recorded healthy facts. The final refinement to cumulative snapshot
write timing was verified by the controlled slow-write test. Live
feed and durable-writer timing remain outside the wall rehearsal.

The ledger in the canonical checkout's local `.studio/testnet` has
SHA-256 `b277f5678ff4fbf075b831cfd8e75b72a14dbcdde8f1474816bd0e2879238a4f`.
The machine-readable host rehearsal uses stem
`ticket-164-host-rehearsal-20261211T093851` in the same directory.

| Suffix | SHA-256 |
|---|---|
| `.host.json` | `d89c966fc96c58ab7ef0dded58557170d491170258f6cc1a9b2796b3bb95a417` |
| `.monitor.json` | `0c7d9d19d2de9d5fa993ab4c3fc96d0bf7d9fc4f320140623da2934c42ff8651` |
| `.windows-power-events.json` | `b3ab880457dade07d0c2bd8bcfad46368803064e4ef4d39a0202b0b0deabfd55` |

### Handoff decision

A new order-enabled qualification is premature. The AC result
addresses the observed host interruption risk. The historical
pre-standby coverage loss still exceeds the six-hour readiness budget.
A bounded, order-disabled observation with representative market,
account and runner timing should establish which evidence lifetimes,
consumer waits or snapshot writes drive the remaining gaps, and verify
complete coverage and 99% at the unchanged first-hour boundary. An
eventual six-hour campaign would need its own fresh window, explicit
allocation evidence that preserves the stopped lot, and the same STOP
and reconciliation rules. A completed authenticated paired SELL cycle
also remains unobserved.

The integration owner can take `00b3814` for the original run record,
`70d938c` for the monitor and replay changes, and this report/brief
update. The feature delta is separate from the local main merge and
the multi-symbol work.

## Real-feed order-disabled observation on December 11, 2026

The authorized 60-minute window ran from `ce1736f42e60244578287d839367a3ebda4c836a`
with run identity
`sha256:0141019fe69ebfeacfe4c13d220c98f484e40e2ff621e6902b5a070efa50e2a2`
and configuration
`sha256:c4b6637e1f5d5aa0d851603acea816ff4a0b4477024da031dead1de480f5680e`.
The first shell wrapper stopped at its output filter before producing
an observation journal or monitor. The corrected wrapper opened the
sole real-feed window at **13:34:41.069 UTC** with an original deadline
of **14:34:41.069 UTC**. The production observer used authenticated REST,
the subscribed private WebSocket, public book ticker, depth and Kline
streams, the Testnet clock discipline, canonical strategy evaluation
and SQLite accounting/persistence. A fresh diagnostic identity held
a 150 USDT shadow projection with zero ETH. The shadow has no funding
authority. The REST transport denied mutations and redirects. The
private WebSocket permitted subscription only, and the runner had no
order adapter or operator command path.

### Duration, coverage and first-hour result

The application stopped on an unexpected Kline overlap exception
after **1,101.156 seconds**, with 966 monitor samples and three
five-minute reports. The terminal monitor's host wall stamp was
13:53:01.277709 UTC. All interval arithmetic uses elapsed monotonic
microseconds. Nominal UTC joins differ from that wall stamp by
947.291 ms at terminal. The observation continued even after the
qualification budget was exhausted. The Kline consistency exception
ended the original process, and the remaining **2,498.844 seconds**
were unobserved. The authorized window was used once.

| Cutoff (s) | Known ready (s) | Known refused (s) | Unknown within observed time (s) | Classified coverage |
|---:|---:|---:|---:|---:|
| 300 | 288.7625 | 2.1720 | 9.0655 | 96.9782% |
| 600 | 578.6260 | 2.1720 | 19.2020 | 96.7997% |
| 900 | 865.1250 | 7.5300 | 27.3450 | 96.9617% |
| 1,101.156 terminal | 1,051.6605 | 10.8730 | 38.6225 | **96.4925%** |

Coverage against the full requested 3,600 seconds was **29.5148%**.
The formal technical-readiness percentage is **unscored** because
the evidence contains unknown intervals and the window ended early.
Known-ready time was 95.5051% of observed elapsed time. The longest
observed ready stretch was 55.516 seconds. The 49.4955 refused or
unknown seconds had already exceeded the 36-second first-hour
budget. The ledger cross-checks each cumulative prefix against the
disjoint terminal intervals and retains all 102 unique measured gap
records. There were zero discarded intervals and no monitor or
snapshot write errors.

### Interruptions and source timing

| Elapsed from–to (s) | Duration (s) | Known refusal |
|---|---:|---|
| 242.547–244.719 | 2.172 | Executable quote unavailable |
| 782.875–783.906 | 1.031 | Executable quote unavailable |
| 844.125–845.187 | 1.062 | Executable quote unavailable |
| 893.094–896.359 | 3.265 | Executable quote unavailable |
| 907.859–908.906 | 1.047 | Clock validation RTT exceeded |
| 908.906–910.031 | 1.125 | Full account snapshot stale |
| 1,028.469–1,029.640 | 1.171 | Executable quote unavailable |

The sampled maximum quote age was 8.187 seconds against a five-second
limit. Quote age p50/p95 was 1.563/3.359 seconds. The account snapshot
age reached 5.2865 seconds against five, with p50/p95 1.640/3.015 seconds.
Kline observation age p50/p95/max was 5.110/10.125/12.7085 seconds
against 15. Closed-bar age stayed below 61.121 seconds against 75.
Clock validation RTT p50/p95/max was 406/468/2,657 ms against the
independent 1,000 ms RTT limit. Corrected residual p50/p95/max was
−2.5/43.5/1,110.5 ms, and validation uncertainty was 410/440/1,547 ms.
These are sample-weighted figures that can repeat a calibration or
validation result. The known clock refusal was recorded as
`clock_round_trip_exceeded`. The placement threshold and clock
policy used the unchanged 800 ms effective rule and independent
500 ms measured-residual check.

Unknown time included 0.094 seconds before the first sample and
38.5285 seconds after measured evidence expired. The largest unknown
gap was 904.203–907.859 seconds. Of its 3.656 seconds, 3.594 overlapped
the synchronous clock refresh and 0.062 overlapped fact collection,
as reconstructed from adjacent monotonic timing boundaries. The
subsequent known RTT and account failures are their own intervals.

| Timed work overlapping expired-monitor gaps | Duration (s) |
|---|---:|
| Synchronous clock refresh | 22.6570 |
| Account and Kline refresh consumption | 5.4080 |
| Facts collection during the next sample | 4.2680 |
| Public/private polling and runtime processing | 0.1720 |
| Other time before the next sample | 6.0235 |
| **Total after evidence expiry** | **38.5285** |

Eighteen gaps overlapped a clock refresh that replaced an evidence
identity. The elapsed work bound identifies synchronous renewal as
the largest observed cause of late coverage. The previous observation
expired at the monitor's 1.25-second hold in gaps totaling 29.754
seconds. The executable quote and account held shorter expiry
deadlines for 7.6815 and 1.0930 seconds respectively. These expiry
labels describe the same gaps as the timed-work table and should
not be added to it. In particular, quote expiry alone cannot
establish that the exchange stopped publishing. The stage totals
are nominal overlaps using adjacent timestamps. They leave the
unmeasured part unresolved.

Public WebSocket traffic reported 419 book ticker, 1,217 depth and
144 Kline frames across startup and observation. There were no
recorded public continuity events. Book ticker interarrival p95 was
12.093 seconds, consistent with the importance of REST fallback.
The bounded REST depth path accepted 208 quotes and discarded 40
as superseded or expired. Raw queue residence max was 32 ms.
Consumer handoff residence p50/p95/max was 93/610/7,905 ms with
12 frames at peak. These measurements place the larger delay after
the raw queue. They cannot establish exchange publication time
for every unavailable quote.

### Kline exception and recovery boundary

The end artifact records
`overlapping Testnet Kline source values conflict across generations`
from the background REST closed-candle continuity check. The same
check is used for ongoing refresh, so the wording does not imply
a WebSocket reconnect. The most recent persisted closed candle was
the 13:52:00 UTC ETHUSDT bar, WebSocket journal position 1009,
received at 13:53:00.603 UTC. The monitor recorded its classification
as `RANGE_NORMAL / qualified_sideways_range`. A later bounded REST
read matched all 25 persisted Kline observations that overlapped its
window. The failing REST payload was not persisted. Which OHLCV
field differed and whether the venue transiently published a
different value remain unresolved.

Local follow-up `375b220` records both receipt times and the disputed
fields. In order-disabled observation it quarantines the Kline
input, keeps independent sources running and waits for exact REST
agreement with both the disputed bar and the current window before
clearing the refusal. Order-enabled failures continue to raise.
The typed conflict and recovery, normal runner, STOP interlock and
monitor boundary passed **26 focused tests and three subtests**.
The correction has local verification. The original observation
ran from `ce1736f` and remains incomplete. The journal's private-gap
latch appeared after terminal capture during socket cleanup. The
terminal monitor had no active private-gap flag. The follow-up
distinguishes a deliberate diagnostic close from an interrupted
private stream. The clean-start private subscription received
zero authenticated event frames, which leaves fill delivery under
real activity unexercised. No active depth snapshot marker arrived.

### Performance and reconciliation

- The observer used 242.422 CPU seconds, with a 22.015% mean process
  CPU reading, peak RSS 172,810,240 bytes and 10–13 threads. The
  terminal SQLite database was 120,725,504 bytes with 1,010 ingressed
  and processed records. Storage growth was about 0.39 GB per hour
  on a straight-line extrapolation from this partial run.
- Runtime processing p95/max was 62/109 ms. Account and Kline refresh
  consumption p95/max was 219/391 ms. Monitor capture p95/max was
  125/203 ms. Synchronous clock refresh peaked at 3,891 ms. The
  journal's admitted-to-processing timestamp p95 was 203 ms for
  authenticated observations and 47 ms for book ticker. Transaction
  and fsync times were not measured separately.
- The signed reads included 363 account, 362 open-order and 361
  trade-history attempts. There were 248 depth attempts and 191
  server-time attempts. An account request and a server-time request
  recovered on retry. The highest reported one-minute request weight
  was 1,979. Hour-long rate headroom remains unverified.
- Twenty monitored strategy evaluations passed eligibility. There
  was no dispatch processing, placement acknowledgment, fill
  projection or paired SELL lifecycle. The isolated journal passed
  integrity and accounting checks with zero operator commands,
  outbox entries, placement intents, managed orders, trades or
  unresolved financial facts.
- The post-observation authenticated GETs found zero ETHUSDT open
  orders and identical free and locked quantities across 550 assets
  relative to both opening and last recorded account snapshots.
  The original stopped journal's SHA-256 stayed
  `c1cc9185fdd6251a1f2e1a1f4e4b00b08a99ba96fc2c32aa919fcff8144a0ee5`.
  The scoped Windows power request released and AC remained online.

### Policy and decision

| Condition | Order-enabled qualification | Order-disabled exploratory observation |
|---|---|---|
| Freshness, clock, account or strategy gate temporarily refuses | Block the affected admission immediately under existing safety rules. Use the existing recovery path. | Record the refusal and observe independent sources. |
| Private continuity or managed-account integrity fails, outcome is uncertain, or an operator/deadline ends the run | Apply the appropriate durable interlock and reconcile. An operator/deadline STOP cancels only managed orders through the supported path. | Keep command authority absent. Preserve the incident and continue safe reads only while they are possible. |
| Readiness below 99%, missing evidence, monitor error or failed checkpoint | Invalidate qualification and keep the existing six-hour checkpoint/STOP semantics. | Preserve the failure and continue the fixed diagnostic window while working measurements are possible. |
| Unproven Kline agreement | Refuse that strategy evidence and keep the existing action failure. | Quarantine strategy input with exact evidence. Continue independent collection while retrying the original overlap. |

**NO-GO for order-enabled six-hour qualification.** The next
order-disabled window can use the separate observer to verify
continued evidence gathering after disagreement. The timing data
also justifies a narrow follow-up on clock renewal. Schedule and
perform the network work off the consumer's synchronous path,
retain valid prior clock evidence within its original expiry, and
publish new validation atomically. Confirmed violations or expiry
must still close placement readiness immediately. Verify this with
controlled clock/latency tests and the independent source gates.
Any future order-enabled exploratory policy would require a
separately approved profile and explicit proof that the mandatory
runtime controls and monitoring interlocks remain enforced. The
existing qualification definition remains the acceptance rule.

The [next campaign proposal](ticket-164-next-six-hour-configuration.json)
keeps `five-250`, 15 USDT principal, 150 USDT initial quote, zero
allocated ETH, 5 USDT fee headroom, 160 USDT managed capital,
25 USDT per order, four concurrent orders and 60 durable placements.
No proposed funding identity exists yet. The stopped allocation
retains **135.095282 USDT and 0.0103 ETH** at a **14.904718 USDT**
historical acquisition basis. Independently document an additional
unencumbered 150 USDT for the distinct new allocation before any
START. The real-feed observer's shadow projection and the stopped
allocation are excluded from that funding proof.

The original external test used `ce1736f` on the Ticket 164 feature
branch. Local `main` was `24ba809674620dcd036a10a0d047f49fc56c54d1`.
The branch includes the unintegrated observation and follow-up
changes. No merge or push was part of this assignment.

Evidence uses the `ticket-164-read-only-real-feed-20261211-02` stem
in the canonical checkout's local `.studio/testnet`.

| Artifact | SHA-256 |
|---|---|
| Terminal monitor | `2e87b66c9822366dfc19d365eb4b25e0b84d01982bc0ee5cf59d09f6e058c5cb` |
| Interruption ledger | `8f7679b0e5c12e2eff2b40e00d9f95301deb29e32721ac79c709a2a3fc70cb47` |
| Authenticated postcheck | `44600b61d378f4c9daf0d3eb1549cd175249bbace1a7411e6b923a6e16bee503` |
| Scoped power request | `3961b58ef5f523f1c7c09b4d190137960b2b9438e867b1808d4426d78ed1693a` |
