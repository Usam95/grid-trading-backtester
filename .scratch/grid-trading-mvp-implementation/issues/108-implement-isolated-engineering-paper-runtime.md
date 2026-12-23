# 108 — Implement isolated ENGINEERING_PAPER runtime

**Type:** runtime / public market data / Paper execution / evidence isolation

**Blocked by:** None. Tickets 21, 25, 26, and 117 are resolved and present in
the current `main` history. Their contracts remain authoritative and are not
weakened by this ticket.

**Status:** resolved

## Answer

Closed by owner direction on 2026-12-23. Local main merged the isolated
Paper runtime follow-up at c41000ca. The owner accepted the remaining
30-minute endurance gap for closure. Ticket 181 can proceed.

The [27-minute run](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-aac36accbfb0d400.json)
recorded 1,653.828 active seconds, zero freshness pauses and verified
frozen recovery without replay. It exhausted the wire record budget.
The subsequent run on 4abfc571 was stopped by request after about 22
minutes. Neither certifies 1,800 uninterrupted seconds. The 3-second
freshness checks and exact-once accounting remain in force. This closes
implementation scope without granting operational or Azure approval.
Earlier open acceptance notes below record historical results.

## Concurrent Azure collection scope

Complete the existing single-symbol, 30-minute real-feed acceptance with verified frozen recovery and unchanged three-second freshness gates. Preserve the journal and capture any active, paused and excluded intervals. This unblocks 181. Multi-symbol operation belongs to 181 and collection belongs to 180.

## Merged implementation reconciliation — 2026-12-22

The Paper/Testnet integration is on main at `09944c24`. Engineering Paper
has a public-only, non-qualifying profile, a bounded BTCUSDT launcher,
canonical decisions, simulated orders and fills, exact accounting with
durable SQLite transactions, and frozen recovery. Eight focused modules
passed the prior audit, covering the launcher, local acceptance, exact
accounting, pending-fill recovery, transaction atomicity, canonical decisions,
and evidence authority. Testnet campaign results belong to a separate profile.

The remaining acceptance work is a complete 30-minute real-feed run on the
merged revision with durable simulated dispatch, accounting integrity and
frozen recovery. Earlier reports recorded feed continuity, freshness,
backpressure and activation failures before some of the merged fixes.
Verify parity where recent Testnet changes share canonical behavior with
Paper. Bounded retention (29) and non-blocking backup cadence (30) still
need evidence for continuous operation. Longer Linux/Azure operation and
formal qualification are outside this bounded shakedown.

### Real-feed shakedown attempt — 2026-12-22

Ran `python -B -m gridlab.runtime.paper_launch --confirm-start
--duration-seconds 1800` from a clean worktree pinned to
`09944c244316f8e12830c16a3a5b52cc3711f1a5`. Startup failed closed during
`public_safety_and_plan`: the measured Binance server time exceeded the
1.5-second clock-skew policy. No runtime activated or simulated orders were
dispatched. See [startup evidence](../../../analysis-reports/engineering-paper/reports/ticket108-paper-startup-7fc090f5bbce10e9.json).

Three production public Binance endpoints agreed the Windows clock was about
29 seconds behind. Windows resync returned access denied and manual sync was
unavailable. The local WSL clock was also about 29 seconds behind after a
time-service restart. Testnet has process-local clock calibration, but its
5-second initial host-offset bound would also reject this observation. It uses
the Testnet time source and is not wired into Engineering Paper. Retry on a
host that satisfies the Paper clock policy. The 30-minute acceptance remains
open.

### Production clock calibration — 2026-12-22

Commit `80283881` applies the Testnet midpoint calibration approach to the
production Binance time endpoint for the bounded Engineering Paper launcher.
One process-local monotonic clock timestamps ingress, safety evidence, runtime
operations and recovery. Independent production time checks include calibration
and response uncertainty inside the existing 1.5-second skew bound.

Focused launcher, clock and Binance safety-source tests passed. The first
live retry measured a +28.911-second host correction and reached WebSocket
startup, where the sandbox blocked name resolution. The unsandboxed retry
measured +28.909 seconds and connected, then stopped before START when the most
recent reconciled trade was 3.0155 seconds old against the 3-second limit.
See [sandboxed report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-40611c662eadb8bc.json)
and [connected report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-36e0d9f1864eefbf.json).
The second connected retry reproduced the startup failure at 3.0145 seconds,
with zero active duration, zero simulated dispatch attempts, and frozen
recovery verified. A separate eight-second feed sample received 104 aggregate
trade frames, so the public subscription delivered trades during the probe.
The cause of delayed reconciliation was not established. The 3-second freshness
limit and the 30-minute acceptance criterion remain in force. See the [second
connected report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-cd8203fbb0055601.json).

### Aggregate-trade transport diagnosis

A 12-second connector trace showed successive cursor requests taking
1.20–1.52 seconds on new HTTPS connections. An empty page was followed by a
41-trade page, but the latter arrived after the reconciled cursor exceeded
three seconds. A separate public endpoint probe reused one connection and
measured 0.250–0.266 seconds for follow-up requests after the 1.922-second
initial request. Paper now reuses the aggregate-trade HTTPS connection for its
serial poller and closes it at shutdown. The public route, inclusive cursor
checks, request-weight budget, poll interval and three-second freshness
checks retain their existing behavior.

The focused aggregate transport, reconciliation and Paper launcher tests
passed, along with Ruff on the changed files.

### Shakedown retries after aggregate transport fix

Ran the 1,800-second launch twice from clean commit `2a75b1a9`.
Both attempts stopped before durable START and recorded zero active seconds
and zero simulated dispatch attempts. The first rejected a newest REST trade
aged 4.9625 seconds after a 2.093-second request. The second stopped when the
last reconciled trade reached 3.0025 seconds. See the [first retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-38b1467e17ca53da.json)
and [second retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-f8cd75b479e4fc0f.json).

An independent connector trace using the new transport measured follow-up
requests at 0.281–0.312 seconds. It caught up through trade 4178137368.
The next two polls starting from 4178137369 returned empty while no newer
WebSocket trade was observed. The connector then stopped on a measured
3.038-second age of 4178137368. This demonstrates that the remaining
freshness failure can occur while both observed sources lack a newer trade,
even with the connection delay removed. The three-second policy continues
to fail closed. Ticket 108 remains claimed and the 30-minute acceptance
remains open.

### Quiet-feed Paper pause

The bounded Paper composition can keep its existing generation and REST
cursor when the market has no fresh reconciled trade. An opted-in quiet
state never marks the cursor ready. The runner inhibits simulated dispatch
until a trade within the unchanged freshness bound is committed. A durable
START can arm the bounded session at its risk baseline while this market gate
remains closed.
Paper also checks trade age at the economic commit. A fresh trade can clear
only this temporary feed gate. Source conflicts, pending trade expiration,
operator stops, and frozen restart retain their existing handling.

Focused tests proved that Paper holds its cursor through a quiet period,
dispatches no simulated order during the pause, and permits dispatch after
a fresh reconciled trade has been processed. A pause ends the certifiable
uninterrupted interval. The requested wall-time watchdog remains in force
so the shakedown can observe recovery without claiming uninterrupted credit.

The first live run on `ce4366ac` confirmed START and operated for 0.125
seconds. The canonical initial-placement safety check then froze it with
`safety_policy_blocks_initial_placement`, zero dispatch attempts and verified
frozen recovery. [Run report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-a53dc62182dae6fd.json)

The second attempt received fewer than five closed public klines.
[Startup report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-startup-05fa87ffec8e7787.json)
The third reached baseline preparation but START rejected a snapshot advanced
by later market ingress. A regression test now verifies that the runner
confirms START at the baseline journal boundary before later queued trades.
[Run report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-5be5701d73f36bca.json)

The final 1,800-second attempt on `a7a236a8` confirmed START with the corrected
ordering. It operated for 0.500 seconds, processed nine market observations,
and again hit `safety_policy_blocks_initial_placement` in the canonical
decision journal. The runner stopped on `runtime_disabled` with zero simulated
dispatch attempts or fills and verified frozen recovery. The run did not
reach a live pause or recovery. The gate is covered by focused connector and
runner tests, and the final runner suite passed all 22 tests.
[Final retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-858940ab400e3bc1.json)

The placement safety refusal remains independently enforced. The 30-minute
real-feed acceptance stays open pending its diagnosis and a successful run.

### Placement safety diagnosis and Paper envelope policy

The failed run used a 500 USDT virtual capital envelope. The canonical
evaluator froze every envelope above 250 even when local Paper execution
evidence was valid. A regression using the launcher preset reproduced
`capital_envelope_exceeds_mvp_ceiling` and also identified the 100 USDT
configured BUY principal as incompatible with the existing 20 USDT limit
once represented in capital safety facts.

At the operator's direction, Engineering Paper now uses the configured
envelope without the generic fixed 250 ceiling. The generic safety evaluator
retains that ceiling. Paper keeps the 500 USDT virtual envelope, rejects total
commitments plus the fee reserve above it, and sizes BUY principal at 20 USDT.
The shakedown normal and high-volatility half-widths are now 6.5% and 8%,
respectively, so the smaller orders can clear the existing fee and lot
rounding checks at the tested BTC price scales. The canonical checks and the
three-second freshness limit remain in force. The decision journal now records
the safety hazard codes alongside the decision and evaluation identity.

The first live retry after removing the fixed Paper ceiling reached durable
START. The recorded hazard was now `worst_case_commitment_exceeds_envelope`.
This was a separate preset error. Opening quote holdings committed the
entire 500 USDT while the safety calculation also reserved 25 USDT for fees.
The shakedown now opens with 400 USDT in the grid allocation, leaving the
25 USDT fee reserve and 75 USDT of envelope headroom. It binds that opening
allocation to the run configuration and uses it for the initial loss
baseline. The commitment formula and safety checks are unchanged.
[First retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-b1d4dd2575e4e9be.json)

On `89edb3b3`, the full-duration retry confirmed START and the canonical
initial order decision recorded no safety hazards. It dispatched one simulated
order, persisted one managed order, and recorded no fills. After 9.157 active
seconds the connector stopped on `DEPTH_DERIVED_BBO_STALE` and frozen recovery
passed. The capital and fee commitment fix therefore worked on the real-feed
placement path. The depth freshness check remains in force.
[Placement pass and depth failure report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-2b6b955a26cb2062.json)

A second 1,800-second launch on the same revision again confirmed START and
dispatched one simulated order. The runner recorded four quiet-feed pauses
and four recoveries. It recorded 2.250 seconds before the first pause and
later froze when already-admitted aggregate trades aged past the bound by
economic commit (`engineering_paper_fill_trade_outside_freshness_policy`).
Frozen recovery passed and the run recorded no fills. The placement fix is
verified on live public input. The depth and trade processing freshness
failures remain open, so the 30-minute acceptance criterion stays unchecked.
[Second placement pass report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-16064c3c209a4e0f.json)

### Depth and aggregate processing delay diagnosis

The prior trade-failure journal measured up to 2.297 seconds between the
REST response timestamp and the runtime commit, pushing trades past the
three-second event age. The common connector iterator stops draining depth
while the runner processes a market batch. The runner was also ending a
batch on every raw wire record, even when it ignored that record, and checking
the durable outbox on every such batch. A bounded instrumented run measured
314 processing batches (12.112 seconds total), 293 dispatch calls (2.854
seconds total), and 1,164 projection reads (7.397 seconds, including reads
inside batch and dispatch operations). It independently reproduced stale
server-time evidence after a synchronous periodic refresh. The periodic
exchange-information request took 1.280 seconds, and refresh previously
started at the 30-second evidence-age boundary.

Paper now batches across ignored wire records, with the original eight-item
cap and a 50 ms flush deadline checked while draining events. It uses the
last committed projection to skip outbox calls with no dispatch-ready
command. Actual dispatch still checks the durable runtime transaction.
Periodic safety requests now start in a background worker at 20 seconds
from the prior server-time observation. The runner admits the returned
evidence through the same single-writer path. The market age checks and
the 30-second safety evidence age stay in force.
[Instrumented run report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-6fc9f7e52b658352.json)

The first 1,800-second run on `10641253` confirmed START, dispatched one
simulated order, and operated for 23.093 seconds. A single REST response
contained 119 processed trades. The first reached the journal 0.110 seconds
after receipt and the last 2.203 seconds after receipt, which put the last
trade at 3.001 seconds of event age. The runtime stopped on
`engineering_paper_fill_trade_outside_freshness_policy` and verified frozen
recovery. [First latency-fix retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-03af2bbc82f8f398.json)

The next revision polls this Paper preset every 500 ms with a bounded 480
request-weight units per minute, up from 240. This reduces the time available
for trades to accumulate between requests. The inclusive cursor, bounded
pending buffer, and all three-second freshness checks remain in force.

The follow-up 1,800-second run on `1ced827f` confirmed START, dispatched one
simulated order, processed 862 market observations, and recorded nine
quiet-feed pauses and nine recoveries. For 283 committed aggregate trades,
the maximum event age at commit was 2.636 seconds, with a 2.231-second p95.
The runner admitted two periodic safety refreshes before the prior evidence
expired. No depth or trade freshness check terminated this run.

The run ended about 58 seconds after START when journal sequence 872 recorded
`paper_transition_evidence_invalid:ValueError` on an adaptation observation.
That independent transition refusal froze the run. There were no fills, and
frozen recovery and zero pending ingress were verified. The uninterrupted
30-minute acceptance criterion stays open. The journal reports only the
exception type for this transition, so the exact invalid fact is unresolved.
[Final retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-68220552392624d9.json)

### Grid plan epoch transition evidence diagnosis

The failing run's startup seed described the existing epoch as already
reconciled and activated, while no replacement transition had been requested.
The Paper runtime constructed canonical transition facts from those startup
flags and only then tried to replace them with the current transition state.
The constructor rejected the intermediate facts with `submitted transitions
require a transition request time`. A focused regression reproduced the
journal refusal with the same seed flags. The live diagnostic attempt failed
earlier on an independent stale depth update.
[Diagnostic attempt](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-418015c98e8573ec.json)

The runtime now constructs the canonical transition facts once, using the
current transition state, decision time, safety, and allocation evidence.
Current-epoch readiness cannot advance a replacement transition. The
constructor and all residence, confirmation, reconciliation, and admission
checks remain in force. The refusal journal now retains the exact validation
message for any subsequent `ValueError`. The Paper epoch transition and
runtime transition modules passed all ten focused tests, including the
legacy-seed regression.

The first 1,800-second launch on `233fe846` confirmed START, dispatched one
simulated order, and recorded one quiet-feed pause and recovery. About
13 seconds after START it stopped on
`engineering_paper_fill_trade_outside_freshness_policy` before the next
closed-candle transition evaluation. Frozen recovery passed. The transition
fix does not alter that freshness refusal.
[First fixed-revision report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-b350402b4d681b9a.json)

The second 1,800-second run on `233fe846` processed the first post-START
closed-candle epoch evaluation at journal sequence 901. It recorded
`paper-epoch-transition-observation/v1` with confirmation and minimum
residence unsatisfied. No replacement transition was requested, as expected.
The run continued through 1,124 market observations, dispatched one simulated
order, and recorded no fills. Its last journal entry was 72.656 wall seconds
after durable START. It stopped on a stale public depth update and verified
frozen recovery. The transition fix is verified on current live input.
The 30-minute real-feed acceptance stays open because of market-data
freshness failures.
[Second fixed-revision report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-cf590b059d92663b.json)

### Depth starvation during reconciled trade processing

The stale-depth run journal shows 68 trades from one REST response, with the
last taking 2.422 seconds from receipt to commit. The connector yielded whole
reconciled pages synchronously to the SQLite runner before it could return
to its WebSocket depth mailbox. That architecture could leave depth behind
even after the earlier batching and safety refresh improvements. An
instrumented diagnostic saw releases of 42, 62 and 192 trades. It hit the
trade commit-age limit before reproducing a depth incident, so the exact
receipt age of the historical failing depth frame could not be measured.
[Instrumented run report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-6a284eb0f013254c.json)

