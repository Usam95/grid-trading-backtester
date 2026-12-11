# Binance Spot Testnet operations

This runbook covers the bounded Binance Spot Testnet application. It describes
venue integration only. Testnet results are diagnostic and do not qualify
profitability or grant production trading authority.

The application selects fixed Spot Testnet endpoints. It never accepts a
production endpoint override or falls back to production market data. The
official endpoints are listed in [Binance Spot Testnet General Info](https://developers.binance.com/en/docs/products/spot/testnet/general-info),
the [Testnet REST API reference](https://developers.binance.com/en/docs/products/spot/testnet/rest-api),
and the [Testnet WebSocket Streams reference](https://developers.binance.com/en/docs/products/spot/testnet/web-socket-streams).

## Local configuration

Defaults are `strategy` mode, `BTCUSDT`, base asset `BTC`, quote asset `USDT`,
and the separate database `.studio/testnet/spot-runtime.sqlite3`. Set
non-secret configuration in the local process when needed:

| Variable | Default | Purpose |
| --- | --- | --- |
| `GRIDLAB_TESTNET_MODE` | `strategy` | Select `order-smoke` or `strategy`. |
| `GRIDLAB_TESTNET_DATABASE` | `.studio/testnet/spot-runtime.sqlite3` | Dedicated Testnet runtime database. |
| `GRIDLAB_TESTNET_SYMBOL` | `BTCUSDT` | Spot symbol; current Testnet filters remain authoritative. |
| `GRIDLAB_TESTNET_BASE_ASSET` | `BTC` | Explicit base asset for the configured symbol. |
| `GRIDLAB_TESTNET_QUOTE_ASSET` | `USDT` | Explicit quote asset for the configured symbol. |
| `GRIDLAB_TESTNET_API_KEY` | unset | Local Testnet API key, consumed only by the local credential provider. |
| `GRIDLAB_TESTNET_API_SECRET` | unset | Local Testnet API secret, consumed only by the local credential provider. |
| `GRIDLAB_TESTNET_CREDENTIAL_VERSION` | `local-env-v1` | Non-secret local credential-version label. |

Keep Testnet credentials in a trusted local secret source and pass them only to
the process environment. Do not place values in command arguments, source
files, reports, or chat. The provider wrapper redacts credential material from
its representation. The runtime database and evidence report do not store API
keys or secrets.

Limits and explicit allocation inputs use `GRIDLAB_TESTNET_READINESS_SECONDS`,
`GRIDLAB_TESTNET_ACTIVE_SECONDS`, `GRIDLAB_TESTNET_MAX_OPEN_ORDERS`,
`GRIDLAB_TESTNET_MAX_PLACEMENT_INTENTS`, `GRIDLAB_TESTNET_MAX_ORDER_USDT`,
`GRIDLAB_TESTNET_MAX_CUMULATIVE_SUBMITTED_USDT`,
`GRIDLAB_TESTNET_MAX_MANAGED_CAPITAL_USDT`,
`GRIDLAB_TESTNET_FEE_HEADROOM_USDT`,
`GRIDLAB_TESTNET_FEE_RESERVES`,
`GRIDLAB_TESTNET_GRID_PRINCIPAL_USDT`,
`GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT`,
`GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION`, `GRIDLAB_TESTNET_ACCOUNT_SCOPE`,
`GRIDLAB_TESTNET_ALLOCATION`, `GRIDLAB_TESTNET_RUN_LABEL`, and
`GRIDLAB_TESTNET_MARKETABLE_DEVIATION_BPS`. The application rejects values
above its fixed ticket bounds. Strategy mode does not define a cumulative
submission cap; it uses the managed-capital limit.
First-run initialization requires an explicit
`GRIDLAB_TESTNET_INITIAL_QUOTE_ALLOCATION_USDT`; it never derives grid allocation
from the account's free USDT balance. Any initial base holdings must also be
explicitly configured with `GRIDLAB_TESTNET_INITIAL_BASE_ALLOCATION`.

## Fixed limits

| Mode | Readiness deadline | Active duration | Effective open orders | New placement intents | Per-order quote notional | Additional bound |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Order smoke | 300 s | Up to 300 s after explicit smoke START | 1 | 2 | 25 USDT | 50 USDT cumulative submitted notional; 55 USDT managed capital including 5 USDT fee headroom. |
| Strategy | 300 s | Default 300 s after confirmed START. Explicit extended profiles are 3,600, 21,600, 86,400 and 259,200 s. | 4 | 8 | 25 USDT | Up to 160 USDT managed capital including 5 USDT fee headroom. The default is 100 USDT. |

Operator authorization is required for an external extended session. The
3,600-second Ticket 164 session has completed. A separately authorized
21,600-second session is conditional on offline verification and implements
an automatic 3,600-second qualification checkpoint. At the checkpoint,
missing evidence, less than 99% readiness, a current safety or accounting
problem, or inadequate disk headroom triggers standard STOP. The
86,400- and 259,200-second profiles are for offline verification. Set the
same `GRIDLAB_TESTNET_ACTIVE_SECONDS` for preview and START. Extended
START and restart write five-minute snapshots and a terminal observation
beside the run database. Use `--monitor-evidence-file` to select another fresh
path and `--evidence-file` for the separate authenticated STOP results.
The active monitor writes startup and heartbeat evidence, five-minute
summaries, a first-hour decision for the six-hour profile, and the final
cutoff. Risk and quote limits apply independently of the monitor.
For a pinned unattended run, verify the clean revision before launch and
provide its full Git SHA in `GRIDLAB_TESTNET_SOURCE_REVISION`.

### Order-disabled real-feed endurance

`endurance-observation` runs the strategy startup and normal active
observation loop for a 3,600-second monotonic window under a fresh
diagnostic identity. Use a fresh database and supply both
`--monitor-evidence-file` and `--evidence-file`. The diagnostic's
local shadow allocation is an input to accounting and strategy
evaluation. It confers no ownership or funding authority.

The observer creates no START, STOP or outbox dispatch commands.
The REST transport allows only the configured Testnet GET routes and
rejects redirects. The private WebSocket allows authenticated user-data
subscription only. Qualification failures are retained in the monitor
and do not control the observation deadline. A disputed closed Kline
blocks the diagnostic's strategy input until an exact REST overlap
proves the conflict boundary and the current window. Independent
market, clock and account evidence can continue during that refusal.
The order-enabled runner retains its original refusal and STOP behavior.

The explicitly authorized `ethusdt-fill-observation-6h` profile uses
`GRIDLAB_TESTNET_FILL_CANDIDATE` with a reviewed candidate name and the
same setting at preview, START, restart and STOP. The reviewed `five-250`
variant uses five geometric rungs, ±2.5% normal width, ±3.0%
high-volatility and maximum width, and zero upward shift. The runtime
checks the exact selected BUYs and their paired SELL economics. The
profile supports at most 60 admitted placement intents and reserves
future placement capacity for uncovered BUY chains before admitting
another BUY. Use the approved 15 USDT principal, 150 USDT allocation
and zero initial ETH. See the [candidate comparison](../../analysis-reports/testnet/ticket-164-fill-observation-profile.md).

The Testnet strategy's configured one-minute Kline stream permits up to
15.000 seconds of local monotonic queue residence, inclusive. The allowance
follows the validated stream, symbol and Kline identity through ordinary
delivery, depth bootstrap, deferred replay and planned rotation. The
connector retains the original receive time and the venue timestamps.
Open-candle updates remain transport evidence. Depth, book ticker and
other streams retain their existing two-second local queue limit.

The longer allowance accommodates local buffering of minute-scale
strategy inputs. Before admission, the application still verifies the
bounded REST overlap and refreshes strategy observations under the
existing freshness checks. The executable quote, account and clock
conditions still apply independently.

Counters and limits are bound to the durable Testnet run and remain in force
after restart. A restart does not reset submitted-notional, placement-intent,
order-count, or managed-capital limits. Smoke's 300 second active window bounds
the order-lifecycle operation and does not qualify as strategy operation. Current venue rules can impose stricter
limits. If the symbol filters or the configured allocation cannot support a
valid order, the runtime must refuse it rather than increasing a bound.

Order-smoke uses the same saved `plan-preview` digest and explicitly confirmed
`start` workflow as strategy mode, while selecting an independent diagnostic
order path. The current diagnostic path can admit exactly one passive
`LIMIT_MAKER` BUY. It is not a canonical strategy rung and does not create a
strategy epoch, regime, adaptation, paired-rung follow-on, or second marketable
order. It still uses the shared durable plan authorization, outbox, allocation
reservation, order binding, authenticated execution accounting, STOP interlock,
and reconciliation. The persisted smoke caps remain unchanged; the diagnostic
path uses less than the two-intent cap by admitting only this one order.

The optional second, marketable smoke order is intentionally unavailable until
the runtime exposes a separate digest-bound preview and admission for it. The
`smoke-second` command fails closed; the application does not construct an
order intent for it.

The managed-capital accounting definition is:

> Quote available and reserved plus base inventory/backing inventory valued at
> the conservative current Testnet best bid, plus only explicitly allocated
> third-asset fee-reserve quantities valued at fresh Testnet best bids. Count
> reservations and outcome-unknown submissions once; exclude unrelated
> whole-account balances.

Third-asset fees are reserved only when an exact native quantity is explicitly
configured. For example, `GRIDLAB_TESTNET_FEE_RESERVES='BNB:0.01,FDUSD:2'`
allocates at most those exact BNB and FDUSD quantities, after the corresponding
`BNBUSDT` and `FDUSDUSDT` markets are verified tradable and their fresh best bids
are observed on the same Testnet market-data generation. The app preserves any
excess balances as unrelated account holdings. It does not sweep balances or
infer a conversion market. If a configured quantity or fresh mark is missing,
startup fails closed; an actual fee charged in an unallocated asset freezes new
exposure for reconciliation.

## Market inputs by mode

### Order-smoke diagnostic path

An order-smoke first run does not fetch Klines or open the public market
WebSocket. It obtains current typed Spot Testnet trading rules, authenticated
account/open-order/trade reconciliation, calibrated server-time evidence, and a
bounded REST book-ticker snapshot for the configured symbol. It still opens the
authenticated user-data stream for order and execution observations. The quote
evidence retains request-start and response-received times, source endpoint,
response identity/hash, and symbol. The application rejects a quote older than the
existing five-second decision bound. This REST snapshot is point-in-time price
evidence; it does not claim public WebSocket generation continuity.

At both preview and START, the application refreshes diagnostic readiness.
Readiness binds the Testnet/account scope, clean authenticated overlap, current
tradable Spot filters and `LIMIT_MAKER` support, healthy clock calibration,
fresh quote, explicit quote-only allocation, and configured exposure limits.
The quote allocation must not exceed the fresh free quote-asset balance. This
M2 scope currently requires zero initial base allocation and no third-asset fee
reserves. The allocation, grid principal, and fee headroom must fit the
configured managed-capital limit; current venue rules must also admit the exact
quantized order. No value is inferred from unrelated account balances.

A filled diagnostic BUY is recorded through the authenticated execution and
shared allocation accounting path. It creates no strategy follow-on order.
STOP latches the exposure interlock, durably queues cancellation only for
registry-bound managed orders, then reconciles order, trade, and account facts.
Clock-calibration failure or expiry blocks new placements but leaves
cancellation and reconciliation available. Diagnostic runs do not support
strategy restart/continuation; create a new isolated run and database for a new
preview. The optional second, marketable smoke order remains unavailable.
STOP completion compares each unmanaged asset's free and locked quantities
with the first authenticated account snapshot. Unchanged unrelated holdings do
not block completion; a nonzero change in either quantity does. The report
shows both the number of unmanaged assets examined and the number with actual
balance changes. Unmanaged whole-account holdings remain outside managed-capital
accounting.

### Strategy path

First-run strategy startup prepares authenticated account, open-order, and
trade overlap before opening the public stream. This keeps initial account
preparation out of the public record handoff. Startup subscribes to the
private stream after the initial market observations and refreshes the
authenticated overlap again at final readiness.

Strategy startup obtains 1m Klines and current venue time from Spot Testnet. It requests
one extra candle so the still-forming current candle can be excluded, retains
120 closed bars for warmup, and requires a continuous sequence. The stream then
continues from the Testnet book/depth and closed-Kline channels. When a
third-asset fee reserve is configured, its `ASSETUSDT@bookTicker` is subscribed
on that same public generation. Market input
must be bound to the current Testnet market-data generation; after a reconnect,
the runtime must reconcile the gap before admitting new exposure.

The runtime records the most recent policy-required REST warmup bars under
the active generation so a fill can produce its paired decision before five
new live bars have closed. The historical records retain venue close times
and exact source payloads. Runtime decisions still require a current latest
bar and continuous history. Equivalent REST and WebSocket observations of
one closed bar count once. Conflicting OHLCV fails reconciliation.

After bootstrap and private-stream setup, startup repeats the authenticated
account/order/trade overlap and refreshes the required public BBO marks before
publishing or refreshing a plan preview. The account snapshot and every required
BBO must independently remain within the existing five-second safety window at
the final decision boundary. There is no required ordering between their receipt
times: safety binds the exact reconciled account snapshot and the active
generation's bid, ask and observed time. If either observation expires or a
current mark does not arrive before the account snapshot expires, startup fails
closed; it does not relax either freshness limit.

For the bounded ETHUSDT setup, configure 15 USDT principal per rung, an
explicit 150 USDT quote allocation, 5 USDT fee headroom, a 160 USDT
managed-capital limit, and zero initial ETH. The configured principal is
funded from the quote allocation. Startup checks the actual free quote
balance, values allocated inventory and third-asset reserves, and checks
canonical order commitments and fees before creating the preview.

Public market records pass through a bounded startup handoff sized to the
connector's existing `max_buffered_frames` bound. This lets the public reader
continue draining during short synchronous account/reconciliation REST calls;
records are not dropped or retimestamped. The connector's existing two-second
event queue-age limit and the five-second account/BBO safety limits remain in
force. A `STALE_MARKET_EVENT` diagnostic reports the observed local queue
residence in milliseconds using the monotonic clock, configured limit, startup
phase, a configured stream name when safely identifiable, and a payload hash.
That queue-residence measure is distinct from the exchange event timestamp and
does not identify the upstream cause of a delay by itself.

A fatal `DEPTH_BRIDGE_TIMEOUT` means the connector did not observe a valid
WebSocket depth update range beginning at or covering the REST depth snapshot's
`lastUpdateId+1` before the bridge deadline (30 s for the Testnet profile, set by
`TestnetApplicationConfig.market_data_config()`; the Paper default stays 5 s,
because Testnet depth is sparse and event-driven: a 2026-12-10 raw probe saw the first depth frame after 1.8 s and the first bookTicker after 6.9 s). This
condition identifies the failed bridge check only; it does not prove that no
frames arrived or that all observed ranges were unusable. The connector records
bounded redacted diagnostics at this boundary: the snapshot and expected next
update IDs, buffered/valid/malformed/deferred frame counts, sampled update
ranges, stream name, and configured deadline. Samples are capped and omit raw
frames, credentials, and signed request material. These diagnostics do not
extend the existing timeout or freshness bounds. Preserve them if a timeout
recurs. The 2026-12-10 strategy startup passed this bridge and later refused its
canonical plan on adjacent-cycle economics; see the Ticket 164 execution
report.

The 30 s bridge deadline is a Testnet-specific availability policy only. It does not change Paper or production, the 2 s queue-age check, depth continuity, or the 5 s decision freshness limit.

START runs in a fresh process and re-derives the canonical order terms from
the bound preview inputs. The preview binds the source event key of its 1m
Kline, epoch, venue-rules identity, and exact terms. START uses the bound Kline
to compare order terms and uses the latest eligible closed-Kline window to
revalidate classification. The 120 s expiry and exact digest still apply.
Material changes to terms, venue rules, market safety, or account state refuse
START without repricing the approved orders.

Startup also refreshes BBO marks that aged past 4.5 s during REST reconciliation; the 5 s valuation limit is unchanged.

A preview or START refusal can report fresh clock evidence and poor clock
quality in the same response. When the application has a clock discipline,
check `details.clock_sync.reason` for current placement readiness and
`details.clock_sync.validation_reason` for the latest time observation's exact
validation result. The report includes measured validation RTT, uncertainty,
and residual when available.

Explicit STOP uses authenticated REST overlap and the stored authorization
to cancel registry-bound orders. It can run with the public or private stream
unavailable. The final reconciliation still checks authenticated account,
order, and trade facts before reporting completion. STOP reports durable
order and intent counters and leaves the marked capital value empty.

Refused plan-preview/START attempts exit with code 4 and a JSON report (`schema_version` `testnet-start-refusal/v1`, `status` `REFUSED`, `order_actions` `none`, `reason_code`, `details`) instead of a traceback; `--evidence-file` receives the same report. Reason codes: `PREVIEW_DIGEST_MISMATCH`, `PREVIEW_EXPIRED`, `PLAN_TERMS_CHANGED`, `VENUE_RULES_CHANGED`, `MARKET_EVIDENCE_CHANGED`, `MARKET_EVIDENCE_STALE`, `ACCOUNT_STATE_CHANGED`, `SAFETY_POSTURE_REFUSED`, `CLOCK_OR_FRESHNESS_FAILURE`, `RUNTIME_NOT_STARTABLE`, `CLASSIFICATION_UNCONFIRMED`, `STRATEGY_ELIGIBILITY_CHANGED`, `STARTUP_EVIDENCE_STALE`, `START_PRECONDITION_FAILED`. Before admission, START re-derives the adaptation state from the fresh Kline window; an unconfirmed or changed state/buy eligibility refuses the reviewed plan (it never reprices or substitutes orders). A refused START latches STOP for that run (conservative, including digest mismatch and expiry); create a new plan-preview run to retry. `STARTUP_EVIDENCE_STALE` is the structured refusal when strategy input (15 s), account snapshot (5 s), a BBO mark (5 s) or clock evidence is not current at the final readiness boundary; its details name `failed_stage`, `required_evidence`, `measured_age_seconds`, `limit_seconds`, `observation_identity` and that nothing was persisted. Slow bootstrap/reconciliation is completed first; then, immediately before the formal safety evaluation, the Kline window is re-observed (new overlap-verified completed bars, true receipt time), then account, clock and BBO marks are refreshed in a bounded (max 3 rounds) sequence. No limit is relaxed and no timestamp is rewritten. Exit 2 remains the canonical economic/classification rejection (for example `unconfirmed_classification`) and exit 3 a market startup incident.

Strategy startup also depends on DNS and WebSocket connectivity to the
configured public market stream host, `stream.testnet.binance.vision`. If name
resolution fails, read-only REST checks may still succeed, but strategy startup
stops before saving a plan. The historical `STALE_MARKET_EVENT` and connector
generation incidents belong to this stream-dependent M3 strategy path unless
new evidence establishes a dependency in the REST-based M2 diagnostic path.
Never reuse a stale market generation to bypass overlap reconciliation.

### Strategy placement, fill, and restart

The saved strategy preview is the operator-reviewed set of exact order terms.
At confirmed START, the runtime repeats the canonical decision with fresh
safety evidence, checks that venue, scope, command, and economic terms still
match the preview, and admits the saved reviewed commands. A changed order
term refuses START and latches STOP before adapter dispatch. Placement counters
reserve capacity when the reviewed placement commands are durably admitted at
START and when a fill consequence is admitted. This counts not-yet-dispatched
commands against the persisted intent cap across restart. The submitted quote
notional counter advances only when an admitted placement reaches dispatch
preparation. The budget is a ceiling rather than an authorization; canonical
plan/consequence authorization and diagnostic readiness checks remain enforced
by their respective command paths.

The canonical initial decision skips a later candidate when its rung is already
the paired rung of a selected initial intent, or its paired rung is already an
initial order rung. The saved preview binds the resulting exact intent set;
follow-on orders still require a confirmed, reconciled source fill.

The runtime resolves a paired or replacement order only after its source fill
is terminal, registry-bound, economically settled, and reconciled with
authenticated Testnet REST trade/account facts. Pending ingress defers the
decision. A partial fill whose order remainder is cancelled is not converted
into a full-fill follow-on; the runtime refuses that consequence and latches
STOP for reconciliation.

After every placement acknowledgement, the application admits the typed
adapter observation and reads authenticated open orders, trade overlap, and a
full account snapshot before dispatching another placement. The next intent is
blocked if those facts do not reconcile with the durable allocation and
reservation journal. This prevents a second order from consuming a stale
pre-placement free/locked snapshot; it does not relax account-divergence gates.

The native Binance `orderId` is the durable venue identity. A successful
placement response must match the requested `clientOrderId`. A successful
cancellation must match the managed `origClientOrderId`, since its
`clientOrderId` can identify the cancellation request. Identity mismatches or
incomplete acknowledgement evidence stay ambiguous until authenticated
reconciliation. Preserve an affected journal and the authenticated order and
trade evidence when a binding mismatch blocks STOP.

For the legacy client-ID-as-venue-ID defect, take a read-only backup and verify
recovery on a separate copy before running `recover-terminal-identity
--client-order-id <placement-client-id> --native-order-id <binance-order-id>`
against the affected database. This strategy-only command requires an existing
STOP latch, two matching authenticated order lookups, an unfilled canceled
order, an empty order-scoped trade history and a matching full account
snapshot. The SQLite transaction records the correction, consumes the
authenticated terminal state through normal ingress, and releases only the
previous reservation. A queued, unsent cancel becomes a documented no-effect
command. Repetition returns the existing audit record and posts no new release.
Any discrepancy rolls back the transaction. This command has no exchange write
path and cannot continue the stopped run.

After a process restart, use `restart` with the exact saved preview digest and
current authenticated REST overlap. The application preserves the original
active deadline and all durable counters; it does not replay the initial plan.
Any already admitted, undispatched fill consequence must still match its
reconciled source execution and saved order terms before the runtime rebinds
its proof to the renewed continuation authorization. If any fact is missing or
conflicts, continuation fails closed and leaves the run stopped for recovery.
For a planned process restart, `start --checkpoint-after-first-reconciled-order`
exits after a native order binding and fresh authenticated reconciliation are
durable. A checkpoint leaves the original active deadline and working managed
orders in place. Reopen using explicit `restart` with the saved digest or use
standard confirmed STOP if continuation fails.

After durable operator confirmation, the application checks for evidence
likely to expire before final admission and can re-observe it inside the same
startup deadline. The final accounting and strategy checks still require the
same reviewed plan and a quote no more than five seconds old. If START
latches STOP before any plan or placement admission, confirmed STOP can
complete read-only authenticated account reconciliation without an adapter.

Strategy STOP latches the exposure interlock first, queues cancellations only
for registry-bound managed strategy orders, then performs authenticated REST
order/trade/account reconciliation. It retains any resulting base holdings.
Do not delete or replace the run database when a command, managed order, fill,
reservation, or account snapshot remains unresolved.

## Testnet server-time compensation

The Testnet application uses a process-local clock discipline implemented in
`gridlab/runtime/testnet_clock.py`. It reads Binance Spot Testnet's public
`GET /api/v3/time` endpoint and never changes Windows or operating-system time,
so it does not require administrator rights. The corrected clock supplies event
times and signed REST and WebSocket API timestamps for this Testnet composition.

Startup takes three samples and requires at least two usable samples. A sample
must have a round trip no longer than 1,000 ms, a host offset within 5,000 ms,
and no more than 100 ms disagreement between wall-clock and monotonic elapsed
time. The accepted offsets must span no more than 500 ms. The lowest-round-trip
sample anchors effective UTC to the Binance server timestamp; monotonic elapsed
time advances it between network reads. The estimated uncertainty includes
half the selected round trip, half the sample spread, wall/monotonic disagreement,
and a 1 ms timestamp-resolution allowance.

Before new order placements, the application requires both a recent calibration
and an independent server-time observation. The absolute corrected residual plus
its uncertainty must remain within policy
`binance-spot-testnet-clock/v2`'s effective bound of 800 ms. The combined
calibration and validation uncertainty is also capped at 800 ms; the
independently measured corrected residual remains capped at 500 ms.
Calibration uncertainty and sample spread are each capped at 500 ms, calibration
and validation round trips at 1,000 ms, and calibration age at 90 seconds. These
limits are inclusive and apply only to this Binance Spot Testnet composition.
Calibration refreshes every 60 seconds. A failed or stale refresh blocks new
placements. The last corrected estimate remains available for reads, order
cancellation, and reconciliation while the application recovers.
If startup never obtains a usable calibration, the local clock is used only for
signed read/cancel attempts; the placement guard remains closed. A separate
server-time observation must validate the corrected clock after every successful
calibration. The safety residual is computed from that independent observation,
not from the samples used to estimate the offset. A detected wall-clock jump or
server-time step invalidates placement readiness.

The policy keeps the existing conservative calculation: validation uncertainty
is the validation round trip divided by two and rounded up; combined uncertainty
is calibration uncertainty plus that contribution; and the effective bound is
absolute corrected residual plus combined uncertainty. No observation is rounded
down for a safety decision. Binance separately checks each signed request's
actual timestamp: it must be less than server time plus one second, and its age
must be within `recvWindow` both before processing and before forwarding to the
matching engine. The Testnet client retains `recvWindow=5000` ms. The internal
800 ms uncertainty bound is project policy, not a Binance guarantee; it does not
guarantee acceptance of an individual request. See the [official Spot Testnet
REST timing security rules](https://developers.binance.com/en/docs/products/spot/testnet/rest-api#timing-security).

Clock limits are fixed by the Testnet component; there are no environment
overrides that can disable or widen `binance-spot-testnet-clock/v2`. These limits do not change Paper,
production, first-live, or generic exchange clock requirements. The read-only
`plan-preview` and active-session evidence report includes a redacted
`clock_sync` object. `raw_local_clock_deviation_ms` reports host-minus-server
deviation (positive means the host clock is ahead), while
`applied_correction_ms` reports the signed milliseconds added to host time.
`calibration_quality` independently reports sample count, round-trip latency,
sample spread, correction uncertainty, validation latency, freshness, and health.

This component is composed only by the Binance Spot Testnet application through
the `PlacementClock` port. To disable or replace it for another runtime, compose
that runtime with its own `ClockSource`/`PlacementClock` implementation and do
not import `testnet_clock.py`; the strategy engine does not change. Paper
composition is unchanged, and a future live clock policy can use a separate
implementation.

### Historical atomic-renewal replay

The preserved diagnostic
`.studio/testnet/m3-eth-15-150-20261210-atomic-renewal.json` has SHA-256
`aa7165fb43d97b7365c34df0c23e1100e18e6e860abb764e069b515547614ce7`.
The replay independently reconstructs all 38 observations using
`ceil(validation RTT / 2)`, adds the recorded calibration uncertainty, then adds
the absolute corrected residual. The reconstructed combined uncertainties and
effective bounds match the recorded values for all 38 observations. The first
five startup observations and the remaining 33 scored runtime observations give:

| Effective-bound limit | Startup rejected | Runtime rejected |
| ---: | ---: | ---: |
| 500 ms | 4/5 | 9/33 |
| 600 ms | 1/5 | 0/33 |
| 750 ms | 0/5 | 0/33 |
| 800 ms | 0/5 | 0/33 |

The maximum effective bound was 724.5 ms at startup and 554.5 ms during scored
runtime; the maximum absolute scored residual was 48.5 ms. The historical
diagnostic recorded 8.797 seconds of clock-related unavailability and 1.672
seconds of quote-related unavailability. Holding all other runtime behavior
fixed, removing the recorded clock interruptions gives a retrospective estimate
of `(300 - 1.672) / 300 = 99.4427%` readiness. This is not a measured result:
changed clock decisions can alter calibration timing, retries, and scheduling.
Historical replay does not replace fresh external validation.

The strategy receives real Testnet market observations. The application does
not use the Paper simulator, production candles, synthetic regimes, or public
aggregate trades as proof of authenticated execution.

## Startup and operator commands

Run the local CLI from the isolated Ticket 164 worktree root. Credential
requiring actions lazily read `.env.testnet.local` from that checkout root;
process environment values override the file. The file is ignored by Git and
must remain local. The optional PowerShell block below loads it into the current
process without printing its values or placing them in arguments or shell
history:

```powershell
$testnetEnvFile = (Resolve-Path -LiteralPath '.env.testnet.local').Path
Get-Content -LiteralPath $testnetEnvFile | ForEach-Object {
    if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
        [Environment]::SetEnvironmentVariable($matches[1], $matches[2], 'Process')
    }
}
$env:PYTHONPATH = (Resolve-Path -LiteralPath '.\gridlab\src').Path
$python = 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe'
& $python -m gridlab.runtime.testnet_application config
```

The `config` command does not resolve credentials, read the database, or call
the exchange. `status` and `plan-preview` on an existing database read the local
journal and do not load credentials or call the exchange. A first-run
`plan-preview` collects authenticated read-only startup evidence and initializes
the separate Testnet journal; run it only after the controller has reviewed and
passed M1's recorded lifecycle checks. It does not confirm START or submit an
order. Use its saved digest for START:

```powershell
& $python -m gridlab.runtime.testnet_application status --evidence-file '.studio/testnet/status.json'
& $python -m gridlab.runtime.testnet_application plan-preview --evidence-file '.studio/testnet/plan-preview.json'
$planPreview = Get-Content -LiteralPath '.studio/testnet/plan-preview.json' -Raw | ConvertFrom-Json
$planDigest = $planPreview.preview_digest
& $python -m gridlab.runtime.testnet_application start --confirm-start --confirm-plan-digest $planDigest --operator-id 'local-testnet-operator'
& $python -m gridlab.runtime.testnet_application stop --confirm-stop --operator-id 'local-testnet-operator'
& $python -m gridlab.runtime.testnet_application restart --confirm-start --confirm-plan-digest $planDigest --operator-id 'local-testnet-operator'
```

`start`, `stop`, and `restart` load the local Testnet credential only after the
command is selected and fetch authenticated account/order/trade overlap. START
requires the exact unexpired saved plan digest. Restart requires that same
saved digest, applies a new explicit START, and then asks the runtime to
reauthorize only the persisted plan after fresh reconciliation; continuation
cannot reset counters or extend the original active boundary. STOP
requires its separate explicit confirmation and retains holdings. Restart
reopens the original seed and persisted budget before continuation; it does not
rebuild the seed from fresh candles. Evidence excludes credential values.
`status` against an absent database reports `NOT_INITIALIZED` without loading
credentials or contacting Binance.

For an existing run, plain `plan-preview` reads the saved digest locally. If
fresh market/account/rules/safety evidence changes the exact plan terms and
START refuses the saved digest, request a fresh preview only when that plan has
not already been admitted:

```powershell
& $python -m gridlab.runtime.testnet_application plan-preview --refresh --evidence-file '.studio/testnet/plan-preview.json'
$planPreview = Get-Content -LiteralPath '.studio/testnet/plan-preview.json' -Raw | ConvertFrom-Json
$planDigest = $planPreview.preview_digest
```

Refresh performs authenticated read-only reconciliation and replaces only an
unadmitted preview. Once initial placements are admitted, the preview is
immutable; changed terms require a new explicitly created run.

For an order-lifecycle smoke, set `$env:GRIDLAB_TESTNET_MODE = 'order-smoke'`
before first-run `plan-preview` and keep that mode for START and STOP. The saved
run limits are immutable and cannot be changed by switching the process
environment after initialization. The database and symbol also come from
process-level settings when not set in `.env.testnet.local`; repeat the same
`GRIDLAB_TESTNET_DATABASE`, `GRIDLAB_TESTNET_SYMBOL`,
`GRIDLAB_TESTNET_BASE_ASSET`, and `GRIDLAB_TESTNET_QUOTE_ASSET` values for every
CLI invocation. Otherwise the application defaults to `spot-runtime.sqlite3`
and BTCUSDT.

A first run must be initialized only from the typed seed matching its selected
mode. `order-smoke` uses
`build_testnet_diagnostic_runtime_seed` with current typed Testnet rules,
fresh authenticated account/order/trade overlap, a typed REST quote, calibrated
clock evidence, and explicit quote-only allocation. It persists no market-data
generation or strategy epoch. `strategy` uses `build_testnet_runtime_seed`
with its Kline warmup, current same-generation BBO, authenticated account
generation, and strategy safety evidence. Both paths persist to the separate
Testnet database; initialization refuses to replace an existing database. Do
not switch the mode of an existing database. No order command may run until
M1's recorded lifecycle review has passed.

The diagnostic order is created from the saved exact preview and freshly
validated readiness. Its intent and reservation are persisted before network
dispatch. A stale/expired preview, stale account or quote evidence, unavailable
clock calibration, unsupported venue rule, or allocation/risk-limit mismatch
blocks placement. Cancellation and reconciliation remain available so STOP can
finish safely even when placement readiness has expired.

The user has deferred rotation of the Testnet credentials previously pasted in
chat for this bounded Testnet task. The current authorized run reads credentials
only from the ignored local `.env.testnet.local` file; it must not print, copy,
or commit their values. Rotate the key after this task and replace the local
values then. This deferral does not change the Testnet-only endpoint policy or
the fixed 25 USDT per-order, 50 USDT cumulative smoke, and 55 USDT managed-capital
limits; the user's availability of up to 250 USDT does not increase them.

## Evidence and redaction

Use the read-only `readiness-diagnostic --observe-seconds 75 --evidence-file <fresh-path>`
command with the configured Testnet strategy profile. It opens the public and
authenticated input paths and reports scope, stage timing, endpoint attempts,
queue timing, clock quality, sustained technical readiness, and strategy
eligibility. Observation is capped at 300 seconds after synchronization. The
command creates no runtime journal or operator authorization and uses no order
adapter. Reserve a fresh evidence path and keep the result with the execution
report. A later START requires a separate authorized, passing plan preview.

The local evidence report records the selected mode and symbol, opaque
environment/account/run/generation identities, configured limits, durable
counters, venue-rule identity, current market-data source, operator lifecycle,
managed-order outcomes, execution and fee facts, reconciliation findings, and
startup/active durations. It omits API keys and secrets. Testnet P&L is
diagnostic and is not evidence of production fill realism or profitability.