On `c45d9003`, the Paper launcher drains the connector on a separate worker
and hands records to the existing SQLite writer in FIFO order. The handoff
has bounds of 1,024 records and 2 MiB of charged source payload and metadata
allowance. Overflow or a fatal source incident stops delivery. Paper applies
the same three-second checks to depth before book application and also
checks the derived BBO before durable admission. A depth exchange-age
incident now reports both event and receive ages. Focused tests cover
independent delivery, FIFO, overflow, the launcher, and freshness handling.

The first 1,800-second run confirmed START, dispatched one simulated order,
and processed 1,019 market observations through the closed-candle transition
evaluation. No depth incident occurred. The maximum measured depth event age
at journal commit was 2.624 seconds. A separate 82-trade REST page took
2.438 seconds from receipt to its last commit, putting that trade at 3.022
seconds of event age. The runtime stopped on
`engineering_paper_fill_trade_outside_freshness_policy` about 61 wall seconds
after START. It recorded three quiet-feed pauses and recoveries, no fills,
and verified frozen recovery.
[First fixed-revision report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-2e2bfaf735c30434.json)

The second launch hit the bounded handoff capacity after START. Validated
raw wire records were still being put in the queue even though the runner
never admitted them. The follow-up change keeps those records out of the
handoff after connector processing and counts them against the existing
source record cap. Derived depth, reconciled trades, closed candles, and
incidents still pass in FIFO order. Bounded queue overflow remains fatal
and now reports the queued counts and charged byte usage.
[Buffer-capacity report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-b9871c8ba60042b9.json)

The final 1,800-second run on `813cba52` confirmed START, dispatched one
simulated order, and processed 229 market observations. Neither a depth
freshness incident nor a buffer overflow stopped it. The runtime stopped
after 7.219 active seconds when reconciled aggregate trades expired before
their simulated fill evaluation. Zero fills were recorded and frozen
recovery passed. The depth starvation fix is supported by focused tests
and live runs, but aggregate processing throughput still blocks the
30-minute acceptance. No freshness limit was changed.
[Final retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-978007ad52978b8a.json)

### Aggregate commit throughput

An offline burst benchmark admitted and processed 192 distinct REST
aggregate trades above an accepted simulated BUY's limit, with fixed fresh
source and decision times so the benchmark could measure throughput without
injecting an age refusal. The original eight-record batches took 4.648
seconds. Profiling found substantial repeated canonical serialization for
the same epoch, allocation, and event identities, repeated decoding of
unchanged ingress evidence inside the safety evaluation, and two SQLite
commits per market batch.

The fix reuses identity values on immutable instances and reuses decoded
evidence and the validated allocation inside the writer transaction. The
allocation is reused only while its full stored row matches. Every trade
still undergoes the canonical fill and freshly evaluated safety checks and
receives its own journal entry. The Paper preset processes bursts in batches
of up to 24 and retains the short batch wait. A standalone rerun of the
192-trade benchmark took 2.133 seconds. A separate WAL comparison showed
no compelling gain, so the shakedown retained its existing journal mode.
Focused batch, replay identity, corruption, and rollback tests passed.

The first 1,800-second launch on `a920f657` stopped before START. The newest
trade in the REST page was already 3.0575 seconds old on arrival, following
a 2.141-second request. No market observations were processed and frozen
recovery passed. [Startup REST freshness report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-1eff85026c9a76e5.json)

The second launch lasted 123.735 wall seconds from START through its last
journal entry, with 2,293 processed market observations and one simulated
dispatch. Of 1,083 aggregate trades, the median age at commit was 1.0345
seconds and the 95th percentile was 1.9905 seconds. A 60-trade page was
still draining when a 30-trade page arrived. The first trade from the next
page waited 1.812 seconds from response to commit and the last waited 2.719
seconds, reaching 3.0475 seconds of event age. The runtime stopped on the
unchanged fill freshness check. It recorded nine quiet-feed pauses and
recoveries, no fills, and verified frozen recovery.
[Overlapping-page report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-6b1492ad0c6d8b9f.json)

The third 1,800-second launch on the same revision reached 213.328 wall
seconds from START through its last journal entry, processed 4,029 market
observations and dispatched one simulated order. It recorded 13 quiet-feed
pauses and recoveries, zero fills, and verified frozen recovery. The journal
reports a median aggregate age of 1.061 seconds and a p95 of 2.060 seconds.
The last trades of an overlapping page reached 3.137 seconds and the
unchanged fill freshness check froze the runtime.
[Final retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-9a9d2a658693146c.json)

An extended offline replay of 2,304 accepted fresh fixture trades took
33.321 seconds. Its first 192-trade block took 2.366 seconds and its final
block took 3.775 seconds. This confirms remaining throughput degradation
over an accumulating journal and simulator history, independently of public
REST delay. The data do not isolate which growing structure causes all of
that residual cost. The 30-minute real-feed acceptance stays open. No
three-second limit or exact-once accounting check was changed.

### Retained-journal cost in the pending queue

On an in-memory copy of the third retry database, SQLite scanned all retained
ingress rows for both FIFO reads and pending backpressure totals. Four thousand
queries took 1.314 and 1.299 seconds respectively. A partial index on pending
ingress reduced those times to 0.007 and 0.008 seconds. Runtime initialization
now installs the additive index, including on existing databases. FIFO order,
durable source uniqueness, and freshness validation remain unchanged.

The simulator snapshot also grows. Encoding a copy with 1,922 retained
aggregate IDs took 0.274 seconds for 500 repetitions versus 0.035 seconds
with an empty list. This isolated measurement does not account for the full
observed slowdown. The replay history and snapshot format remain intact.
Seven focused query-plan, batch and rollback tests passed.

The 1,800-second launch on `39a27ccf` reached approximately 24 minutes
35 seconds after durable START. It processed 23,818 market observations,
including 9,220 aggregate trades, and accepted one simulated order with
zero fills. It recorded 125 pauses and recoveries. Aggregate commit age
had a median of 0.904 seconds and p95 of 1.985 seconds. The runtime stopped
when a trade reached 3.090 seconds at commit. Frozen recovery passed with
zero pending ingress, and the 30-minute acceptance remains open.
[Indexed-run report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-c42d826b1a70ffea.json)

### Bound simulator replay snapshots after START

The final indexed-run trade arrived 0.262 seconds after exchange time and
waited another 2.828 seconds locally. The saved simulator snapshot contained
9,197 aggregate IDs. In an isolated 500-encode comparison the retained list
cost 1.078 seconds versus 0.029 seconds with the list empty. This confirms
growing serialization cost without attributing the entire queue delay to it.

After durable START, Paper now validates that its explicit trade IDs are
covered by its single bound generation and symbol cursor, then omits that
redundant list from subsequent snapshots. Ingress uniqueness and the exact
source journal are unchanged. Before START the original snapshot replay
behavior is retained for baseline reconstruction. Focused tests verified
ordered processing, rollback, restored cursor suppression of an old trade,
and duplicate ingress rejection. The three-second check is unchanged.

The 1,800-second launch on `fb63570c` confirmed START, dispatched one
simulated order and processed 276 market observations. The fill freshness
guard stopped it after 5.625 active seconds, with frozen recovery verified.
The reduced snapshot cost therefore does not eliminate burst backlog. The
30-minute acceptance remains open.
[Cursor-compaction retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-04174cdacf0ec6d3.json)

### Overlapping aggregate pages after cursor compaction

The compacted run still received overlapping pages. One page of 99 trades
took from 0.485 to 2.203 seconds after receipt to journal. The following
69-trade page waited 1.719 seconds for its first commit and 2.609 seconds
for its last. In a separate 192-trade fixture profile, remaining cumulative
cost included canonical identity serialization, projection encoding and
SQLite commits. The snapshot no longer needs to retain each prior trade ID
after START.

The follow-up caches canonical field metadata and immutable Paper safety
identities and permits batches of up to 48 in the bounded Paper path. This
halves the maximum number of full-batch admissions and processing commits
for a 192-trade burst. The ordered journal entries, per-trade freshness
checks, rollback boundaries, and source uniqueness remain in force. A
paired fixture measurement of the initial optimization showed 2.531 CPU
seconds versus 2.828, with essentially equal wall time. The follow-up
identity, fingerprint, full-batch and rollback tests passed.

The 1,800-second launch on `a0962dad` reached about 23 minutes 24 seconds
after durable START. It processed 37,069 market observations, made one
simulated dispatch, and recorded 22 quiet-feed pauses and recoveries. For
23,046 aggregate trades, median age at commit was 0.8615 seconds and p95 was
1.6815 seconds. The fill freshness guard still stopped the run at 3.0255
seconds of age. Frozen recovery passed. The full 30-minute acceptance
remains open.
[Final retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-936ee39f513cfea3.json)

### December 23 burst throughput follow-up

The final 240-trade page in the previous run took 2.000 seconds between
the first and last journal decisions. The last trade expired at 3.0255
seconds. Profiling a 240-trade fixture showed repeated deserialization of
unchanged outbox intent rows and repeated field discovery during epoch
serialization. The follow-up on `d49e0f83` reuses successful outbox
validation for identical persisted rows in the same writer transaction and
precomputes the epoch codec's registered dataclass fields. The 3-second
freshness policy, FIFO order, evidence bytes, and exact-once transaction
boundaries are preserved. In the 48-trade regression the previous
implementation decoded intents 100 times. The optimized path passed the
decode-count, outbox-change rollback, ordered replay, and epoch codec
tests. The 240-trade profile reduced cumulative runtime processing
from 3.117 to 2.787 seconds under the profiler. Wall time varied.

Two launches requested 1,800 seconds on clean revision `5766d0f3`.
Both confirmed durable START and frozen recovery and recorded zero fills.
Both stopped on `engineering_paper_fill_trade_outside_freshness_policy`.

| Report | Active seconds | Market observations | Max. aggregate age at journal decision |
| --- | ---: | ---: | ---: |
| [3812266d87cf6e32](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-3812266d87cf6e32.json) | 130.547 | 4,646 | 3.1515 s |
| [a8c23feec435966c](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-a8c23feec435966c.json) | 42.203 | 1,221 | 3.0555 s |

In the first retry the 220th trade from a 267-trade page failed first.
It spent 2.344 seconds from REST receipt to admission and 0.047 seconds
from admission to the journal decision. In the second retry the 177th
trade from a 191-trade page failed first after a 0.281-second REST
request. It spent 2.156 seconds from REST receipt to admission and
0.344 seconds from admission to the journal decision. The serialized
runner's drain time across admission and processing batches is still
the limiting factor in these bursts. The 30-minute acceptance remains
open. Neither retry supplies continuous Azure Paper acceptance evidence.

#### Runner burst drain and reconciliation cadence (December 23)

In the 240-trade fixture with a concurrent operating-boundary reader,
48-record batches took 0.331 seconds to admit and 2.296 seconds to process.
The same fixture at 128 records per batch took 0.340 seconds to admit and
1.951 seconds to process. This supports a drain bottleneck in the earlier
batches rather than a slow insert of the eventual stale trade. WAL did not
improve this paired diagnostic and was not adopted. The runtime keeps the
separate durable admission and processing transactions, FIFO ordering, and
per-item clocks and 3-second checks.

- `65bc043f` increased the bounded Paper batch to 128. Its 1,800-second
  run confirmed START and failed closed after 6.187 active seconds. The
  183rd record in the final 230-trade page failed first at 3.0035 seconds.
  [Batch-only run](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-b3e76795878e1aae.json)
- `e09ed2fd` also reduced the minimum REST poll interval from 500 to 250 ms.
  Paper's aggregate endpoint budget increased from 480 to 960 weight per
  minute, with one request in flight and the rolling budget still enforced.
  None of 6,232 aggregate trade decisions reached 3 seconds (max 2.708 s).
  The run stopped after recording 215.641 seconds of active time because a
  depth observation queued behind the burst expired at 3.034 seconds.
  [Cadence retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-fe9c8bb64fe7749f.json)

The follow-up retains only the last committed Paper market admission batch
as a bounded decode cache. Processing still reads the SQLite FIFO row,
requires exact serialized bytes and the persisted item identity, and
falls back to decoding when the cache misses or differs. The journal
reuses the verified admitted bytes, and exact-once transaction boundaries
are unchanged. The 128-record regression reduced burst item decoding from
128 calls to zero and checks byte equality between admission and journal.
A separate test corrupts an admitted row, verifies rejection and rollback,
then verifies duplicate detection after recovery. The focused 240-trade
fixture measured 1.503 seconds of processing and 1.791 seconds total with
this change. Fixture timing varies with host load.

The 1,800-second launch on clean `580c6109` ran for approximately 15 minutes
from durable START to the terminal stop and processed 25,354 market
observations. Its sustained active-time evidence was 204.078 seconds, with
eight trade-freshness pauses and recoveries. It recorded one simulated
dispatch, zero fills, zero pending ingress at recovery, and a passing
frozen-restart check. For 16,341 aggregate trades the median age at the
journal decision was 0.8015 seconds, p95 was 1.4845 seconds, and the maximum
was 3.0735 seconds. The first trade refused in the terminal burst was
sequence 25354 at 3.0115 seconds. It had already waited 2.172 seconds between
REST receipt and admission, then spent another 0.453 seconds between
admission and the journal decision. The preceding 96-trade page alone
took 0.969 seconds between its first and last journal decisions. The
remaining gap is sustained FIFO throughput across successive pages.
Ticket 108's uninterrupted 30-minute gate remains open.
[Final retry report](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-48414bec7945948e.json)

#### Consecutive-page storage profiling and retry (December 23)

A sampled public-feed diagnostic spent more time in SQLite batch admission,
commits, projection writes, and boundary-reader connection setup than in
connector CPU work. The boundary watcher was opening a separate SQLite handle
on each 50 ms poll. The revised launcher retains its writer between batches
and the watcher retains its read-only handle between polls. Each admission and
processing transaction still commits independently, queries see new durable
boundaries, and the 3-second checks still use per-item clocks. A deliberately
interrupted processing batch rolled back after its first trade and retried
from the same durable FIFO. [Profiled diagnostic](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-9e96ceb8f50392f2.json)

The initial 1,800-second launch on `4477bf05` returned a SQLite disk I/O error
before durable START while testing the PERSIST rollback journal. The final
change on `1bb4c94d` keeps the existing DELETE journaling and synchronous
configuration. With both recycled handles and a 50 ms boundary reader, a
240-trade fixture split across 12 batches took 2.012 seconds versus 2.482
seconds with short-lived handles. This is a local timing comparison.
[Startup failure](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-387c28ed8c3598e2.json)

The full retry on `1bb4c94d` reached durable START and stopped about 4 minutes
30 seconds later. It processed 6,223 market observations, made one simulated
dispatch, and recorded zero fills. Eight trade-freshness pauses and recoveries
left 40.609 seconds in its active-duration evidence. The first trade in a
91-trade page followed a 114-trade page and waited 2.343 seconds from REST
receipt to admission. The fill gate refused it at 3.2765 seconds. The
preceding page's first trade spent 1.031 seconds between its own admission
timestamp and decision, and the page's journal decisions then took a further
1.157 seconds to drain. The run closed with all 6,258 admitted items journaled,
zero pending ingress, frozen restart verified, and SQLite `quick_check`
passing. Sustained durable FIFO throughput remains below the observed
burst rate. The uninterrupted 30-minute gate remains open.
[Final storage retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-4ac9ed06a5550cf3.json)

#### Batch commit latency follow-up

The reported 1.031-second interval starts at the first row's in-transaction
admission timestamp. Later rows in the same page were still being admitted
0.266 seconds after that timestamp. The journal cannot isolate the batch
commit or lock wait for that historical page. In a separate live diagnostic,
SQLite context exits spent up to 409 ms committing and explicit commits up
to 622 ms. The diagnostic failed closed on stale depth.
[Commit diagnostic](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-75fb517dec687d80.json)

Revision `6fcce375` increased the Paper market batch collection threshold
from 50 to 100 ms so nearby observations can share one admission commit
and one processing commit. The count cap, durable FIFO, per-trade freshness
checks and exact-once accounting remain in force. All 23 Binance runner
tests and targeted Ruff passed.

The 1,800-second run reached its time budget without a terminal burst
refusal. It processed 35,684 market observations. Across 17,708 aggregate
trades the journal decision age had a median of 0.6735 s, p95 of 1.1895 s
and maximum of 2.1925 s. All 35,893 admitted runtime records were processed,
zero fills were recorded, and frozen restart verification passed. The
run recorded 45 freshness pauses and 45 recoveries and did not certify
uninterrupted operation. The Ticket 108 acceptance criterion remains open.
[30-minute run](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-962c088f46f4a39e.json)

#### Trade freshness pause review

The 45 pauses on `6fcce375` mean the latest reconciled trade aged out.
The runner responds to the connector's quiet incident and separately checks
trade freshness at dispatch. The report retains totals, so the exact trigger
for each pause cannot be reconstructed. The aggregate journal shows 29
exchange-time gaps greater than 3 seconds and 19 additional gaps where the
next trade occurred within 3 seconds but its REST receipt crossed the
deadline. These are candidate explanations, not per-pause attribution.

Revision `645f1781` publishes a pending quiet notice before trades released
by a later REST completion. The previous order could apply an older pause
after a recovery trade. The regression exercises notice and recovery
delivery in the same tick. The per-event 3-second freshness checks, durable
trade order and exactly-once processing retain their existing contracts.

The repeat on `71b320d7` reached the 30-minute wall-clock boundary and
processed 43,103 market observations. The maximum journal decision age among
25,103 aggregate trades was 2.3135 seconds. The runner failed at the end of
the window on a depth observation aged 5.6865 seconds before admission.
The exception prevented it from returning pause and recovery counters.
Frozen restart passed, all 43,312 admitted items were processed, and no
fills were recorded. The uninterrupted acceptance criterion remains open.
[Repeat shakedown](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-e80daf507ea629cd.json)

#### Shutdown admission and failure evidence

The previous run recorded its disabled boundary at the 30-minute deadline.
The runner could continue from a blocked connector read and unconditionally
flush volatile market records during shutdown. The refused depth record was
already 5.532 seconds past local receipt at the admission check. The runner
raised before returning its result, where pause counters had previously
been stored.

Revision `0727cabe` stops processing newly dequeued observations after
the stop signal and skips new batch admission at shutdown. Admission and
processed records remain durable. A launcher-owned freshness counter object
retains the runner's pause and recovery counts when an exception prevents
the regular result. The report still distinguishes a failure from a normal
runner exit. The 3-second policy and exact-once transaction boundaries are
preserved. All 83 targeted runner and launcher tests passed.

The repeat on `a1d9aa60` reached the 1,800-second watchdog and returned
`time_budget` normally. The report retained 46 freshness pauses and 46
recoveries. It recorded 31,219 market observations, zero pending durable
items, and a passing frozen restart. The oldest of 13,300 aggregate trade
decisions was 2.8965 seconds. The shutdown regression did not recur.
The uninterrupted 30-minute acceptance criterion remains open because
the freshness pauses interrupt certified operation.
[Shutdown verification run](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-2a302aa298ee98db.json)

#### Trigger attribution for freshness pauses

The 46-pause report retained totals only. Its journal has 24 adjacent
trade gaps greater than 3 seconds at the exchange, another 23 that
first crossed 3 seconds by REST receipt, and another 23 that first
crossed 3 seconds by journal processing. These gaps cannot be matched
one-to-one to the pauses without trigger timestamps and cursor IDs.

The runner now records bounded per-pause evidence, including the trigger,
observation time and last processed trade. The connector quiet notice
includes the reconciliation cursor and count of unmatched WebSocket trades.
While paused, Paper immediately flushes a batch containing a reconciled
trade so recovery need not wait for the collection window. Recovery
still requires fresh, durably processed evidence in FIFO order.

The first instrumented attempt (`819bb426`) recorded 13 pauses and
13 recoveries. Every pause was a connector reconciliation quiet notice.
Among 12 matched cursor/next-trade pairs, seven crossed the deadline at
the exchange and five crossed it between exchange and REST receipt.
One pair was unavailable. The attempt froze on a subsequent stale-trade
burst after processing 9,984 market observations. A follow-up placed the
pending WebSocket count in the quiet notice itself.
[First instrumented attempt](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-daa6ff30d378ba64.json)

The repeat (`6a1b9b62`) matched all 24 recorded pauses to their next
aggregate trades. Twenty crossed 3 seconds at the exchange and four
crossed it by REST receipt. All 24 quiet notices showed zero unmatched
WebSocket trades at their source observation time. All pauses recovered.
The run stopped about 8 minutes 40 seconds after durable START on a later
aggregate freshness refusal. It processed 8,425 market observations,
left zero durable items pending, and passed frozen restart verification.
The 30-minute acceptance criterion remains open. Focused runner, launch
and public connector tests passed.
[Second instrumented attempt](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-e34bcbfa7fd5fedf.json)

#### Batch scheduling under reconciliation backlog

The first refused trade in the final burst of the second instrumented
attempt was sequence 8415, the first trade in a 25-trade REST page. It
spent 0.565 seconds from exchange event to REST receipt, 1.687 seconds
from REST receipt to its admission timestamp, and 0.782 seconds from
admission timestamp to the fill decision. The guard refused it at 3.034
seconds. Several small batches were already draining ahead of the page.

Revision `824804be` raises the ordinary batch collection threshold from
100 to 150 ms to share commits across nearby records. When an arriving
observation has a second or less left in its event-age budget, a batch
with at least 16 records can flush early. The minimum avoids switching
to one SQLite commit per aged record. FIFO admission, the two durable
transactions, the per-item clocks, and the 3-second checks are unchanged.
All 26 focused runner tests passed, including urgent batch sizing.

The repeat on `1f79fb08` ran about 17 minutes 7 seconds from durable START
to the disabled boundary. It processed 19,357 market observations, recorded
18 pauses and 18 recoveries, and passed frozen restart verification with
zero pending durable items. Aggregate decision age at p95 was 1.152 seconds.
The first terminal refusal, sequence 19462 at REST page position 160,
waited 2.282 seconds from REST receipt to admission and 46 ms from admission
to decision. It was refused at 3.037 seconds. Maximum age was 3.146 seconds.
Sustained burst throughput remains the blocker and the 30-minute gate
remains open.
[Batch scheduling shakedown](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-73f7414232e03620.json)

#### Urgent reconciliation tail follow-up

The 2.282-second pre-admission delay occurred within one 176-trade page.
The first 128 trades took about 1.56 seconds from REST receipt through
their last journal decision. The 16-record urgent flush rule fragmented
the remaining trades into three admission and processing pairs. The
first late trade was at zero-based page position 160 and was refused
at 3.037 seconds, only 46 ms after admission.

Revision `1de7f730` allows 48 urgent observations to share a batch and
reuses the bounded canonical REST request identity across the records
that share it. The scheduler still uses a per-item clock and the same
3-second guard. Admission, FIFO processing and exact-once transaction
boundaries remain in force. Focused runner, connector and accounting tests
passed. The 176-trade fixture took 1.296 seconds with batch sizes
128/16/16/16 and 1.229 seconds with 128/48 in a paired local measurement.

The repeat on `7ae9027c` ran about 21 minutes 9 seconds from durable START
to the disabled boundary. Paper processed 25,416 market observations,
recorded 14 pauses and 14 recoveries, and passed frozen restart with zero
pending durable items. Aggregate age at the decision boundary was 1.4355
seconds at p95 and 3.1355 seconds maximum. The first terminal refusal was
trade sequence 25517 at page position 256. It waited 2.468 seconds from REST
receipt to admission and 32 ms from admission to its decision, where it
was 3.0265 seconds old. Sustained FIFO drain is still limiting and the
uninterrupted 30-minute gate remains open.
[Urgent tail retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-dec4ffcb1d3f3257.json)

#### Per-trade processing cost on large REST pages

The final page contained 304 trades. The 257th trade waited behind the
first two processing batches of 128 from that same page. Its REST
receipt preceded initial page admission by 93 ms, so the 2.468-second
wait of the later trade was primarily page drain time. A 304-trade
fixture spent 2.782 profiled seconds processing and 0.468 seconds in
batch admission. Safety construction, identity serialization, projection
serialization and duplicate event normalization were prominent.

Revision `ec875f54` freezes canonical event payloads once, reads the
provenance payload once per validation and caches immutable command
identities. The canonical payload and validation checks retain their
existing contracts. Targeted canonical event, accounting, batch replay,
and provenance tests passed. A profiled comparison with the first two
changes reduced total CPU time from 3.094 to 2.844 seconds per 304 trades.

Both retries requested 1,800 seconds on `13642c6e`. The first processed
4,262 observations before a depth frame exceeded its freshness check
in the connector at 3.0475 seconds. Its oldest aggregate at decision
time was 1.5705 seconds.
[First retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-bfef1f492687aeac.json)

The second processed 11,934 observations in about 9 minutes 10 seconds
from durable START to the disabled boundary. Successive pages of 54,
95 and at least 128 trades caused a backlog again. Its first refused
trade was 3.0025 seconds old after spending 1.625 seconds from its
admission timestamp to the journal decision. Aggregate maximum age was
3.0285 seconds. The run closed with zero pending durable items, seven
freshness pauses and recoveries, and a passing frozen restart check.
The reduced per-trade cost has not cleared the sustained FIFO bottleneck.
The 30-minute acceptance criterion remains open.
[Second retry](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-126183d39f6964c7.json)

### Answer — FIFO decision cost and transaction boundaries (2026-12-23)

Corrected the earlier 2.078-second figure. For sequence 11965 in
126183d39f6964c7, the trade occurred at 13:30:09.506 UTC, REST returned at
10.3375, admission was stamped at 10.8835 and the decision at 12.5085.
That is 1.3775 s before admission and 1.625 s afterwards. Admission is
stamped inside a transaction. The interval includes the rest of admission,
commit and FIFO drain, including 91 earlier trades on that page.

The 128-trade test counted 1,169 run-context identity calculations.
e8efabbc caches identities on frozen inputs. The profiled 304-trade
fixture fell from 25,863 to 13,029 content identity calls. Wall time was
4.521 vs 4.759 seconds under profiling, so this is not a throughput pass.
[Run c1866588](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-c1866588c2b73e9b.json)
processed 43,967 observations, with 306.5 s of uninterrupted operation.
Sequence 44136 expired at 3.0025 s. A 625 ms decision gap crossed the
128-item boundary at 44112. The journal cannot isolate disk sync time.

6ca88ed6 raises the bounded batch size to 192 to avoid a second pair of
transactions for bursts of 129–192 records when no earlier flush applies.
The expanded test failed at the previous cap and passed with ordered
records, unchanged allocation, restored cursor and duplicate rejection.
The 3 s limit, per-item clock, durable admission, rollback and accounting
checks remain in force. Focused batch and accounting tests passed.
[Run 353d6d2f](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-353d6d2fd3d135c9.json)
hit the 256-event reconciliation buffer after 5,162 observations.
[Run df60a42a](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-df60a42a175a645a.json)
processed 5,695 observations. Sequence 5662 waited 2.453 s from REST
receipt to admission and 47 ms more to decision. All three attempts
requested 1,800 seconds, recovered FROZEN_READY and had zero pending
items. Sustained FIFO clearance and 30-minute acceptance remain open.

### Answer — Follow-up on local branch, stopped at user request

Branch codex/ticket-108-paper-shakedown, based on main 75ffa756.
After raw queue overflows d4ecedb1a72cadb2 and 8625a71ed95cc06e,
203b489d enabled a bounded 16-record Paper decoder handoff. Subsequent
attempts stopped on depth exhaustion (ae4e65d3df65d190), pending trade
overflow (76ae1d79b3106525 and fdc01ac92a0e42f0) and exchange-info
transport failure (157492b92e2e3286). ac3c65d8 bounds pending observations
at one REST page. Tests verified ordered handoff and refusal on item 1001.

[Run aac36acc](../../../analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-aac36accbfb0d400.json)
recorded 1653.828 active seconds, zero freshness pauses, 47,692 processed
observations, zero pending runtime items and FROZEN_READY recovery. It hit
500,000 source records including wire events. 4abfc571 separates the
1,000,000 source budget from the unchanged 500,000 runtime cap. All 59
launcher tests passed. The user requested stopping retry c4edc07212e8c623
after approximately 22 minutes. Process terminated without a final report
or verified shutdown. No 30-minute pass or merge claimed.

## Objective

Implement an additive, local-only `ENGINEERING_PAPER` profile that consumes
public Binance Spot market evidence, uses the canonical decision path and
durable Paper simulation, and emits explicitly non-qualifying engineering
evidence. Preserve the existing SQLite runtime and formal Research behavior.

## Authorized verification boundaries

The following is the target contract for the remaining work, not a claim that
the current implementation already provides every boundary:

- Validate new input shape, types, source, symbol, generation and sequence
  before effects commit; retain indexed duplicate prevention and per-input
  provenance at durable admission and processing.
- Reevaluate evidence age, clock skew, generation, epoch, venue conditions,
  operator controls and interlocks when used. Validate affected balances,
  reservations, accepted terms, fills, fees and allocation consistency before
  each economic transition commits.
- Accepted historical evidence is immutable under supported application writes.
  Complete history reconstruction, old-row hash verification and historical
  corruption detection occur at startup, recovery and an explicit audit
  boundary. A supported STOP is a current control change, not tampering.
- Establish stable run, configuration, policy and epoch identities once per
  immutable value/version and invalidate on change. Historical summaries
  belong on reporting/audit paths, not routine observation processing.

These boundaries do not relax production freshness or skew limits, permit
retimestamping, or apply a trade-age limit to a closed one-minute candle.

## Acceptance criteria

- [ ] An immutable typed profile binds `ENGINEERING_PAPER` to
      `NON_QUALIFYING`; neither serialized input nor caller/UI configuration
      can upgrade its authority.
- [ ] Profile, canonical strategy configuration, source/build/release, run,
      market-data generation, and simulator assumptions have deterministic,
      persisted identities; mismatches fail closed.
- [ ] The public connector preserves exact source payloads, timestamps,
      stream-scoped sequence identities, reconnect generations, and the
      documented Binance depth snapshot/diff continuity contract.
- [ ] Invalid, missing, stale, duplicated, reordered, or gapped source events
      produce explicit deduplication/incident/safety consequences. No
      cross-stream sequence comparison or fabricated continuity is accepted.
- [ ] Paper dispatch and simulated acknowledgement/fill/fee/base holdings/
      quote holdings consequences use the existing single-writer SQLite
      ingress/journal/projection/outbox contract and are exactly-once across
      duplicate delivery and restart.
- [ ] Reopen/crash recovery begins frozen and cannot automatically submit,
      resume, or reapply a simulated economic effect.
- [ ] C proves intent parity against the canonical decision path and exact
      accounting. If only the float-valued historical path is available, stop
      and report the blocker; do not implement a parallel approximate strategy.
- [x] Actual candidate-selection and formal handoff tests explicitly reject
      `ENGINEERING_PAPER`/`NON_QUALIFYING` evidence; formal positive-path
      semantics remain unchanged.
- [ ] No production/Testnet credentials, private account feeds, or executable
      venue-order transport are present in this profile.
- [ ] Focused route/runtime/property/restart tests exercise behavior, not only
      schema shape. Any E shakedown is separately authorized and reported as
      bounded evidence; no automatic six-hour operation is started.
- [ ] Ticket 29 and Ticket 30 incomplete criteria remain explicitly identified
      wherever acceptance depends on retention or recoverable-point cadence.

## Non-goals

- Formal candidate qualification, promotion, or live/Testnet operation.
- Azure provisioning, cloud mutation, or automatic run activation/resume.
- Replacing canonical execution/accounting or adding a second authoritative
  store.
- Marking Tickets 29–37 resolved or transferring their acceptance.

## Exact online producer checkpoint — 2026-12-03

Ticket 115's side-specific activation prices are merged into this branch. Read-only canonical, Paper/accounting, and SQLite reviews found no authoritative exact producer for ongoing strategy orders: the historical `GridStrategy`/`GridOrderIntent` path is float-valued, while `GridPlanEpoch` v2 covers exact static rungs but not ongoing sizing/filter/fill reactions. Accepted-order price/quantity and fill ingress are absent, and the allocation journal cannot join the runtime transaction through its current API. The acceptance criterion requiring a stop when only the float-valued historical path is available applies. No acceptance checkbox or Answer is changed; see `analysis-reports/azure-infra/reports/ticket108-exact-online-producer-blocker-2026-12-03.md`.

## Implementation record

Record the accepted profile identity, file ownership, focused test commands,
worker report/commit where applicable, negative admission evidence, unresolved
retention/recovery limitations, and coordinator acceptance in the initiative
report and this ticket's `Answer`.

### Progress checkpoint — 2026-12-01 23:42 UTC

- B's stateless acknowledgement adapter is committed as `0f510d2`; the
  initial-generation market-ingress foundation is committed as `626bee2`.
- The ingress slice persists and journals all three typed market-event forms,
  scopes source-event uniqueness by generation, migrates existing rows with an
  empty generation identity, and keeps accepted market events as no-ops.
- Focused verification: Ticket 21 runtime, Ticket 25 market data, and Ticket
  108 profile tests — **38 passed**; focused Ruff and `git diff --check` passed.
- This is not completion evidence for source continuity, stale/reordered event
  handling, Paper orders/fills/fees/holdings, canonical accounting, C parity,
  or a runtime start. Ticket 108 remains claimed and unresolved; no additional
  acceptance checkbox is marked and no `Answer` is added.

### Verification checkpoint — 2026-12-02 05:40 UTC

- Commit `aad516a` adds a Ticket 21 runtime integration test for
  `PaperModeAdapter`: the acknowledgement is admitted and journaled once,
  duplicate delivery is ignored, and reopen/recovery retains the accepted
  command and venue-order identity while ending in `FROZEN_READY`.
- Focused Ticket 21 runtime, Ticket 25 market-data, and Ticket 108 profile
  regressions: **39 passed in 11.11s**; focused Ruff and `git diff --check`
  passed.
- This proves the existing runtime acknowledgement path only. It adds no
  durable Paper order record, simulator state, fill, fee, holding, or canonical
  posting. Ticket 108 remains claimed and unresolved; no `Answer` or new
  acceptance check is added.

### Connector review checkpoint — 2026-12-02 06:16 UTC

- A returned commit `a9bb0988acc4d8c8af2ef90a9631d65bad872a16` and a worker
  report for Prompt 01. The report claims 22 focused fixture/fake-transport
  tests, Ruff, and formatting passed; the coordinator has not independently
  rerun those checks.
- Coordinator inspection and a read-only Luna review did not accept the
  connector. Findings include missing overlapping proof for planned Ticket 25
  rotation, an off-by-one depth bridge, absent exchange-event-time freshness,
  redirect following before route validation, and WebSocket handshake 429/418
  retry handling. Contract v3 / `AZ-DEC-011` now records the required
  semantics.
- A bounded remediation is in progress in the assigned A worktree. No
  acceptance checkbox or `Answer` is changed; the commit is not integrated.

### Connector remediation review checkpoint — 2026-12-02 08:26 UTC

- A returned remediation commit
  `cfd7acf086c755155b3b34637b2c55367fe7a881`. The coordinator independently
  ran the focused connector and Ticket 25 tests (**36 passed in 5.98s**),
  Ruff, format check, and `git diff --check`; all passed. Evidence is local
  fixture/fake-transport only.
- Coordinator probes found remaining blockers: an exact successor trade
  duplicate arriving after handoff is emitted from both generations; closing
  the consumer after its first record leaves the generation worker alive until
  its one-slot mailbox is drained; and trade IDs 1 then 3 are accepted without
  a missing-event incident. The second follow-up must verify documented
  per-stream sequence guarantees and must not infer BBO contiguity.
- The remediation is **not accepted** and is not integrated. A second bounded
  follow-up is active in the same A worktree. No acceptance checkbox or
  `Answer` is changed; Ticket 108 remains claimed and unresolved.

### Connector partial-integration checkpoint — 2026-12-02 09:25 UTC

- A's second follow-up, based on `cfd7acf`, is integrated only as a partial,
  isolated read-only connector through commits `508621f`, `fa5ddaa`, and
  `3a30967`; coordinator cleanup fix `ce4f06a` surfaces socket-close and
  reader-shutdown failures during consumer abandonment.
- Focused connector and Ticket 25 tests: **41 passed in 7.06s**. Focused Ruff,
  Ruff format, and `git diff --check fba07e7..ce4f06a` passed.
- Official Binance Spot documentation does not state that raw-trade IDs or
  book-ticker update IDs are contiguous. `continuity="proven"` therefore means
  bounded planned-handoff overlap only, not complete source delivery within a
  connection. Contract v4 and `AZ-DEC-012` record this limitation.
- Connector events remain outside Paper fill/accounting admission; the
  existing runtime market ingress stays a no-op. A deterministic fixture
  retaining IDs `[1, 3]` is not production evidence of source completeness.
- Ticket 108 remains claimed and unresolved. No acceptance checkbox or
  `Answer` is changed. Ask the user before assessing a separate documented
  public-data completeness/reconciliation mechanism; do not start C or a Paper
  shakedown until the source-completeness and managed-order prerequisites are
  met.

### Public-data completeness assessment — 2026-12-02

- The user authorized a bounded read-only source assessment only. Primary
  Binance sources and limitations are recorded in
  `analysis-reports/azure-infra/reports/ticket108-public-data-completeness-assessment-2026-12-02.md`.
- The assessment found documented aggregate-trade REST cursors and
  sequence-validated depth as candidates for separate design. It found no
  documented guarantee of complete raw-trade delivery, bounded REST database
  freshness, or complete archive coverage. A depth-derived BBO would remain
  bounded by known snapshot levels and require explicit event-time provenance.
- No implementation, Paper admission, code/test change, runtime operation, or
  live feed access was authorized or performed. Ticket 108 remains claimed and
  unresolved; no acceptance checkbox or `Answer` changed. Obtain separate
  approval before designing or implementing either candidate.

### Combined public-data design checkpoint — 2026-12-02

- The user authorized design-only follow-up for aggregate-trade reconciliation
  and depth-derived bounded BBO. The non-operative proposal is recorded in
  `analysis-reports/azure-infra/reports/ticket108-combined-public-data-contract-proposal-2026-12-02.md`.
- The proposal keeps aggregate trades distinct from raw trades, makes REST
  cursor overlap and freshness failure explicit, and limits derived BBO to
  sequence-validated, known snapshot levels. It does not establish complete
  raw-trade delivery or bounded REST freshness and does not amend contract v4
  or `AZ-DEC-012`.
- No code, Paper ingress/economic effect, public-network request, runtime, or
  Azure operation was performed. Ticket 108 remains claimed and unresolved;
  no acceptance checkbox or `Answer` changed. At that checkpoint, separate
  review and explicit implementation approval were still required.

### Accepted public-data implementation checkpoint — 2026-12-02 11:25 UTC

- The user explicitly authorized implementation of the combined
  REST-observed aggregate-trade/depth-derived-BBO path, accepting its stated
  limits. Contract v5 and `AZ-DEC-013` record the decision; required
  freshness/deadline/skew values must be explicit policy inputs with no
  invented defaults.
- The user confirmed three TDD seams: REST/`@aggTrade` reconciliation;
  snapshot/`DepthDiff` synchronization producing distinct derived-BBO
  observations; and SQLite runtime integration for durable effects,
  deduplication, and recovery. Implement and verify one vertical slice at a
  time.
- The implementation may not claim complete raw-trade delivery or bounded
  upstream REST freshness. Direct BBO and depth-derived BBO remain separate;
  BBO observations cannot create fills.
- `AZ-DEC-010` remains in force: exact canonical managed-order, epoch,
  rung/pair, assets, allocation, and lot context is required for Paper
  accounting. The current bootstrap intent does not provide it; do not infer
  or approximate these identities.
- This checkpoint updates no acceptance checkbox and adds no `Answer`.
  No code, test, public-network request, runtime operation, or Azure action has
  occurred yet. Ticket 108 remains claimed and unresolved.

### Aggregate reconciliation implementation checkpoint — 2026-12-02

- Implemented the standalone aggregate REST/`@aggTrade` reconciliation seam:
  typed grouped aggregate-trade facts, exact REST page provenance, explicit
  policy identity, inclusive bootstrap/recovery overlap, page-atomic
  validation, pending-event freshness/deadline handling, and bounded
  no-retry REST polling.
- Five focused modules passed **114 tests in 17.45s**. Focused Ruff check,
  format check, and `git diff --check` passed. Evidence and limits are recorded
  in `analysis-reports/azure-infra/reports/ticket108-aggregate-reconciliation-implementation-2026-12-02.md`.
- The local tests do not prove Binance source completeness or bounded upstream
  REST freshness. The primitives are not yet wired into the connector record
  loop or SQLite runtime. Depth-derived BBO and durable recovery remain
  unimplemented; no Paper economic effect, runtime start, live feed, Research
  change, or Azure operation occurred.
- Ticket 108 remains claimed and unresolved. No acceptance checkbox or
  `Answer` is changed. Next is the approved depth snapshot/`DepthDiff`
  synchronization seam, then additive SQLite integration with frozen recovery.

### Depth-derived BBO implementation checkpoint — 2026-12-02 13:24 UTC

- Implemented the standalone snapshot/`DepthDiff` state machine and distinct
  depth-derived BBO observation under contract v5 / `AZ-DEC-013`. The book
  enforces the snapshot bridge and every subsequent sequence advance, applies
  exact decimal levels within initial snapshot coverage, binds freshness policy
  into depth-generation identity, and emits an `E`-timed observation after
  every valid diff.
- Duplicate/conflicting/stale input, gaps, malformed levels/provenance,
  crossed/locked quotes, exhausted known coverage, and bounded-capacity
  failures fail closed and require a new snapshot/bridge. A snapshot alone
  emits no observation. Direct book ticker remains a distinct event.
- The complete `test_ticket108_binance_public.py` module passed **98 tests in
  7.41s**. Focused Ruff (excluding the existing unused `timedelta` import),
  changed-range Ruff format checks, and `git diff --check` passed. Exact
  commands and the whole-file formatter warning are recorded in
  `analysis-reports/azure-infra/EXECUTION-LOG.md` and the depth implementation
  report.
- This is deterministic local fixture evidence only. The book is not wired
  into the connector record loop or SQLite; no live feed, runtime, Paper
  economic effect, source-completeness claim, or operational evidence exists.
  Ticket 108 remains claimed and unresolved. No acceptance checkbox or
  `Answer` is changed.
- **Next:** add both approved typed source facts to the existing SQLite ingress
  and journal with additive identities/codecs and frozen recovery, keeping
  their processing non-economic.

### SQLite typed-ingress checkpoint — 2026-12-02 13:42 UTC

- The existing `SQLiteModeIsolatedRuntime` ingress and codecs now accept
  `MarketAggregateTrade` and `DepthDerivedBBOObservation`. All type-specific
  identities, aggregate trade IDs/range/flags, depth snapshot/update/coverage/
  derivation/source-payload provenance, and source times round-trip. The
  canonical event retains the exact raw source payload, and mismatched nested
  depth transport-generation identity fails closed.
- The shared source dedupe remains scoped by source system, stream, generation,
  and native key. Identical retries of both new types are idempotent; conflicting
  aggregate content on the same source identity is rejected. All five market
  event forms process as explicit no-ops; reopening and recovery reaches
  `FROZEN_READY`.
- Focused runtime, market-data, and public-data modules passed **123 tests in
  17.31s**. Focused Ruff check and `git diff --check` passed. Whole-file format
  checks still identify pre-existing formatting in the touched Python files;
  unrelated ranges were not reformatted. See
  `analysis-reports/azure-infra/reports/ticket108-sqlite-typed-market-ingress-2026-12-02.md`.
- The work is deterministic local test evidence only. It does not wire the
  connector record loop, establish source completeness, authorize live-feed
  access or runtime operation, or create Paper economic effects. Ticket 108
  remains claimed and unresolved; no acceptance checkbox or `Answer` changed.
- **Next:** keep the ingress non-economic and fail-closed. Establish whether
  the existing canonical runtime provides the exact managed-order, epoch,
  rung/pair, assets, allocation, and lot context before attempting C or Paper
  economic effects. Do not start a runtime or live feed.

### Connector-to-SQLite no-op ingress checkpoint — 2026-12-02

- Implementation commit:
  `7b2dc190077dba44476879dd839f6e627dc72069`.
- The aggregate reconciler/poller and depth-derived BBO book now emit typed
  records through the connector loop for the initial transport generation.
  Added `BinancePublicMarketDataRuntimeIngress` to bind the explicit policy and
  initial open generation to the existing SQLite runtime.
- A fake-transport integration regression admits both records, checks raw
  source/REST provenance, duplicate idempotency, explicit no-op processing,
  and reopen/recovery to `FROZEN_READY`. It also verifies depth observation
  delivery while REST is held. Focused runtime, market-data, and public-data
  tests: **130 passed in 18.54s**; focused Ruff passed, the three-file format
  check passed, and the staged diff whitespace check passed.
- Aggregate-enabled reconnect and planned rotation fail closed; source state
  is not restored across generations. The adapter has no production
  runtime/CLI/API call site. Results use local fixtures/fake transports only
  and do not establish source completeness, live freshness, runtime operation,
  Paper economics, or operational readiness.
- Ticket 108 remains claimed and unresolved. No acceptance checkbox or
  `Answer` changed. The exact canonical managed-order, epoch, rung/pair,
  assets, allocation, and lot context remains a prerequisite for C and any
  Paper economic effect; do not infer it.
- **Next:** keep the ingress non-economic and fail-closed. The user confirmed
  no existing authoritative online-runtime source joins the full identity set.
  Keep C and all Paper economic effects blocked; do not start a runtime or
  live feed.

### Canonical bootstrap-context blocker confirmation — 2026-12-02 15:35 UTC

- The user confirmed no existing authoritative online-runtime source supplies
  the complete managed-order, epoch, rung/pair, base/quote asset, allocation,
  and lot identity set in one bootstrap/runtime context.
- Partial contracts exist in `gridlab/src/gridlab/runtime/isolated.py`
  (`RuntimeSeed`, `ManagedCommandIntent`), `gridlab/src/gridlab/core/actions.py`
  (`GridOrderIntent`), `gridlab/src/gridlab/core/models.py`
  (`GridOrderProvenance`), and `gridlab/src/gridlab/accounting/allocation.py`
  (managed-order, lot, allocation, and paired-obligation evidence), but they
  are not joined into an authoritative online bootstrap context.
- Keep C composition and every Paper economic effect blocked. Do not infer or
  synthesize missing allocation, rung/pair, base/quote asset, or lot identities.
  This confirms `AZ-DEC-010`; no acceptance checkbox or `Answer` changed.

### Ticket 112 integration and focused verification checkpoint — 2026-12-03 10:48 UTC

- The resolved Ticket 112 implementation is now available in the isolated
  Ticket 108 worktree. Local integration tip
  `e2dba3af9e13aa627b6985c7d6a7d958e867d46f` was merged normally as
  `4518016329989564a2299601a016e8b3edf43e98`; no push or reverse merge
  occurred. See
  `analysis-reports/azure-infra/reports/ticket108-ticket112-integration-and-runtime-parity-2026-12-03.md`.
- Ticket 112's side-aware venue-price normalization and strict accepted
  paired-price contract are focused-verified from the integrated source. This
  removes the Ticket 112 dependency, but does not create an online producer.
  `RuntimeSeed.active_epoch` carries `GridPlanEpoch`, while
  `GridStrategy` emits float-valued `GridOrderIntent`s from its own plan
  identity. `ManagedCommandIntent` lacks rung/pair/lot/obligation provenance,
  and `CanonicalOnlineOrderIntentV1` remains test-constructed with no outbox
  producer. Do not bridge these by float conversion, price matching, or
  inferred identities.
- `GridProjectionAccounting` still marks partial grid fills unavailable as
  `partial_grid_fills_are_not_supported`; cumulative partial-fill tests for
  `AllocationProjection` do not establish runtime support. Preserve the
  distinctions between accepted order, partial/complete fill, outstanding
  obligation, bound paired order, completed cycle, computed zero, and
  unavailable cycle evidence.
- The focused integration regressions for venue prices, allocation and paired
  binding, epoch transitions, cancellation/reconciliation, Paper fee/holding
  behavior, ingress, runtime replay/recovery, and non-qualifying authority
  passed. No runtime, public feed, credentials, Paper economic effects, Azure
  action, holdout access, push, or reverse merge occurred.
- Keep Ticket 108 claimed and unresolved. Preserve the placement guard and
  no-op ingress; C and every Paper economic effect remain blocked pending
  explicit approval of the proposed shared exact plan/intent contract in
  `analysis-reports/azure-infra/reports/ticket108-ticket112-integration-and-runtime-parity-2026-12-03.md`.
  Tickets 109–111 remain blocked. No acceptance checkbox or `Answer` changed.

### Independent review and fast-profile checkpoint — 2026-12-03 11:23 UTC

- Independent Standards and Spec reviews used `gpt-6-luna` and reviewed the
  diff from `74f4ec1ebb78abfedac278b87d19acfd0dc8e46d` through the Ticket 112
  source integration and parity-record checkpoint. The report now records its
  model, worktree, ownership, source revisions, and review/verification
  metadata.
- The Spec review found that `GridStrategy._candidate_plan` leaves the
  activation rung at `side=None`, while `_react_to_fills` may use that rung
  for a paired SELL. In the existing unaligned test, reference price `100.2`
  and tick size `1.0` yield activation/paired-sell price `100.0`, whereas
  sell-side quantization of the original price is `101.0`. This appears to
  conflict with Ticket 112's side-specific-rounding requirement. No
  implementation or test change was made; do not treat the current online
  price contract as approved for this case.
- `tools/verify.py --profile fast` exited 1 in 1.8s. The version contract
  passed in 0.4s; architecture checking failed in 1.4s on a new
  `process_global_mutable_trading_state` finding for
  `gridlab.execution.exchange_rules: module-level mutable _INCREMENT_EPSILON`.
  The pytest stage did not run. The architecture scanner treats general call
  expressions as mutable; `Decimal` is immutable, but no exemption or rule
  change was made.
- `git diff --check` passed. `tools/verify.py --profile docs` exited 1 in
  29.3s at `tools/check_quality_baseline.py --static`, reporting formatting,
  lint, and typing findings across dozens of files outside this documentation
  update. No unrelated source files were changed or mass-fixed.
- Keep Ticket 108 claimed and unresolved. Preserve the placement guard,
  no-op ingress, and permanent `NON_QUALIFYING` authority. Do not implement
  the proposed context bridge or any Paper economic effect until the
  activation-rung contract is clarified and the operator approves the
  resulting design. No acceptance checkbox or `Answer` changed.

### Exact Paper economic checkpoint — 2026-12-04

- The branch is synchronized with integrated Ticket 117 via merge `5a3730a`;
  Ticket 115 is already integrated. The preceding 2026-12-03 price/producer
  holds are historical. The exact Ticket 117 producer is now adapted to a
  v2 provenance-bearing runtime command, but no authoritative live decision
  trigger has been accepted.
- Commits from `2a823ea` through `da8f2fa` add same-transaction explicit
  allocation funding, full exact order-intent retention, an immutable
  Engineering Paper execution policy, exact Paper accepted terms, pure
  canonical accepted-order and full-fill posting builders, source policy
  provenance, a strict Paper snapshot codec, a bounded connector runner, and
  a fail-closed v2 dispatch interlock. See
  `analysis-reports/azure-infra/reports/ticket108-paper-economic-checkpoint-2026-12-04.md`
  for exact boundaries and commit IDs.
- Combined focused Ticket 108/Ticket 21 runtime tests, focused Ruff, and diff
  checks passed. They use local fixtures/fake transports. The attempted
  synthetic `aggTrades` initial-order trigger was removed after review:
  real REST ingress uses `aggTrades-rest`, and the seed's static
  `SafetyEvaluation` cannot be reused as current market-time authority.
- Ticket 108 is still **claimed, unresolved, and non-operating**. V2 Paper
  dispatch remains intentionally blocked. No simulated order, fill, fee,
  balance, paired-cycle, or adaptation economic effect has run through the
  online SQLite writer. No runtime, public feed, credentials, Azure action,
  push, reverse merge, or formal qualification occurred. No acceptance
  checkbox or `Answer` is changed.
- The next design/approval seam is a versioned, explicitly non-qualifying
  Paper-local execution-state safety evidence variant; the current canonical
  safety evaluator otherwise requires a private stream and freezes a
  public-only Paper run. The reviewable design-only contract is in
  `analysis-reports/azure-infra/reports/ticket108-paper-local-safety-contract-proposal-2026-12-04.md`.
  Do not synthesize a healthy private feed or relabel
  `RuntimeSeed.safety` as current. After explicit policy approval, implement
  current safety derivation, transactional acceptance/snapshot/fill/reaction,
  frozen recovery, and a bounded local shakedown. Ticket 29 retention and
  Ticket 30 automatic backup cadence are still incomplete.

### Current implementation handoff — 2026-12-04

- The operator subsequently authorized the Paper-local safety policy and the
  completion of this ticket. Ticket 117 and Ticket 60 are integrated; the
  earlier approval and float-only producer holds above are historical.
- Source-bound market policies, explicit local capital policy, an atomic
  initial allocation/Paper snapshot, a durable initial risk baseline, and
  pure decision, acceptance, fill and safety builders are implemented. The
  pure builders do not themselves establish trusted persisted inputs or make
  Paper economic effects. Current `process_next` integration, atomic accepted
  orders/fills/postings, continuous decisions, and recovery verification for
  those effects remain to be implemented and tested.
- The runtime does not have verifiable current control-path evidence. An
  automatic approval review rejected a proposed caller-asserted gateway
  heartbeat admission because same-process callers could forge a healthy
  receipt; it prohibited an indirect bypass. Keep the safety gate closed.
  The existing gateway has no protected runtime-verifiable transport. The
  canonical control-path definition concerns authenticated venue operations;
  the operator SSH path alone does not establish that capability. A safe,
  explicit non-qualifying Paper-local control policy and verifiable evidence
  boundary still need to be established before integration.
- Pure safety helpers accepting caller-provided evidence require authoritative
  transactional validation before use. New-run durable recovery remains
  required; the operator has said development-stage backward compatibility is
  unnecessary. This does not grant qualifying authority or permit real orders.
- Ticket 108 remains claimed and unresolved; do not mark acceptance complete
  or merge it until the remaining implementation and verification are complete.

### Current implementation checkpoint — 2026-12-07

- The earlier 2026-12-04 handoff is superseded by the current implementation:
  Ticket 117's exact strategy producer is consumed by the online runtime;
  accepted orders, full fills, allocation postings, fees, balances, adaptation
  decisions, snapshots, and recovery are integrated through the SQLite writer.
- The local launcher is fixed to a 30-minute maximum BTCUSDT Engineering Paper
  run with 0 BTC and 100 USDT of explicitly virtual quote holdings, a 100 USDT
  capital envelope, 10 USDT fixed quote order principal, quote-only simulated
  fees, and public unauthenticated Binance market data. It requires the explicit
  `--confirm-start` operator action, starts from live exchangeInfo venue rules,
  and fails closed on source-generation, freshness, accounting, or recovery
  mismatches. It has no private credentials or venue-order transport.
- The combined focused Ticket 108, 21, 25, 26, allocation-persistence and
  safety-posture run passed **557 tests** after the final code changes. Ruff
  passes across 92 changed Python files; six files already failed formatting at
  the `main` baseline were left as-is. The fixture suite does not establish
  live operation.
- The first public startup attempt at source revision `d8cbdf4` aborted before
  runtime initialization. Three bounded read-only Binance samples measured the
  newest aggregate trade from 429–553 ms ahead of local receive time and the
  server clock from 1.194–1.213 s ahead at request midpoint. Windows time
  resync was denied by the execution environment. The samples and policy
  rationale are in
  `analysis-reports/engineering-paper/reports/ticket108-public-clock-diagnostic-2026-12-07.json`.
  The failed startup is retained at
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-08be6c6aa3729c75.json`;
  it records zero orders, dispatches, fills, or Paper effects.
- The fixed launch policy now allows at most 750 ms future timestamp skew and
  1.5 s measured local clock skew based on those observations. The 3 s maximum
  source-age bounds, 5 s reconciliation deadline, stream identity checks, and
  no-gap inference rule are unchanged. Aborted connector cleanup closes the
  iterator without draining more buffered market events.
- The bounded public-data shakedown and its persisted evidence report remain
  required before acceptance can be marked complete. Ticket 29 retention and
  Ticket 30 automatic backup cadence remain separate, incomplete criteria.

### Bounded depth-bootstrap pump — 2026-12-07

- The second public startup attempt, at `ef22a27`, aborted before runtime
  initialization because all WebSocket streams accumulated in the bounded
  queue while the synchronous REST depth snapshot request was pending. The
  persisted attempt report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-567ca329b7290d84.json`;
  it records zero orders, dispatches, fills, and Paper effects.
- The connector bootstrap now requests the snapshot concurrently while it
  consumes the bounded queue. Non-depth events retain their exact source
  payload, receive time, generation, and stream-scoped identity and can be
  emitted before the snapshot record. Depth diffs remain held and counted
  against the same 256-frame / 2 MiB limit until an exact
  `U <= lastUpdateId + 1 <= u` bridge is proven, then replay in source arrival
  order. Closed Klines are held until after the accepted snapshot so Paper
  adaptation warmup never consumes a pre-snapshot candle. Freshness limits,
  retry bounds, depth sequence checks, and fail-closed overflow remain in
  force.
- There is no global total order contract across independent Binance stream
  types during initial snapshot bootstrap. Their receive timestamps and
  stream-scoped sequence identities remain authoritative; consumers must not
  infer cross-stream sequence continuity or completeness from record delivery
  order. This is consistent with the existing no-cross-stream-comparison rule.
- Engineering shakedown, focused final verification, and the final acceptance
  decision remain pending. Do not mark Ticket 108 resolved until those steps
  complete; Ticket 29 retention and Ticket 30 automatic backup cadence remain
  separate, incomplete criteria.

### Snapshot-covered depth bootstrap — 2026-12-07

- The next public startup attempt, at source revision `d6d2e67`, reached Binance
  but aborted during public warmup. Its retained report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-3710ccb8565aea8e.json`.
  Binance had delivered a depth update whose final sequence was already covered
  by the subsequently fetched REST snapshot. The connector incorrectly emitted
  this expected prefix condition as `STALE_DEPTH_BEFORE_SNAPSHOT`, causing
  startup to reject an otherwise valid generation before runtime initialization.
- Bootstrap now freshness-validates all depth frames, including snapshot-covered
  frames, before classifying them. It releases and counts only the valid prefix
  with final update IDs at or below `lastUpdateId`, then replays the exact bridge
  and later frames in arrival order. Stale covered frames still fail closed;
  post-bridge duplicates/regressions and sequence gaps remain errors.
- `BinanceCaptureMetrics.snapshot_covered_depth_frames` records the number of
  validated frames superseded by the snapshot. No frame is silently admitted as
  new book liquidity, and the existing queue/frame/byte bounds are unchanged.
- Focused red/green regression evidence: the prior incident expectation failed
  before the fix; after the fix the snapshot-bridge regression, stale covered
  frame regression, and stale bridge-frame regression pass. The full public
  connector and Paper launcher test modules also pass.
- Another public warmup attempt and final Ticket 108 acceptance remain pending.
  No runtime or Paper economic effect has started from this checkpoint.

### Preserve WebSocket receive monotonic provenance — 2026-12-07

- The next public startup attempt, at source revision `b082479`, also aborted
  before runtime initialization. Its retained report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-33781e7e95a418bd.json`.
  The aggregate reconciler failed closed with
  `AGGREGATE_RECONCILIATION_UNVERIFIED: aggregate-trade monotonic observation
  time regressed`; no orders or economic effects were created.
- The connector captured each frame's monotonic receive time, but the
  aggregate observation pipeline discarded it and timestamped the event when
  the consumer processed it. Because the REST poll runs asynchronously, a REST
  response can complete before a buffered WebSocket frame is processed. Mixing
  the later consumer time with the earlier REST response time made valid source
  chronology appear regressed.
- The internal generation event now preserves the exact frame receive
  monotonic sample and passes it into aggregate reconciliation. This does not
  clamp clocks or relax the regression check: a genuinely newer pending frame
  than a REST response still fails closed. A deterministic regression covers
  a frame received at monotonic 2.0, processed at 3.0, and a REST response at
  2.5; reconciliation remains locally ready only when checked against the
  actual receive sample.
- Public startup and the bounded engineering shakedown remain pending. No
  runtime or Paper economic effect has started from this checkpoint.

### Extend the bounded initial BBO coverage — 2026-12-07

- The next public startup attempt, at source revision `1d9256b`, reached the
  valid snapshot bridge but stopped during warmup when a live depth diff
  exhausted one side of the known-level BBO book. Its retained report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-de6aa5b103c60e8f.json`.
  The read-only connector diagnostic showed the 100-level snapshot covered bids
  from 46,962.00 down to 46,940.33 USDT and asks from 46,962.01 up to 46,983.91
  USDT; the public book moved beyond the known bid levels during warmup. This
  was a correct fail-closed response to insufficient snapshot coverage.
- The local Paper profile now requests the maximum supported bounded snapshot
  of 1,000 levels per side, still subject to the existing 2 MiB response cap.
  The book continues to admit BBO only within exact levels returned by that
  snapshot and sequence-validated diffs; exhaustion beyond those levels still
  fails closed. No synthetic levels or out-of-coverage BBO are introduced.
- A Paper profile test asserts the 1,000-level snapshot and unchanged 256-frame,
  2 MiB queue and 2 MiB snapshot bounds. Public startup and the shakedown remain
  pending; no runtime or Paper economic effect has started from this checkpoint.

### Separate snapshot and tracked-book bounds — 2026-12-07

- The next public startup attempt, at source revision `3904dd0`, used the
  1,000-level snapshot request but stopped during warmup when sequence-valid
  updates expanded the in-range book beyond 1,000 tracked levels on a side.
  The retained startup report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-d16a3de8e69357f5.json`.
  The earlier implementation incorrectly reused the REST snapshot maximum as
  the dynamic book-state maximum, so ordinary new levels inside known price
  coverage exhausted the storage bound.
- The connector now keeps the REST snapshot cap at 1,000 levels and gives the
  continuously updated book a separate fixed limit of 4,096 levels per side.
  Its identity binds that tracked-level limit. The book still refuses to emit a
  BBO outside the original snapshot's known price coverage and fails closed if
  4,096 tracked levels are reached; it neither trims unknown levels nor
  invents replacements.
- Deterministic regressions prove that a new bid and ask inside known coverage
  are admitted through a reduced test cap, that exactly 4,096 levels per side
  remain valid, and that level 4,097 fails closed. The full public connector
  test module passes (117 tests); the combined runtime/Paper/accounting/recovery
  set passed 562 tests before the additional maximum-boundary assertion.
  Public startup and the shakedown remain pending; no runtime or Paper economic
  effect has started from this checkpoint.

### Drain REST completion before handling the next source record — 2026-12-07

- The next launch attempt, at source revision `f4e3235`, again stopped before
  runtime initialization with aggregate reconciliation reporting a monotonic
  observation regression. Its report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-462761c02dcbc681.json`.
  The earlier source-time propagation was correct; the record loop could still
  receive a buffered frame while an asynchronous REST future completed after
  the preceding loop tick, then process that frame before draining the now
  completed REST result.
- The connector now waits for the worker result first and ticks the observation
  pipeline immediately afterward, before handling that record. This orders any
  completed REST result ahead of events received before that completion; if the
  request is still in flight, event receive monotonic time remains the pending
  anchor and a later response must be newer. No monotonic regression check or
  deadline has been weakened.
- A deterministic record-loop regression failed before the ordering change and
  passes after it, proving the pipeline tick runs after the market record is
  received and before that record is observed. Public startup and the shakedown
  remain pending; no runtime or Paper economic effect has started.

### Align source freshness with the validated clock bound — 2026-12-07

- The next launch attempt, at source revision `ff46013`, reached public
  WebSocket warmup but failed closed before runtime initialization because a
  Binance depth event's `E` timestamp was 0.751 seconds ahead of local receive
  time, one millisecond beyond the configured 0.750-second source-event bound.
  The preserved report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-9e8d0740b214e4d9.json`;
  it records zero runtime initialization, dispatches, managed orders, or fills.
- The same launch already applied the explicit public server-clock check with a
  1.5-second maximum, based on the earlier three server-time samples measuring
  1.194–1.213 seconds of local clock skew. The 0.750-second event bound was
  stricter than that validated clock policy and rejected an event timestamp
  that was within the validated clock-skew cap. Event future-skew checks now
  use the same explicit 1.5-second cap;
  independent three-second maximum-age checks, source reconciliation, and
  clock-safety validation remain unchanged.
- The failure report also exposed an evidence bug: pre-runtime failure JSON
  hard-coded `operator_start_confirmed=false` even when the explicit
  `--confirm-start` gate had been passed. New reports now persist the actual
  confirmation state. Earlier reports are retained unchanged.
- The one-millisecond boundary and confirmation-report regressions are covered
  by focused tests. Another bounded public warmup is required before runtime
  start and Paper evidence can be evaluated.

### Keep the live market-frame queue bounded under measured load — 2026-12-07

- The next launch attempt, at source revision `439d997`, ran for 56.1 seconds
  before startup failed closed on `BACKPRESSURE_OVERFLOW`. The preserved report
  is `analysis-reports/engineering-paper/reports/ticket108-paper-startup-a9ecc52d6a2aea17.json`.
  The receiver observed 11,511 frames; the 256-frame count cap filled at
  55,502 queued bytes, well below the independent 2 MiB byte cap. No runtime,
  dispatch, managed order, or fill was created. The corrected report also
  confirms `operator_start_confirmed=true`.
- Raise only the Engineering Paper launcher's frame-count limit to 1,024. The
  2 MiB total queue cap, 256 KiB single-message cap, three-second event/receive
  freshness gates, sequence validation, and aggregate reconciliation remain
  unchanged. At the observed average of about 205 frames per second, the larger
  count cap provides roughly five seconds of burst headroom; any stale records
  still fail the existing source-freshness checks before admission/effects.
  Held depth frames are rechecked against monotonic receive age before they can
  establish the snapshot bridge or be replayed, including snapshot-covered
  frames.
- A focused configuration regression failed at 256 and passes at 1,024. This
  bounded queue adjustment does not establish that the consumer can sustain
  Binance peak load; the next live attempt must demonstrate warmup and the
  bounded runtime without overflow or stale-source refusals.

### Match record ceilings to the observed public feed — 2026-12-07

- The next launch attempt, at source revision `f4e5500`, stopped during public
  warmup after 86.3 seconds because it reached the 20,000-record cap before
  collecting five contiguous closed one-minute candles. Its report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-25c6c6380467cbe1.json`;
  it records 10 minutes as the separate warmup time ceiling, the explicit
  `--confirm-start`, and zero runtime initialization or Paper effects.
- The observed warmup consumption rate was about 232 connector records per
  second. At that rate the existing 50,000 active-record cap would stop a
  requested 30-minute run after roughly 3.6 minutes. Raise the still-finite
  warmup record cap to 150,000 and active-run record cap to 500,000. The
  10-minute warmup deadline and 1,800-second active runtime deadline remain
  unchanged. The active ceiling supports about 36 minutes at the latest
  observed rate, so the 30-minute timer is reached first under similar load.
- These are record-count limits, not a per-run SQLite byte quota. The source
  message cap, 2 MiB market buffer, 4,096-item/32 MiB pending ingress limits,
  and 128 MiB minimum free-disk guard remain in force; the disk guard freezes
  below its floor but does not cap final database size. The completed
  shakedown report must show the database size and whether the stop came from
  the requested time budget or a safety/record limit; no extension is implicit.
- The regression now checks the explicit warmup/runtime record ceilings. A new
  public launch is required before judging whether the bounded limits cover the
  intended 30-minute run.

### Close the discarded warmup generation at its explicit stop boundary — 2026-12-07

- The next launch attempt, at source revision `f8c4173`, ran for 4m48s and
  reached warmup teardown, but failed before runtime initialization with
  `DEPTH_DERIVED_BBO_STALE: depth diff receive time is stale`. Its report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-8109f14fc0f29416.json`;
  it records explicit start confirmation and zero runtime, orders, dispatches,
  or Paper effects.
- The warmup has already collected five exact, contiguous closed Klines and
  uses them only to derive the canonical initial adaptation plan. Its public
  generation is stopped and discarded before the runtime opens a fresh
  generation. During this explicit stop, the connector flushes and validates
  aggregate REST reconciliation; an unconditional final BBO freshness check
  then treated the naturally aging, discarded book as a live failure.
- The first correction skipped the terminal depth-freshness check in `finish()`
  for `STOP_REQUESTED`, while retaining it for ordinary closure and planned
  rotation. A retry exposed an earlier periodic `tick()` check in the receive
  loop: the stopped warmup generation naturally aged while its close was
  draining REST. The connector now also skips only tick-time BBO freshness
  while the caller's stop event is set. Aggregate freshness and REST
  reconciliation continue; admitted-event freshness, BBO admission checks,
  depth bridge/sequence validation, normal periodic checks, and healthy-capture
  closure requirements remain in force.
- The stopped warmup generation is not passed to the runtime and produces no
  market effects. Runtime startup obtains a separate fresh public generation.
  A connector regression distinguishes stopped-loop ticks from ordinary
  operation; a pipeline regression confirms aggregate freshness still runs
  when stopped-loop depth freshness is skipped.

### Keep exchange-rule lookup bounded to the selected market — 2026-12-07

- The next launch passed warmup teardown: the stop-requested generation closed
  `HEALTHY` after 77,416 observed frames, with 77,276 retained. It then failed
  in `public_safety_and_plan` because the safety-source response exceeded its
  2 MiB policy limit. The attempt report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-fee51e37254e7c3e.json`;
  runtime initialization, database creation, orders, and Paper effects remained
  zero.
- Source inspection showed the safety collector requested unfiltered
  `/api/v3/exchangeInfo`, although the run needs rules for one fixed symbol.
  Binance documents the optional `symbol` parameter on this endpoint. The
  collector now requests `/api/v3/exchangeInfo?symbol=<validated symbol>` and
  the fixed-host transport accepts only that exact bounded query shape; the
  response cap stays at 2 MiB. It still validates the returned symbol and
  assets and preserves raw response provenance. See the [official Binance Spot
  REST API documentation](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md#exchange-information).
- Fake-transport tests verify the symbol-scoped request, the fixed Binance
  route, and rejection of unfiltered, duplicate-query, time-query, and foreign
  host paths. No network test substitutes for a later real public-data
  shakedown.

### Keep the live BTCUSDT plan inside canonical cycle economics — 2026-12-07

- The next bounded attempt passed healthy market warmup and the symbol-scoped
  exchangeInfo lookup, then the canonical initial-epoch gate refused the plan.
  The report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-694777fdd66b5bec.json`;
  it records no runtime initialization, database, orders, or economic effects.
- The old refusal text listed every reached gate's reason, including passed
  gates, which obscured the actual failing gate. Startup now reports only
  non-passed gate names and reasons. A BTC-price-scale regression uses the
  same exact tick/step shape as the BTCUSDT venue-rule fixture and proves the
  revised configuration clears capital, lot, and fee-aware adjacent-cycle
  checks without changing canonical admission logic.
- The bounded Engineering Paper preset is now 3 rungs, `100 USDT` fixed quote
  principal per order, `500 USDT` maximum virtual quote allocation, `25 USDT`
  fee reserve, `2.5%` normal half-width and `3%` high-volatility half-width
  (still capped at `3%`). The virtual starting holdings are `0 BTC / 500 USDT`.
  This retains the five-minute regime-aware adaptation policy and the canonical
  maximum-width limit; it does not mark the configuration as a research
  candidate or waive economic gates.
- Focused connector tests prove an explicit stop skips only terminal depth
  freshness while ordinary closure still checks it; the pipeline-level test
  pins the flag behavior. Another public shakedown is required.

### Keep the clock check within the existing skew policy — 2026-12-07

- The latest runtime-start attempt stopped before runtime initialization when
  `data-api.binance.vision/api/v3/time` measured beyond the declared 1.5-second
  clock-skew limit. The preserved report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-814c856388ca0bce.json`;
  it records no runtime identity, orders, fills, or Paper effects.
- Windows Time showed its last domain synchronization was about 11.5 hours
  old. A resync through both `w32tm` and the existing scheduled task was denied
  by Windows permissions, so this work does not change the host clock or the
  1.5-second policy.
- The fixed safety transport now uses only the unauthenticated public
  `https://api.binance.com/api/v3/time` route for server-clock evidence.
  `exchangeInfo`, all market data, and WebSocket traffic remain on the
  market-data-only `data-api.binance.vision`/public-stream routes. The time
  request has no credentials, and the transport still allows only the exact
  time and symbol-scoped exchangeInfo paths, rejects redirects, and pins the
  returned host/path. No order endpoint or private API capability is added.
- The previous failing behavior was reproduced by two focused regression
  assertions; after the route change, the safety-source, clock/venue, and
  current-safety modules passed (39 tests). Five launch/safety-focused modules
  also passed. Ruff check and formatting passed. A direct, read-only call
  through the production safety collector measured 1.419 seconds against the
  unchanged 1.500-second cap (667 ms request); no runtime was started by this
  probe. A clean committed-source public shakedown is still required.

### Bind the clock endpoint through durable runtime ingress — 2026-12-07

- The first clean-source launch using the new time route completed public
  WebSocket warmup and initialized the SQLite Paper runtime, then failed closed
  at safety evidence admission. The report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-shakedown-fa06a42e5356935a.json`.
  The runtime received zero market observations, dispatched no commands, and
  recorded no managed orders or fills. Its only ingress/journal/posting batch
  is the explicit initial allocation admission; the outbox is empty. The
  startup Paper snapshot remains `NON_QUALIFYING`, and recovery reported
  `FROZEN_READY` with no replay.
- The remaining rejection came from the runtime's separate endpoint allowlist
  in safety admission, ingress decoding, and journal replay, which still
  expected the old data-api time URL. These checks now consume the same exact
  `BINANCE_PUBLIC_SERVER_TIME_ENDPOINT` constant as the safety collector and
  clock/venue adapter. The exchangeInfo endpoint remains pinned to the
  data-api market-data host.
- The durable safety-ingress tests failed at the new endpoint before this
  correction and pass after it, including dedupe, strict decode, reopen, and
  frozen recovery checks. A new clean-source live shakedown is required; the
  failed run is retained as a no-effect startup artifact.

### Preserve strict freshness under measured queue load — 2026-12-07

- The first active-run attempt at source revision `9596a14` processed public
  Binance data, then failed closed when the latest reconciled aggregate trade
  reached 3.989 seconds of age against the unchanged 3-second freshness limit.
  It admitted and journaled 61 reconciled aggregate trades and 12 bounded
  depth-derived BBO observations, but dispatched no Paper orders and created no
  fills or fees. Its report and SQLite database are preserved. A read-only
  timing audit found trade-to-ingress delay growing to 5.681 seconds while the
  final ingress-to-journal delay was 49 milliseconds.
- A five-sample, alternating public endpoint comparison found lower request
  RTT for `api.binance.com`, but no lower mapped event age; it does not explain
  the local multi-second admission backlog. The selected public market-data
  endpoint and all policy limits remain unchanged.
- The runner now buffers at most eight already validated aggregate-trade or
  depth-derived BBO observations and admits/processes them in order through the
  existing `SQLiteModeIsolatedRuntime`. Each item keeps its own identity,
  timestamp, deduplication and backpressure checks; batch exceptions roll back
  atomically, normal capacity refusal commits only the accepted prefix, and
  dispatch remains outside the processing transaction. BBO observations remain
  non-liquidity evidence. A non-aggregate event cannot create a durable order
  refusal merely because no eligible aggregate fill observation is available.
- The durable shakedown report now derives admitted/processed counts, generation
  identity, dispatch attempts, and event age at REST response, SQLite ingress,
  and journal commit from persisted rows. It records startup warmup separately
  from active runtime and uses nearest-rank p95. Runner counters that were not
  returned are recorded as unavailable, not as false zeroes.
- The complete focused Ticket 108 selection passed:
  `python -m pytest gridlab/tests -k ticket108 --ignore=gridlab/tests/test_ticket108_engineering_profile.py -p no:cacheprovider -q`.
  Ruff lint, changed-file format checks, and `git diff --check` passed. Two
  read-only Luna review axes found no remaining issue after correcting the p95
  calculation and removing duplicate runtime measurement.
- The requested complete baseline gate was attempted, but its static quality
  stage failed on repository-wide formatting/typing baseline findings outside
  the changed hunks (including pre-existing line-based findings in runtime
  modules). The directly changed Python files pass Ruff lint and formatting;
  the complete gate is not claimed as passed. The source change is committed
  before a new 30-minute public-data Paper shakedown. No new Paper session has
  started from this checkpoint, and no acceptance checkbox is changed.

### Short Paper diagnostic — 2026-12-07

- The first 60-second diagnostic stopped during public-data warmup, before
  runtime initialization. Binance's frame queue reached its 1,024-frame count
  cap at 196,898 bytes, below the unchanged 2 MiB byte cap. The report is
  `analysis-reports/engineering-paper/reports/ticket108-paper-startup-f723530b90d2a23c.json`;
  the launch log is
  `analysis-reports/engineering-paper/reports/ticket108-paper-diagnostic-2026-12-07-90872da.log`.
  No SQLite run database, Paper order, fill, fee, or real order was created.
- Raise only the Engineering Paper frame-count ceiling to 8,192 while retaining
  the independent existing byte cap. The 256 KiB
  single-frame cap, 2 MiB total-byte cap, freshness policy, clock-skew policy,
  and depth/aggregate validation remain unchanged. The focused configuration
  regression failed at 1,024 and passes at 8,192; Ruff and formatting checks
  for the changed source/test pass.
- The failed report was produced by the pinned venv's installed package and
  landed under `.venv`; it has been copied into the report directory above. The
  next local diagnostic will set `PYTHONPATH=gridlab/src` so it executes the
  committed worktree source and writes evidence under the repository root.
  Next: commit this one measured bound adjustment, then retry one 60-second
  diagnostic. Do not start the final 30-minute session until warmup and the
  active runtime both pass.

### Continuation checkpoint — 2026-12-07

- At `d608b75`, the default launcher uses 1,024 buffered frames and a
  three-second aggregate REST response limit. The untracked `ef521a...`
  shakedown used diagnostic overrides of 8,192 frames and five seconds.
  Both `0b1f...` and `ef521a...` processed market observations but had no
  durable START; neither demonstrates active Paper throughput.
- Both runs journaled `opening_snapshot_changed` baseline refusals after
  aggregate trades reached the simulator before the first depth observation.
  The local correction preserves the simulator's aggregate sequence and
  dedupe state while checking it against the durable, source-bound aggregate
  journal and snapshot transition. Opening holdings and the absence of orders
  and fills are still required. Focused tests cover the observed ordering,
  journal tampering, duplicate delivery, and frozen recovery. The correction
  is not yet committed or live-verified.
- An independently paced, file-backed local Paper fixture with three
  acknowledged synthetic orders showed queue growth at 50 and 150 offered
  observations/second and stopped on stale depth valuation. It excluded
  WebSocket capture and actual REST reconciliation and had no fills or fees.
  Processing batches dominated admission batches; profiling shows repeated
  identity/projection work and full historical ingress decoding. This does
  not establish which stage caused the earlier live overflow.
- The launcher's `active_runtime` measurement starts before durable START and
  ends after runner recovery; it cannot establish a full 30-minute operating
  interval. Its timer likewise starts before START. Both this boundary and the
  measured consumer overload remain blockers for the requested acceptance.
- Focused startup, connector, Paper economics, and recovery selection: 229
  passed; focused Ruff and formatting passed. No new public runtime or
  30-minute session was launched. Ticket 108 remains claimed and unresolved;
  no acceptance checkbox or Answer has been added. Ticket 29 retention and
  Ticket 30 automatic backup cadence remain incomplete.
- Detailed evidence and limits are recorded at
  `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\analysis-reports\copilot-findings\ticket108-continuation-2026-12-07.md`.

### Consumer and baseline continuation — 2026-12-07

- Review found that the local pre-baseline fix accepted a modified transition
  when its transition fingerprint was recomputed. The baseline now verifies
  the journal projection binding and replays the source-bound pre-baseline
  aggregate observations from the opening simulator state, checking every
  snapshot identity and the final persisted snapshot. A rehashed unjournaled
  snapshot and a rehashed modified transition are refused; START, deduplication
  and frozen recovery remain covered by focused tests.
- Current-safety processing reuses the already validated projection within
  `process_next` and retains at most four selected raw ingress facts within a
  single batch transaction. Before reuse, a digest over the complete raw
  historical prefix detects mutations and forces revalidation. The state is
  discarded on transaction completion or rollback; recovery and the next
  transaction reconstruct it. The history is still scanned and hashed, so
  long-history cost is not eliminated.
- The reproducible offline diagnostic is `tools/ticket108_consumer_probe.py`.
  With the existing independently paced five-aggregate-to-one-depth fixture
  at 50 observations/s, 100 were offered at 50.56/s and processed at 19.48/s
  before recovery. The queue peaked at 56, had 52 queued plus eight in flight
  when production stopped, and drained in 3.156 seconds. Maximum
  scheduled-to-commit latency was 3.214 seconds. There were no queue or ingress
  rejections, duplicates, pending rows, new orders, fills, or fees; three
  synthetic orders existed before measurement. This is still overload, not a
  passing 50/s check or live Paper evidence. The fixture has two-second market
  ages, five-second valuation age and five-second clock skew, not production
  policies. It does not exercise WebSocket or real REST reconciliation.
- In the measured run the first four full batches (0–24 prior probe records)
  averaged 324 ms, and four at 64–88 prior records averaged 348 ms. This small,
  noisy comparison does not establish long-run scaling. Durable projections
  included `OPERATING/REDUCE_ONLY`, not proof of unrestricted trading.
- Focused correctness, provenance, source, startup and recovery tests:
  **257 passed in 34.38s**. Focused Ruff checks passed. The operating-duration
  timer and report are still incorrect: START is not the timer origin and
  runner recovery is counted. A freeze or STOP may set the dispatch interlock
  while the runtime phase remains `OPERATING`, so phase alone is insufficient
  to locate the operating end. No timer fix or duration regression was
  completed in this checkpoint.
- No source-default live check, complete gate, 30-minute session, commit, or
  merge was performed. Ticket 108 remains claimed and incomplete; Tickets 29
  and 30 remain incomplete. The next unblocked work is to resolve the
  remaining consumer overload and operating-duration boundary before the
  live check. Full details are in the findings document cited above.

### Processing and timing continuation — 2026-12-07

- The transaction-local reuse now also compares the exact just-written safety
  journal row and safety-state identity before avoiding reconstruction. The
  immediately preceding runtime projection is reused only while its stored
  JSON and re-encoded in-memory value both match the original write. Baseline
  and safety journal validation remain in force; any changed row is
  reconstructed and checked. Both caches are confined to one writer
  transaction and discarded on commit or rollback. Tests cover altered
  journal/projection rows, in-memory mutation, rollback, and retry. This
  removes repeated reconstruction but does not remove the complete ingress
  prefix scan or hashing, whose cost increases with history.
- The final independently paced 50-observation/s fixture offered 100 at
  50.56/s. All 100 were admitted; 96 were processed before failure and four
  during frozen recovery, with no queue rejection, duplicate, or final pending
  work. The queue peaked at 66, with 60 queued and eight in flight at producer
  stop. Processing through the failed batch took 6.994 seconds, excluding
  0.344 seconds of recovery; p95/max queue residence was 4.297/4.672 seconds,
  and p95/max scheduled-to-commit latency was 4.728/4.828 seconds for 96
  committed observations. The run failed with stale depth valuation, so it
  does not meet the sustained consumer criterion. A longer 200-observation
  attempt also failed stale with 104 still in the upstream queue.
- This fixture bypasses WebSocket capture and actual REST reconciliation,
  uses a synthetic clock and fake safety transport, and differs from
  production in its two-second market age, five-second valuation age and
  five-second clock-skew limits. All 82 measured safety evaluations denied
  placement because of insufficient venue-order headroom; 62 also reported
  stale strategy input. Three simulated orders existed before and after the
  measurement, with no measured new orders, fills or fees. This is not
  unrestricted operation or live acceptance evidence.
- The duration work starts its timer after the confirmed baseline-gated START,
  separates startup from operation and recovery, checks the dispatch interlock,
  and does not finish an in-flight batch's interval at the timer callback.
  Startup expiry before the callback prevents START; expiry during the callback
  still cannot cancel an already executing confirmation. A deterministic
  expected-failure test demonstrates another unresolved defect: an interlock
  applied asynchronously while the record iterator blocks is noticed too late
  (10 seconds reported rather than three). Therefore the current duration
  report must not be used as acceptance evidence.
- The affected selection initially reported 270 passed, one failed and one
  expected failure. The failed safety-refresh test depended on clock-call
  count; its clock now advances at the source-record boundary, and that
  module passed six tests. After the timer adjustment, the runner and refresh
  modules passed 25 tests with one expected failure. Focused Ruff, formatting
  and `git diff --check` passed, with CRLF conversion warnings.
- No live integration, complete gate, 30-minute session, commit, or merge was
  performed. Ticket 108 remains claimed and incomplete; no Answer or new
  acceptance check is added. Tickets 29 and 30 remain incomplete. The next
  work is safe sustained consumer processing and a durable enable/disable
  timing boundary, including external interlocks.

### Independent disable boundary and controlled comparison — 2026-12-07

- The asynchronous STOP case is now a passing, non-xfailed test. An additional
  file-backed SQLite test commits operator STOP or a safety freeze from a
  separate writer while the runner's iterator is blocked; both retain
  `OPERATING` phase and activate the interlock. The runner uses the recorded
  disabled boundary rather than the later iterator return. A rollback test
  verifies an uncommitted boundary and projection are both discarded.
- Boundary evidence is provisional: the transition row is committed with the
  projection, but the writer samples monotonic time only *after* that commit
  and finalizes the row in a second transaction. A descheduled writer can
  therefore record the end late; an interrupted finalization leaves pending
  evidence and raises explicitly. This timing uncertainty and the use of
  host-monotonic timestamps across restarts remain unresolved, so the duration
  report is not yet acceptance-safe. Recovery now rereads its final projection
  under the same writer transaction as the final frozen update.
- A controlled 50-observation/s comparison toggled only transaction-local
  reuse of the just-written runtime projection. The prior and current paths
  processed 80 records before recovery at 11.86/s and 12.03/s, respectively;
  both failed stale valuation with 12 records still upstream and eight more
  processed during recovery. The small difference is not evidence that either
  path is faster. Full raw-prefix scans/hashing are implementation choices,
  not an explicit ticket requirement, but source identity, journal authority,
  in-transaction mutation detection, rollback and recovery must be preserved.
- An aggregate with existing canonical orders and no fill no longer reloads
  the allocation immediately after current safety already validated it.
  The focused regression failed before that change and passed after it.
  The subsequent 50/s run offered 100 at 50.53/s, admitted 96, processed 88
  before stale-valuation failure at 12.87/s, processed eight during recovery,
  and left four upstream. Queue peak was 76; there were no rejections or
  duplicates. All 75 measured safety evaluations denied placement and 64
  reported stale strategy inputs. No measured orders, fills or fees were
  created; three synthetic orders predated the measurement. This is not a
  passing sustained consumer or live Paper result.
- No source-default live check, complete gate, 30-minute session, commit,
  merge, Answer, or acceptance check was added. Ticket 108 remains claimed;
  Tickets 29 and 30 remain incomplete. Detailed commands, accounting and
  evidence paths are in the findings document already cited above.

### Operating fixture, identity profile and conservative duration — 2026-12-07

- The operating fixture now supplies fresh initial adaptation evidence and
  20 simulator order slots. Its first synthetic aggregate triggers a fill;
  measured effects were one new managed order, one fill and EUR 0.0199979820
  in fees. Its five aggregate-to-one depth mix is synthetic and has not been
  established as representative of the subscribed live streams.
- A processing-only profile identified recursive canonical identity
  normalization and its repeated type checks as the largest exclusive
  costs; short-prefix hashing was not dominant. The canonical scalar fast
  path retains subclass overrides and a golden source identity. The
  independently paced 50-observation/s fixture still accumulated a queue
  of 52 and entered `REDUCE_ONLY`. Its latest run offered 100 at 50.56/s,
  processed all 100 at 22.10/s before recovery, and drained 2.516 seconds
  after production ended. Forty of 84 safety evaluations allowed placement;
  44 found stale strategy input. Fixture age and skew limits differ from
  production; this is neither stable normal operation nor live evidence.
- The duration certificate samples START after durable enablement and the
  disabled lower bound before the disabling commit, in its transaction.
  An unknown clock domain, interrupted run, or an external stop signal
  observed before the durable boundary prevents certification. STOP and
  freeze can disable dispatch while phase remains `OPERATING`. Recovery
  remains frozen; cross-process disable boundaries are intentionally
  uncertifiable with the current process-local clock domain.
- The affected correctness, provenance, restart and runtime selection
  passed 297 tests; the subsequent timing and duration-threshold selection
  passed 62 tests. Focused Ruff, format and `git diff --check` passed, with
  LF-to-CRLF warnings. Details, exact commands, processing-only profile and
  source diff are recorded in
  `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\analysis-reports\copilot-findings\ticket108-continuation-2026-12-07.md`.
- The 50/s processing backlog remains a blocker. No short live integration,
  complete gate, 30-minute session, commit, merge, Answer or acceptance
  check was added. Ticket 108 remains claimed; Tickets 29 and 30 remain
  incomplete. Next work is evidence-backed sustained processing at the
  relevant subscribed workload.

### Transaction-local simulator reuse — 2026-12-07

- The writer transaction reuses an established simulator version after checking
  that its stored snapshot row still matches. It invalidates the version before
  simulator mutation, after a fill savepoint rollback, and before less-frequent
  order/epoch transitions. Current control state is not cached across
  transactions. The strict public snapshot load and save boundaries are
  unchanged. This is a partial first slice: snapshot validation/encoding is
  still duplicated on load/save, historical simulator content still grows, and
  current safety still scans the ingress prefix.
- A focused regression showed eight loads for four aggregate observations before
  this change and passes with reuse. Additional tests cover a mutated simulator
  after savepoint rollback and a changed snapshot row in a batch. Five focused
  modules passed 42 tests; six identity, recovery, provenance, runner and STOP
  modules passed 64 tests. These are fixture results, not acceptance evidence.
- The comparable synthetic 50/s probe offered 100 at 50.53/s, processed 88
  normally over 6.994 seconds, processed eight during frozen recovery, and left
  four upstream. Queue peak was 72; 68 were queued and eight in flight at
  production stop. It failed on stale depth valuation. One synthetic fill and
  one new managed order incurred EUR 0.0199979820 in fees; 60 of 74 safety
  evaluations reported stale strategy inputs. The fixture uses two-second
  market ages, five-second valuation and five-second clock skew, not production
  policies, and excludes live transport/reconciliation.
- Session evidence is retained under
  `C:\Users\W4TV5V8\.copilot\session-state\f55cd7f5-d497-442e-b47b-a4da59f7885e\files`
  as `ticket108-baseline.json`, `ticket108-baseline-repeat.json`,
  `ticket108-simulator-reuse.json`, and `ticket108-reuse-profile\processing.pstats`.
  The diagnostic profile overlaps a formatting-only source update and is not
  throughput evidence.
- Ticket 108 remains claimed and incomplete. The current-evidence projection,
  bounded historical state, REST bootstrap continuity, partial-batch deadline,
  production-policy capacity experiment, live integration, complete gate and
  30-minute acceptance remain unverified or unimplemented. No commit, merge,
  new Answer or acceptance check was added.

### Single capital derivation — 2026-12-07

- Current safety now derives capital evidence once from the transaction's
  allocation, epoch, run context, policy, quote commitment and pending BUY
  decisions. Its private construction binds those source objects to the inputs
  evaluated; the public supplied-evidence API still rederives and validates.
  Canonical input identity and full bundle equality were checked against that
  validating API for initial, changed and over-envelope commitments.
- A runtime regression observed four capital derivations for two market
  observations before the change and two afterward. Five focused capital,
  safety and transaction modules passed 59 tests. This is a fixture-level
  construction result, not a capacity or acceptance measurement.
- The simulator preparation work and the remaining work listed above are still
  incomplete. Venue-response reuse, bounded active exposure and stable canonical
  representations are also not established. No production-policy or live run
  was performed on this partial change.

### Current-evidence projection — 2026-12-07

- The existing unprofiled comparison reported 12.58 observations/s over 6.994
  seconds. In the separate processing profile, ingress `decode_row` used
  0.280 cumulative seconds across 212 calls, snapshot `save` 0.127 seconds
  across 25 calls, and historical `hash_row` 0.023 seconds across 689 calls.
  Cumulative timings overlap and are not additive. This selected bounded
  current-evidence projection as the next structural change.
- A run/symbol/generation-bound projection now advances with every processed
  journal entry and processed marker in their transaction. Safety loads at most
  the four referenced facts and the current candidate, never later admitted
  inputs. Startup and recovery rebuild references from ingress and journal;
  mismatched bindings or watermark refuse processing. Full historical
  cryptographic journal-chain auditing is not established by this reconstruction.
- The cross-transaction regression decoded 9 versus 30 ingress items for
  equivalent decisions before the change; the new path stays bounded. Focused
  tests cover future-admitted depth, rebuild, binding mismatch, recovery
  detection of changed old ingress, and outer batch rollback. Six modules passed
  64 tests. These are fixture-level checks.
- One comparable unprofiled synthetic probe offered 100 at 50.15/s, admitted
  and processed 100 before recovery in 6.478 seconds (15.44/s), with queue peak
  68 and 68 queued plus eight in flight at producer stop. Last-commit drain was
  4.375 seconds. No upstream or database-pending observations remained. The
  synthetic fill/order/fee effects were unchanged; 70 of 84 safety decisions
  had stale strategy inputs. All 84 decisions decoded four ingress items each.
  This finite drain is not sustainable capacity evidence.
- The prior failed batch began with `BTCEUR@aggTrade:10088`, processing position
  111, sourced and received at 12:00:02.660 UTC and admitted at 12:00:07.691.
  Its last processed depth was position 104, sourced and received at
  12:00:02.560; the next depth was position 112 and could not be used by the
  earlier event. At admission the selected depth was already at least 5.131
  seconds old, exceeding the five-second event-time valuation limit. The exact
  failed decision timestamp was not retained because the batch rolled back.
  Producer timestamps stopped near 12:00:02.880 while processing continued;
  backlog and lack of later depth refresh both apply to this finite fixture.
  The two-second market and five-second skew fixture policies are not production
  policies.
- Probe artifacts: `ticket108-current-evidence.json` and
  `ticket108-current-evidence\` under the session `files` directory. HEAD was
  `d608b75a6a73a9a0361270e906d29e96ba47d69f` with the Ticket 108 worktree dirty.
  Remaining work includes the prepared simulator boundary, bounded simulator
  history, startup continuity, partial-batch delivery and production-policy
  qualification. No live integration, final gate, acceptance, commit or Answer
  was performed.

### Prepared simulator and venue evidence — 2026-12-07

- The transaction-owned snapshot preparation now retains its typed snapshot,
  canonical payload, identity and integrity result. Fill accounting consumes
  the owned transition that actually produced the fill, instead of encoding
  and replaying that prior state again. Independently supplied public fill
  evidence still requires canonical snapshot validation and deterministic
  replay. The owned transition is invalidated on savepoint rollback and cannot
  be used after its transaction. The current snapshot still contains growing
  historical orders, fills and aggregate identities; this is not bounded-state
  completion.
- Current safety and current venue rules now derive from the same
  decision-time-validated exchange response. The public venue-rule API still
  validates independently. Rebuild additionally verifies each historical
  journal projection identity and the processing sequence; it still does not
  prove the full historical journal fingerprint chain. The evidence query plan
  used ingress integer-primary-key and journal ingress-index lookups.
- The focused owned-fill, store, codec, transaction, economics and canonical
  orders run passed 65 tests. A follow-up selection passed 13 tests, and three
  focused rollback/rebuild regressions passed. The final focused ten-module
  transaction, safety and recovery regression passed 99 tests. Ruff, formatting
  and `git diff --check` passed; Git reported existing LF-to-CRLF warnings.
  These are fixture results, not acceptance evidence.
- The unprofiled two-second synthetic 50/s probe offered 100 at 50.56/s,
  admitted and processed 100 normally in 6.509 seconds (15.36/s); zero were
  recovery-processed or left upstream/database-pending. Queue peak was 68;
  68 queued and eight in flight at producer stop; last-commit drain was 4.406
  seconds. There was one synthetic fill, one new managed order and EUR
  0.0199979820 in fees. Of 84 safety decisions, 70 had stale strategy inputs.
  The fixture used two-second market ages, five-second valuation and five-second
  clock skew, and excludes live transport/reconciliation. Finite drain is not
  sustainable capacity evidence.
- Normal processing recorded 13 owned loads, 84 saves, 97 preparations,
  97 document encodes and 97 simulator restores; 97 encoded payloads totaled
  858,959 bytes, ranging from 4,770 to 9,607 bytes. In the immediately prior
  instrumented fixture, one fill caused one additional encode and two additional
  restores beyond its 10 loads plus 64 saves; the owned-transition run had no
  such extra encode or restore. The workloads processed different counts and
  are not a throughput comparison.
- In the earlier instrumented failed run, `BTCEUR@aggTrade:10075` was ingress
  and processing position 96, item identity
  `sha256:f7af2c433af6d4ee7d47682a44731b624f133b0ece60efb659e85d88cf75831a`.
  Its scheduled/source/received time was 12:00:02.400 UTC; admission was
  12:00:07.113 and the failed valuation decision was 12:00:07.332. Its queue
  residence was 4.687 seconds and scheduled-to-decision delay was 4.932 seconds.
  The selected depth was position 90, source key ending `:5071`, identity
  `sha256:b83237b76bbb4af40c1c0a20b0e2a8cb60f3374104ff24f3f9345e943f3c9fb5`;
  its original event and receive times were 12:00:02.320, admitted at
  12:00:06.457 and processed at 12:00:06.785. The actual predicate was
  decision time minus depth event time greater than five seconds: 5.012 seconds.
  The producer had stopped. Backlog aging and the finite fixture's lack of
  subsequent updates both matter; strategy-input freshness is a different
  predicate. No future depth was selected or evidence retimestamped.
- Artifacts are `ticket108-prepared-venue-probe.json`,
  `ticket108-owned-transition-probe.json` and their sibling directories in the
  session `files` directory. They were run at dirty HEAD
  `d608b75a6a73a9a0361270e906d29e96ba47d69f`; the first predates the owned
  fill transition. Bounded simulator history, complete audit, REST bootstrap
  continuity, bounded partial-batch delivery, production-policy capacity and
  history scaling, clean commit/validation worktree, live integration, formal
  gate and 30-minute acceptance remain incomplete. No Answer or acceptance
  check was added.

### Owned-save and projection-write follow-up — 2026-12-07

- The current processing-only profile identifies identity construction and
  safety as much larger cumulative costs than simulator restoration. Owned
  saves no longer restore the snapshot they just prepared; the bound order
  limit is checked explicitly, other current and policy checks remain, and a
  failed save invalidates the candidate. A red-capable test also exposed an
  independently supplied snapshot with negative holdings being accepted by
  the public store; public store saves and loads now run simulator integrity
  validation. Codec structural compatibility is unchanged.
  The projection writer also reuses its exact encoded projection and identity
  for the journal entry. Historical snapshot traversal, serialization and
  unchanged-version payload reuse are not yet eliminated.
- A focused five-module regression passed 52 tests before the projection-write
  change; a subsequent projection/rollback/current-evidence selection passed
  13 tests (27 deselected); after the public-store fix the store, fill, codec
  and accepted-order modules passed 22 tests, and the canonical-order, baseline,
  transaction and safety modules passed 60. Focused Ruff, formatting and
  `git diff --check` passed after that fix with existing LF-to-CRLF warnings.
- The unprofiled `ticket108-owned-save-probe.json` synthetic 50/s fixture
  offered 100, admitted 56, processed 48 before failure, and recovered eight.
  It failed on selected depth event age 5.022 seconds against the five-second
  valuation limit; 44 observations remained upstream. Backlog aging and the
  stopped finite producer both contributed. Twenty-six of 40 decisions had
  stale strategy inputs, a distinct predicate.
- Before the public-store fix, the subsequent unprofiled
  `ticket108-projection-write-probe.json` ran alongside lint checks and offered
  100 at 50.15/s, admitted and processed all 100 in 5.431 seconds (18.41/s);
  recovery processed zero. Peak queue was 60, with 60 queued and eight in
  flight at producer stop; last-commit drain was 3.328 seconds. There were
  four managed orders, one fill, EUR 0.0199979820 in fees, and final holdings
  0.20018 BTC / 179.9820200180 EUR. Sixty-four of 84 safety decisions
  had stale strategy inputs and placement disabled. The   fixture has two-second
  market ages, five-second valuation and five-second skew, and excludes live
  transport/reconciliation. Finite drain is not a capacity or safety pass.
- The last probe counted 13 owned loads, 84 owned saves, zero public saves,
  97 preparations and encodes, and 13 restores, versus 97 restores in the
  earlier comparable completed fixture. Encoded snapshots totaled 858,959
  bytes and grew from 4,770 to 9,607 bytes; four orders, one fill and 85 seen
  aggregate IDs dominate retained history. Current safety decoded four records
  per decision, not a proof of bounded total processing. The full audit
  remains incomplete because prior projection evidence for all historical
  journal links is not retained across out-of-band projection writes.
- Profile, probe files and exact stale-depth timestamps are recorded in the
  existing continuation findings. All measurements used dirty HEAD
  `d608b75a6a73a9a0361270e906d29e96ba47d69f`. Bounded state and history
  reconstruction, full audit, startup continuity, partial-batch delivery,
  production-policy scaling, clean validation, live integration, final gate,
  and 30-minute acceptance remain outstanding. No Answer or acceptance
  checkbox was added.

### Case C: deferred fill reaction and operator continuation (2026-12-07)

- Each committed fill now writes a `paper_fill_reactions` row (PK run_id +
  fill_id, status PENDING/RESOLVED, follow-on order ids, origin epoch, source
  and generation bindings, fill sequences) in the fill's own transaction. A
  pending reaction is decided on the next eligible aggregate observation while
  the runtime is OPERATING with no interlock; its decision, outbox intent and
  RESOLVED status commit in one writer transaction. A canonical refusal (for
  example an incompatible epoch) leaves it PENDING and frozen; no cancellation
  or release rule was added. Identical re-registration is idempotent; a
  conflicting binding raises `engineering_paper_fill_reaction_binding_conflict`.
- Continuation: START on a FROZEN_READY run with an enabled operating-boundary
  record is permitted after recorded fills only if the allocation and simulator
  are explained (`_paper_continuation_refusal`: every fill has a reaction row,
  filled/active/open orders agree with the simulator, no unexplained orders).
  Initial START keeps `engineering_paper_start_allocation_changed_after_baseline`.
  The baseline is never rewritten and safety latches are not cleared.
- Binding: the follow-on command is bound by its pair obligation; the existing
  paired-order binding re-keys the fill-created order to the accepted venue id
  on acknowledgement (one order, one reservation, same quantity).
- Limits: runs with fills committed before this change have no ledger rows and
  are blocked by the continuation gate (`unexplained_allocation_fill`); no
  legacy backfill. Partial/multi-fill refusals unchanged. Focused tests only:
  not acceptance evidence. Case B, clean validation, live and acceptance remain.

### Bootstrap adaptation (case B) - focused evidence, not acceptance

- Defect found: the launcher fetched five REST closed candles but used them only
  to build the plan, so an early valid full fill (before a full live window)
  was refused with `paper_fresh_adaptation_observation_missing`.
- Change: the launcher now persists the REST candles (`paper_bootstrap_candles`,
  per run and `source_sequence`, REST endpoint/response hash/row hash retained,
  idempotent, conflicting rows rejected) before the live handoff. The rolling
  window builder prepends them to live closed candles of the same generation;
  gaps and duplicates are still rejected by the existing window builder.
  REST candles are never ingress observations; the observation carries
  `bootstrap_history_identity`. The existing handoff contract is unchanged
  (`_await_live_kline_handoff` fails closed on a repeated or missing interval).
- Defect fixed on the way: the prior-decision lookup for the second and later
  adaptation observations read the wrong payload nesting and froze with
  `paper_adaptation_prior_decision_invalid`; now covered by the rolling test.
- Tests: `test_ticket108_bootstrap_adaptation.py` (6). Limitation: they drive the
  real runtime/ingress/adaptation path with REST-style candles, not the full
  launcher with stubbed transports (the launcher hard-wires its transports).
- Ruff: 16 full-repository errors are identical at HEAD (same tool/config) and
  none are in touched files.

- First 60 s live diagnostic (clean source 117d34e) failed closed before START at the REST-to-WebSocket handoff: the REST fetch preceded a minute boundary and the stream connected after it (expected 1796715780000, observed 1796715840000). Evidence: ticket108-paper-shakedown-e23754ee40eb2505.json in the validation worktree ticket108-validation-117d34e. Change: a bounded (at most 5 candles) missed interval is now backfilled from a second REST fetch (own history identity, only the missing candles, kept as REST bootstrap rows) and recorded in live_kline_handoff.backfilled_history_identities; without the callback or beyond the bound the handoff still fails closed. Covered by test_live_handoff_backfills_only_a_bounded_missed_interval_through_the_callback.
- Second 60 s live diagnostic (clean source 4846445; evidence ticket108-paper-shakedown-bb600fcdfc99b532.json in validation worktree ticket108-validation-2): handoff passed (46.5 s wait, gap-free), START durable, but the first live adaptation window was refused (paper_adaptation_window_invalid:ValueError) and the run froze. Cause: the live Kline exchange stamp (07:55:00.016) was 0.26 s ahead of the local receive time (clock behind the exchange); the adaptation builder required event_time <= received_time although market admission allows the configured exchange future skew (1.5 s). Change: the builder now accepts event stamps ahead of receipt by that configured skew (zero if no market freshness policy); no policy value changed. Covered by test_exchange_stamp_ahead_of_local_clock_within_skew_still_builds_the_window (red without the change).

#### Live diagnostic run 3 (source 432fde3): adaptation observation processed before START was refused with engineering_paper_current_safety_runtime_interlocked and froze the runtime. Fix: while the runtime is not OPERATING the observation is retained as adaptation evidence (paper-adaptation-observation-retained/v1) without transition evaluation; canonical refusals remain once OPERATING. Regression: test_adaptation_completed_before_start_is_retained_without_freezing. Evidence: ticket108-paper-shakedown-61adae985c3781f8.json (validation worktree 3). No acceptance claimed.


#### Live diagnostic runs 4-5 (source 1d87cb4): START path now works, but the connector frame buffer (1024 frames) overflowed with BACKPRESSURE_OVERFLOW right after the handoff. Connector alone (40 s probe, same config) sustains about 310 frames/s and about 32 observation records/s with sub-0.4 s gaps. A frame sampler on run 5 showed the consumer thread blocked in synchronous public REST (server time plus exchangeInfo, about 1.8-2.5 s including per-request Windows certificate-store loading) at the first safety refresh, while about 300 frames/s accumulated. Fix: the first safety collection runs on a worker while the runner keeps draining the connector; market observations arriving before any safety evidence are counted (pre_evidence_records_discarded) and non-market records are deferred in order. Periodic 30 s refresh remains synchronous (not demonstrated as a blocker). Evidence: ticket108-paper-shakedown-f8efdc8e47037f9a.json (validation-4), c0d8791540c0a129 (validation-5). Unrelated failing in this selection: test_binance_archive offline parquet fingerprint (not touched). No acceptance claimed.



#### Live diagnostic runs 6-7 (source 5305e59): run 6 failed in the handoff wait (AGGREGATE_RECONCILIATION_UNVERIFIED, 256 pending aggregate events before REST reconciliation; market-burst dependent, not root-caused, policy unchanged; evidence 8241a84403f7883f). Run 7 passed the handoff and the baseline and durably applied START, then the runner refused: the production seed posture is FROZEN (unobserved evidence) and START never cleared it, while current safety is only built from an aggregate while OPERATING, so enabled() could never be true. Fix: START replaces only the unevaluated seed freeze (no paper_safety_runtime_state yet); an evaluated FROZEN latch, CLOSED and TERMINAL_LIQUIDATION are kept, and the first aggregate still builds current safety and can freeze. Regression: test_start_enables_operation_from_the_unevaluated_launcher_seed_posture (red without the change). Evidence: ticket108-paper-shakedown-b97bbd4c21afd64f.json (validation-7). No acceptance claimed.


#### Live diagnostic run 8 (source 4efb870): START now enables operation (durable START, 0.17 s active), then the first aggregate-driven current-safety build failed with 'Paper evidence observation cannot follow its commit': the local-execution evidence observed_at was the exchange trade stamp, 0.2-1.5 s ahead of the local decision time. Fix: observed_at is clamped to the decision time only when the lead is within the market policy's exchange future skew (beyond it the existing failure remains). Regression: test_paper_decision_accepts_exchange_stamp_ahead_of_local_commit_within_skew (red without the change). Evidence: ticket108-paper-shakedown-43a13033dcab421a.json (validation-8). No acceptance claimed.
