# Ticket 164 — Runtime readiness architecture and diagnostic

- **Status** — Read-only readiness measured. Live M3 remains blocked.
- **Verified baseline** — Branch `codex/ticket-164-binance-spot-testnet`, HEAD `fc883719dc27ca9a6cb188d1112ca4b11580887c` (`Ticket 164: qualify recorded Testnet restart and STOP lifecycle`), parent `5cd7809f888754ae1c2ea0f605a6733db0bf0b3a`.
- **Scope** — Startup diagnosis, bounded readiness instrumentation and read-only Testnet measurement.

The source sequence below describes the verified baseline. The implementation and measured results describe this continuation.

## Executive summary

The recorded 2026-12-10 first-run preview failed at the readiness-deadline check immediately after authenticated open-order, account, and trade-overlap collection. The artifact records `TimeoutError` at `testnet_application.py:5242`, no database, no digest, and no order action. It has no stage timing, elapsed duration, request timeline, or clock report. The historical cause is therefore **unknown**; the available evidence does not establish that REST overlap alone consumed 300 seconds.

The source establishes the main systemic observability gap: a single monotonic deadline is created before credential loading and synchronous startup work, while the initial REST sequence is checked only after it returns. Safe GET retries are bounded individually, not by the remaining application readiness budget. The urllib timeout is passed to the underlying request, but the code does not establish a hard end-to-end deadline around DNS, all response reads, or a chain of requests. The proper next step is stage/request-level timing and a shared remaining-budget boundary, then evidence-led correction if measurements show a defect. Do not raise the configured 300-second deadline.

The source already has useful separation after the first authenticated origin snapshot: public market ingestion runs on a dedicated thread and feeds a bounded, lossless startup queue; financial state remains processed through runtime ingress. However, the pump starts only after the initial REST reconciliation, and startup remains largely serialized. The smallest architecture direction is to keep the current owners and typed evidence, make their readiness facts independently observable, and centralize the decision over a consistent freshness-bounded snapshot. Do not add a parallel state machine or move financial mutations onto concurrent workers.

## Verified baseline and evidence boundaries

- M0/M1/M2 are recorded PASS in the issue/report. M2 is an actual ETHUSDT Testnet order lifecycle; that is distinct from M3 startup and from profitability evidence.
- M3 live strategy remains BLOCKED. The latest preview stopped before public market startup, seed creation, or digest creation. No START or order action occurred.
- The supplied `.studio/testnet/m3-eth-15-150-20261210-joined-lifecycle-preview-exit.json` contains only the failed `plan-preview` exit summary. It does **not** contain the joined lifecycle identity, symbol, or capital profile. Its filename must not be treated as evidence of those fields.
- The consolidated report records a prior accidental BTCUSDT local preview/database caused by omitted process overrides; it had zero order bindings, outbox dispatches, authorized intents, or operator commands and was not used for START. That is not the ETHUSDT run.
- The successful M2 external lifecycle was ETHUSDT. The issue's newer intended M3 configuration is ETHUSDT with 150 USDT quote allocation, 0 ETH base allocation, 15 USDT principal per rung, 5 USDT fee headroom and 160 USDT managed-capital ceiling. Keep this explicit profile separate from historical BTCUSDT defaults and fixtures.
- The latest recorded failed preview's exception source and no-side-effect boundary are available, but its exact elapsed time and per-stage durations are not. The separate 489.5 ms clock validation is a distinct observation; it does not explain the earlier `clock_observation_unhealthy` refusal.

## Current architecture

`start_new_testnet_application` creates the readiness deadline from the injected monotonic clock before reading credentials. The normal REST API factory creates one Testnet transport and one `BinanceSpotTestnetClock`, attempts clock synchronization synchronously, then shares that calibrated clock with signed REST timestamps, evidence receipt times, and the placement guard. A failed initial calibration is retained as a placement-readiness failure while allowing read/reconciliation paths to proceed.

For a new strategy run, the current sequence is approximately:

```mermaid
sequenceDiagram
    autonumber
    participant CLI as plan-preview caller
    participant App as Testnet application startup
    participant Cred as Credential provider
    participant Clock as Clock discipline
    participant REST as Testnet REST API
    participant Market as Public market pump
    participant Stream as Private user stream
    participant Runtime as Isolated runtime / SQLite

    CLI->>App: start_new_testnet_application(config)
    App->>App: Set monotonic readiness deadline
    App->>Cred: Load local Testnet credential
    App->>Clock: Synchronize (up to SAMPLE_COUNT samples)
    Clock->>REST: GET /api/v3/time (safe-read retries per sample)
    REST-->>Clock: Samples / bounded failures
    App->>REST: GET exchangeInfo + fee-reserve rules
    REST-->>App: Venue rules and server-time evidence
    App->>REST: GET openOrders(symbol)
    App->>REST: GET account
    REST-->>App: Initial account origin evidence
    App->>App: Establish account generation and runtime identity
    App->>REST: REST overlap: openOrders, myTrades page(s), account
    REST-->>App: Typed order, execution and account evidence
    App->>App: Check deadline (currently after overlap)
    App->>Market: Start public connector / record pump
    Market-->>App: Generation, BBO/depth/kline events through bounded queue
    App->>REST: Fetch closed Kline bootstrap; consume market events
    App->>Stream: Connect and subscribe to authenticated user data
    Stream-->>App: Subscription receipt and private events
    App->>App: Refresh final strategy, account, clock and BBO evidence
    App->>Runtime: Build/admit seed only after readiness succeeds
    Runtime-->>CLI: Session/preview evidence (no START in preview)
```

This diagram describes source ordering, not measured durations. It omits mode-specific branches: the order-smoke path connects the private stream before its initial order/account reads, while strategy startup establishes the stream later. The 300-second deadline is anchored before credential/configuration-dependent synchronous work, but the selected HTTP policy's individual calls do not consume one shared deadline token. The deadline check after initial REST overlap proves only that the budget was exhausted by that boundary; it cannot attribute elapsed time to a particular stage.

On strategy restart, the application similarly establishes a deadline before credentials and performs `reopen_testnet_application` plus authenticated overlap before it starts replacement public market startup. It then reconciles Kline overlap, admits current market valuations, opens the private stream, and refreshes final readiness. STOP/cancel-only reopen intentionally takes a narrower path and is not gated by placement readiness; reconciliation and cancellation must remain available while placement is unhealthy.

The public market pump uses a dedicated daemon thread and a queue with `maxsize=market_config.max_buffered_frames`. It retries enqueue with bounded waits and does not silently drop records; a full queue creates backpressure. Queue occupancy, residence time, and per-stream frame throughput are not represented in the shown startup report. A synchronous REST call cannot stop the connector from draining until this finite queue fills; at that point backpressure is intentional and the queue's age/overflow safeguards still apply.

## Component responsibilities and proposed direction

Keep the existing boundaries:

- **Public market connector and record pump:** own public stream connection, generation/continuity, and bounded ingress delivery.
- **Testnet REST API and transport:** own endpoint paths, signing, safe GET retry policy, typed/redacted errors and response evidence.
- **Clock discipline:** own sampling, calibrated UTC derived from monotonic elapsed time, validation, uncertainty and placement-quality checks. `now()` does not perform I/O; synchronization and validation do.
- **Reconciliation:** own bounded open-order/trade/account overlap and completeness proof. `myTrades` is capped at five pages of up to 1000 records per overlap by default.
- **Application startup/session:** own orchestration, deadline, resource cleanup, required evidence ordering and the readiness decision boundary.
- **Runtime/SQLite:** own durable ordered event processing, current projections, accounting and atomic financial transitions.
- **Canonical strategy/safety:** own market-regime eligibility and placement authorization after technical evidence is available.

Recommended target: continuously maintained market evidence, independently refreshed account/order evidence, and independently calibrated clock evidence feed one immutable, generation-bound readiness snapshot. A single evaluator should report technical readiness separately from strategy regime eligibility. Startup may refresh a stale/recoverable pre-START fact within the existing deadline, preserving its original observation timestamp and provenance. Integrity conflicts, unexplained account changes, unresolved submissions, durable STOP/FROZEN, or mismatched generation remain hard refusals. Use bounded diagnostics in existing reporting; avoid a generic telemetry service or a duplicate lifecycle state machine.

Concurrency is reasonable for independent read-only evidence acquisition only if each result is tagged with the same account/market generations, capture interval, and deadline budget, then admitted as one coherent readiness snapshot. It is not justified for concurrent mutation of financial state. Market ingestion should stay independent of slower reconciliation/reporting, but queue backpressure must remain explicit and measured.

## Validation responsibilities R1–R7

| Requirement | Current implementation and compliance | Demonstrated gap / recommendation | Required for this milestone? |
|---|---|---|---|
| **R1 — Validate at trust boundary** | REST evidence is typed, endpoint/method checked by callers, payloads decoded into domain objects, environment and generation identities are checked; venue rules and market events have admission paths. | Add stage/request diagnostics without logging signed query strings or raw authenticated responses. Verify every new diagnostic endpoint/result uses existing decoders and identity checks. | Yes, for any new diagnostic/evidence path. No broad boundary rewrite demonstrated. |
| **R2 — Reuse validated immutable information** | Venue discovery, account generation, typed overlap evidence, and generation-bound market events are retained in the startup session; the calibrated clock is shared. | Startup repeats openOrders/account around initial origin and overlap, then refreshes at the decision boundary. Some repetition is intentional for consistency, but the evidence does not explain its latency cost. Measure calls and only remove a call if ownership, generation and freshness semantics remain proven. | Instrumentation yes; optimization only if measurements show it is material. |
| **R3 — Decision-critical checks remain in decision path** | Final readiness refreshes strategy input, account overlap and BBO; placement guard requires clock-quality evidence. Readiness is evaluated before START/placement and current risk/capital checks remain in canonical/runtime path. | Represent technical readiness and strategy eligibility as separate outcomes in the operator report; preserve per-fact age and reason. | Yes. |
| **R4 — Full historical audits outside every decision** | Runtime uses durable journal/projections and bounded REST trade overlap; startup/recovery collects bounded myTrades pages and verifies completeness. | Confirm no hidden full-history reconstruction in the active start/STOP path; existing architecture docs say Testnet avoids Paper-history reconstruction. Keep any full integrity audit in startup/recovery or dedicated audit code. | Maintain existing behavior; no new audit relocation is justified by this timeout alone. |
| **R5 — Bounded current-state projections** | SQLite-backed runtime and current account/order projections are used; market ingress and startup handoff queues are bounded. | Expose queue peak/residence and projection/reconciliation counts. Avoid repeatedly rebuilding historical state merely to explain readiness. | Yes, bounded measurements; code changes only if measurements reveal reconstruction cost. |
| **R6 — Durable ordered events and atomic financial transitions** | M1/M2 evidence and recorded M3 lifecycle report cover durable intents, ordered event handling, exact-once executions/fees, STOP/restart and reconciliation. | Preserve lifecycle regression and ensure diagnostics remain outside SQLite write transactions; do not parallelize financial mutations. | Yes, as a regression invariant. |
| **R7 — Market ingestion independent of expensive work** | Once started, the public connector drains on a dedicated thread into a bounded lossless queue while synchronous startup work proceeds. | In a new run the pump starts only after initial clock/rules/account/trade REST work; on strategy restart, runtime reopen/REST overlap precedes replacement pump. Measure this blind interval and queue behavior. If material, start the pump earlier only with a clear generation/queue ownership and teardown path. | Measure now; architectural change only if diagnostic shows meaningful interruption or delayed market readiness. |

## Confirmed defects and unconfirmed hypotheses

### Confirmed from source/evidence

- **Pre-deadline instrumentation is insufficient:** the failed attempt persisted only the final timeout category and source location, without stage timings, elapsed time, remaining budget, or request-level diagnostics.
- **Deadline is checked after blocking work:** first-run startup creates the deadline before credential load, clock synchronization, venue discovery, initial account reads and authenticated overlap, but checks only after overlap. Thus an overrun is detected late.
- **Per-call and whole-startup budgets are separate:** `request_safe_get` creates a fresh `total_deadline_seconds` for each request. It limits each attempt's timeout to that request's remaining budget, not the application deadline. `collect_rest_overlap_evidence` runs openOrders, each `myTrades` page, then account serially.
- **No historical attribution:** the artifact has no evidence to decide whether REST, retries, clock sync, local pauses, or other work consumed the 300 seconds.
- **Potentially misleading lifecycle naming:** the named failed preview artifact does not carry the joined lifecycle's symbol or allocation. The execution report must be the authority for lifecycle identity; the artifact alone cannot qualify it.

### Not established; test before changing policy

- DNS, TLS, socket/read behavior, server delay, retry/backoff, or local process suspension caused the timeout.
- Authenticated REST overlap consumed nearly all 300 seconds.
- Clock synchronization or an earlier 489.5 ms sample caused either external refusal.
- Market queue pressure, depth synchronization, or Kline bootstrap caused the failed first-run attempt; recorded failure occurred before market startup.
- Existing 500 ms clock threshold, 2 s queue-age bound, freshness limits or readiness deadline are technically incompatible with Testnet. No evidence here supports changing any limit.

## Historical attempt timeline — evidence available

| Boundary | Evidence | Elapsed / remaining budget |
|---|---|---|
| Readiness deadline initialized | Source: `start_new_testnet_application`; configured default is 300 seconds. | Exact monotonic value unavailable. |
| Credential, clock, rules, initial account and overlap work | Source ordering verified. | No attempt-level stage timestamps. |
| Deadline check after origin REST overlap | Source location `testnet_application.py:5242`; exception artifact points to this line. | The deadline was expired at check; actual elapsed and amount over budget are unavailable. |
| Public market startup / seed / persistence | Failure occurred before these steps. | Not reached; no database, digest, START, or order action. |

Do not infer a 300-second REST duration from the point at which the timeout was raised. Preserve the precise conclusion: startup had exceeded its monotonic readiness deadline by the post-overlap check, but the original delay's stage and cause are unknown.

## Implemented diagnostic architecture

`readiness-diagnostic` opens the same fixed-endpoint Testnet REST, clock, public connector, Kline bootstrap and authenticated user-stream clients as the application. It shares initial origin and overlap validation with the new-run launcher. Once the public pump has a generation, the consumer continues checking market records while a separate bounded worker revalidates the clock, fetches closed-Kline history as required, and refreshes authenticated account and order evidence. Refreshes use the inclusive initial trade cursor and refuse a conflicting execution or unexpected account update. A replacement public generation clears BBO evidence and requires a REST Kline overlap before the new generation can become technically ready.

The diagnostic evaluates the pure canonical seed builder only after required technical observations agree. Any strategy refusal is reported separately. The entry point cannot initialize SQLite, authorize START, build a placement adapter, send order requests, or send cancellations. It consumes authenticated private stream frames to establish subscription and continuity. Authenticated REST remains the account and trade reconciliation source. No financial state is modified concurrently.

The first-run preview now binds its original 300-second deadline into the safe GET and clock clients. The diagnostic uses the same expiry for its startup work, then permits only its bounded observation window. Both paths stage the duration of major preparation operations. Safe GET accounts for the shared deadline, local retry deadline, and per-attempt limit. Late responses are rejected. Clock calibration shares a finite read span across samples, and the HTTP body reads have chunk and byte limits. Synchronous resolver or platform I/O stalls are not preemptible by Python's socket timeout. A blocked daemon refresh at observation end is reported, and cleanup time is distinct from observation time.

The first-run baseline has approximately 112 seconds of nominal per-call safe-read budgets before the old post-overlap check when no fee-reserve symbols are configured. This consists of three clock samples, two discovery requests, two origin reads, and at most seven overlap calls under the default five-page cap. This is a sum of configured budgets, not a proof of wall duration. The historical 300-second incident has no request timeline or exact monotonic anchor, and the external diagnostics cannot retroactively identify its cause.

## Measured diagnostic results

| Measurement | Initial instrumented observation |
|---|---|
| Profile | Binance Spot Testnet ETHUSDT, 150 USDT quote, zero ETH, 15 USDT principal, 5 USDT fee headroom and 160 USDT managed-capital limit |
| Time to first technical readiness | 20.094 s, measured from the original startup anchor |
| Clock calibration / venue / origin | 1.328 s / 0.844 s / 0.422 s open orders and 0.453 s account |
| Private subscription | 1.359 s |
| Public depth snapshot / bridge | 0.561 s request / 6.407 s bridge |
| Full authenticated overlap | 32 stage entries, 43.813 s cumulative; 1.369 s mean and 1.719 s maximum in the captured stages. 31 completed trade pages including the initial page |
| Fast GET attempt counts and maximum duration | Time 22 at 516 ms; exchange information 1 at 438 ms; open orders 33 at 625 ms; trades 32 at 468 ms; account 33 at 766 ms |
| HTTP retries and backoff | Zero. One account transport error at the observation boundary; it did not occur during original synchronization |
| Clock samples and checks | Last calibration used 3 samples and 213 ms uncertainty. Eight validation checks healthy. Last validation 422 ms RTT, 424 ms uncertainty, residual −4 ms; applied correction +79.042 ms |
| Market frame counts and rates | bookTicker 20, depth 20, Kline 9. Rates for the trace window 0.224, 0.224 and 0.101 frames/s, respectively |
| Queue peaks | Raw 2 frames / 2621 bytes. Application handoff 3 frames |
| Queue residence p50/p95/max | Raw 0/0/16 ms. Handoff 0/14/31 ms |
| Final sample ages | Account 2.188 s; BBO 5.375 s; strategy receipt 3.719 s; latest candle close 15.035 s |
| Elapsed technical readiness | 40.202 of 89.422 trace seconds, 44.96%. This first trace includes pre-ready market acquisition; the configured post-sync window is 75 s |
| Longest uninterrupted readiness | 10.328 s. Six ready-to-unready transitions, all with `current_bbo_unavailable` |
| Loss intervals | 45.470 s BBO alone, 0.625 s BBO plus clock not yet validated, 3.125 s BBO plus Kline evidence stale. Per-interruption durations are retained in the JSON |
| Unattributed startup elapsed | 4.923 s outside captured stage spans, including market waiting not individually isolated by the first measurement |
| Strategy eligibility | Eligible on a technically ready observation, tracked independently |

The dominant measured readiness loss is infrequent current Testnet BBO observations. Neither raw-frame residence nor application handoff residence approached the 2-second raw-frame limit during this run. No request or clock result here establishes the cause of the historical timeout. The follow-up diagnostic is justified by explicit frame inter-arrival and post-sync uptime metrics, which separate feed cadence from queue delay and remove pre-ready time from the sustained-readiness result.

### Follow-up with per-stream gaps and post-sync uptime

| Measurement | Follow-up result |
|---|---|
| Startup / total process span / process CPU | 14.968 s to first technical readiness, 95.296 s including cleanup, 2.516 s CPU |
| Initial and ongoing stages | Clock calibration 1.344 s. Venue discovery 0.844 s. Origin open orders 0.422 s and account 0.453 s. Private subscription 1.281 s. Public pump launch, credential loading, and stage startup overhead measured below 1 ms at the reported clock granularity. |
| REST overlap / Kline / clock / strategy stages | 30 completed overlap stages, 41.832 s total and 1.640 s max. Seven Kline stages, 6.562 s total, including the server-time read and public Kline fetch. Six clock revalidation stages, 3.813 s total. Two strategy checks, 32 ms total. Raw public depth snapshot took 0.514 s, followed by a 7.766 s sequence bridge. |
| Safe GET attempts and mean/max ms | Account 31 at 542/781; exchangeInfo 1 at 438/438; myTrades 30 at 416/453; openOrders 31 at 418/438; time 20 at 423/500. All returned 2xx. Zero retries and backoff. |
| Trade overlap | One initial page, 30 pages total. No refresh remained in flight at observation end. |
| Clock | Three samples in the final calibration. Seven healthy independent validations. Last RTT 453 ms, uncertainty 443 ms, residual +14.5 ms, correction +90.190 ms. |
| Public frame counts and rates | bookTicker 15, depth 19, Kline 5. Rates over the full sampled span 0.178, 0.225 and 0.059 frames/s. |
| Public frame gaps p50/p95/max | bookTicker 93/16781/16781 ms; depth 718/10406/10406 ms; Kline 6312/17985/17985 ms. Counts are 14, 18 and 4 gaps. Kline stream statistics include frames before the candle closes. |
| Queue peak; residence p50/p95/max | Raw peak 4 frames / 2763 bytes, residence 0/0/16 ms. Handoff peak 5 frames, residence 0/16/16 ms. |
| Last observation | Account 1.093 s, ETHUSDT BBO 8.718 s, closed-Kline receipt 10.047 s and close age 57.114 s. |
| Technical readiness | 36.359 of 75.000 s after synchronization, 48.48%. Longest uninterrupted interval 9.641 s. Six interruptions after ready, all associated with BBO. Five recovered within the window and the sixth was still down when observation stopped. |
| Recovery times | 5.204, 0.922, 5.921, 11.687 and 11.282 s. Before the first ready sample, clock validation and then closed-Kline evidence briefly coincided with BBO unavailability. |
| Unattributed startup span | 3.514 s outside captured stage spans, including public-event wait and main-loop scheduling. |
| Strategy | Eligible at a technically ready observation, measured independently. |

Both observations finished without starting an operator session, creating a database, persisting a preview, or sending an order request. The follow-up shows that the longest gaps occurred between public quote observations, while both queues remained nearly empty. The small number of observed intervals and volatile Testnet liquidity limit generalization. The readiness evidence supports keeping the existing quote freshness limit and qualifying a source that can supply observations within it.

## Market-data architecture inspection

The Testnet market subscription already contains both `symbol@bookTicker` and `symbol@depth@100ms`. `TestnetApplicationConfig.market_data_config()` disables raw and aggregate trades, leaves the aggregate reconciliation policy unset, and retains the depth stream. The follow-up diagnostic observed 15 bookTicker frames and 19 incremental depth frames. The earlier redacted aggregates cannot align individual depth or Kline frames with each ticker silence or prove top-of-book agreement. The connector checks the snapshot bridge and subsequent diff ranges, but Testnet does not instantiate the optional book reconstruction that emits `DepthDerivedBBOObservation`.

`_BinanceGenerationObservationPipeline` constructs `BinanceDepthDerivedBBOBook` only when an explicit `aggregate_trade_reconciliation_policy` is present. Testnet has aggregate-trade reconciliation disabled. Its connector still retrieves and bridges a REST snapshot, but the optional pipeline never installs it into a maintained price-level book or emits `DepthDerivedBBOObservation`. That reusable book validates snapshot identity and age, requires contiguous diff coverage, retains original exchange event and local receive times, and invalidates on gaps, stale evidence, crossed quotes, or coverage failures. Its durable processing path is Engineering Paper.

The prior 75 seconds came from the selected CLI observation window, which starts at technical synchronization. Startup and cleanup run on separate clocks from that sampling window.

The official documentation to validate against is [Binance Spot Testnet WebSocket streams](https://developers.binance.com/en/docs/products/spot/testnet/web-socket-streams) and [Binance Spot Testnet REST API](https://developers.binance.com/en/docs/products/spot/testnet/rest-api). In particular, bookTicker is change-driven; silence alone does not distinguish an unchanged book from a delivery/connection problem. Incremental depth is also event-driven and requires its snapshot bridge and update-ID continuity rules before it can serve as locally reconstructed book evidence. A REST snapshot independently observes a book at its response time but does not establish WebSocket continuity. A partial-depth stream is a distinct shallow-book observation and does not provide diff-depth sequence continuity.

### Alternatives for resolving the five-second BBO evidence gap

| Alternative | Correctness and source semantics | Provenance, continuity and freshness | Request weight, latency and runtime/recovery implications | Preliminary assessment |
|---|---|---|---|---|
| **A. Reuse synchronized depth-derived BBO** | Reuses the existing exact-decimal local book with snapshot bridge, ordered absolute-quantity diffs, and fail-closed sequence-gap handling. It can provide current best bid/ask while bookTicker is quiet, provided depth remains valid. Snapshot coverage remains bounded; it cannot assert knowledge beyond the snapshot boundary. | The derived observation already carries symbol, transport/depth generation, snapshot identity and update IDs, exchange event time, local receive time, policy identity, and source payload identity. Each diff creates its own BBO identity. A socket generation change, stale data, or sequence gap must invalidate the book and require a new snapshot/bridge. This proves continuity only for this depth source after the bridge, not for bookTicker. | Requires one bounded depth snapshot on initial synchronization/recovery and bounded local book maintenance; no periodic REST polling while sequence-validated updates remain current. Snapshot request weight depends on requested depth. Snapshot/bridge adds startup and recovery latency; rebuilding can be delayed by sparse depth events. Runtime code can reuse `BinanceDepthDerivedBBOBook`, but Testnet needs a configuration/ownership path and a common validated quote interface. | Highest existing implementation reuse for a continuously maintained quote, but it does not make the *depth stream* periodic: if depth is silent too, its last observation ages and must fail closed under the unchanged policy. |
| **B. Partial depth5 as an independent periodic BBO source** | Supplies shallow top levels periodically and can independently observe the top quote. It avoids inferring continuity from bookTicker silence, but does not have the same snapshot-plus-diff update-ID bridge contract as the local diff book. Treat it as its own sampled source, not a continuity proof. | Every partial-depth message needs its own generation, receipt time, payload identity, and source-specific observation identity. Freshness can be bounded by local receipt and (where supplied) event time; reconnect must begin a new source generation. Agreement with a prior quote confirms values at that instant only. | WebSocket avoids a REST request per sample; message cadence and interval availability must follow the documented Testnet stream behavior. Adds another stream, parser/event variant, provenance path and independent health state. Recovery is a resubscription/reconnection, without local diff-book reconstruction. | Simpler than diff reconstruction only if the required Testnet cadence and message semantics are confirmed; it offers shallow sampled evidence rather than sequence continuity. |
| **C. On-demand REST order-book snapshot** | An exact snapshot can independently confirm current bid/ask at response time. It cannot prove WebSocket delivery continuity, nor should it be used to rewrite a newer observation. | Requires request-start and response-receipt times, endpoint/method/status, response hash, symbol, environment, and a distinct identity. Late responses must lose to newer admitted market evidence; conflicting observations need an explicit fail-closed policy. Snapshot time is the observation boundary, not a WebSocket event timestamp. | A single bounded request only when evidence approaches expiry limits traffic; avoid polling while a valid current source already satisfies freshness. Weight depends on requested depth, and request latency plus timeout/rate-limit backoff can leave no current evidence before a five-second deadline. Keep the request on a worker so it cannot block market ingestion. Recovery is straightforward but repeated Testnet lag/rate limits may cause readiness loss. | Useful independent confirmation or fallback fact, but alone it is not evidence that the event-driven stream remained connected and does not guarantee a response inside the existing freshness window. |
| **D. Hybrid: validated WebSocket evidence with bounded REST confirmation** | Retains a validated WebSocket source as primary and asks REST for a separate, bounded confirmation only when needed. It can detect disagreement and avoid needless polling while evidence remains fresh. REST does not patch or re-time a WebSocket stream. | Preserve source-specific event/receipt/request/response times, identities, symbols, and generation bindings. Select only a response that is current at its receipt and not older than a newer admitted observation; conflicting live facts fail closed. REST confirms the snapshot values, not the WebSocket's continuity. | Conditional requests bound request frequency and weight; one in-flight request plus cooldown/backoff bounds load. Latency and rate limiting remain a readiness risk. Requires request scheduling, race handling and conflict policy in addition to the selected WS source. | Adds independent confirmation but more runtime state and failure modes. Whether it is justified depends on the live diagnostic and the chosen WS source's continuity contract. |

Accounting, strategy, and safety require the same validated quote for a decision. A REST response, direct bookTicker event, and depth-derived observation each have separate provenance.

### Selected design

The application previously required the `book_ticker` representation in seed funding, fee-reserve marks, Kline and BBO ingress, final readiness, restart, the active loop, and the diagnostic. `isolated.py` additionally required the canonical BBO source stream to appear in the generation subscriptions. That requirement is appropriate for a WebSocket frame. The new durable admission exception is limited to the exact REST depth schema, an active Testnet generation subscribed to the configured diff and quote streams, and a byte-exact reconstruction of the quote and canonical request/response provenance. Engineering Paper's separate reconstructed-depth contract remains in place.

Select **D**, keeping validated WebSocket BBO primary and requesting a small REST snapshot only near quote expiry or when a bridged generation has no current quote. The previous observed 10.406-second depth gap shows why option A alone cannot meet this five-second policy. Option B's documented cadence remains unverified on this environment. One 300-second credential-free observation attempted to capture the three streams and REST comparisons, but writing its final artifact to the feature checkout failed with Windows permission denial. The measurements were held in memory and could not be recovered. The observation was not repeated. The lack of updates in the historical artifact therefore cannot be attributed to an unchanged book, transport loss, subscription fault, or missing observations for each interval.

The hybrid reuses the bounded connector and its diff bridge, the existing depth snapshot parser, `BestBidOffer`, safe-GET timing and backoff, the typed ingress path, and the existing accounting mark projection. A quote that approaches three seconds can trigger one public `GET /api/v3/depth` with `limit=5`. The process permits one in-flight request, at least one second between requests globally, and at least three seconds per symbol. Each read has a two-second total bound. HTTP 418 or 429 pauses future quote reads according to Retry-After or a conservative default. Each attempted read costs five request-weight units under the documented schedule. The larger connector bootstrap read is separate.

The application considers pending WebSocket records before a completed REST read. It refuses to refresh across a closed or replaced generation, below the latest accepted diff update, or after a competing quote displaced the request's original mark. Source equality on an update ID is checked with exact decimal bid, ask and quantities. A conflict fails closed. From a REST receipt we know the exact local request interval and update ID, while the exchange snapshot omits an exchange timestamp. The five-second test therefore uses request start as the conservative observation time and retains actual response receipt separately. A same-update, unchanged REST book is a new observation with a distinct identity. The diff stream continues to prove its own continuity and never uses a REST quote to patch a gap.

#### UML component diagram

```mermaid
flowchart LR
    venue["Binance Spot Testnet public market"]
    connector["«component» Public connector<br/>queue and diff continuity"]
    selector["«component» BBO selector<br/>generation and update validation"]
    worker["«component» Single safe-GET worker"]
    typed["«component» BestBidOffer and canonical record"]
    accounting["Accounting, strategy, and safety"]
    diagnostic["Read-only readiness diagnostic"]
    venue -->|WebSocket| connector
    connector --> selector
    selector -->|near expiry| worker
    worker -->|public depth, limit 5| venue
    worker -->|timestamped snapshot| selector
    selector --> typed
    typed --> accounting
    typed --> diagnostic
```

#### UML sequence diagram

```mermaid
sequenceDiagram
    participant WS as Testnet WebSocket
    participant P as Bounded market pump
    participant Q as BBO selector
    participant R as Safe REST worker
    participant A as Accounting, strategy, and safety
    WS->>P: Generation and bridged depth diff
    WS->>P: bookTicker update
    P->>Q: Validate generation and retain ticker
    Q->>A: Deliver selected BBO
    Q->>R: Current quote approaches expiry
    par
        R->>R: Bound GET depth and record request/receipt
    and
        WS->>P: Continue consuming market records
        P->>Q: Apply newer evidence and generation changes
    end
    R-->>Q: Snapshot, update ID and receipt
    alt Current generation and valid unsuperseded evidence
        Q->>A: Deliver independently identified REST BBO
    else Expired, superseded or invalid
        Q->>Q: Discard response and retain freshness limits
    end
```

### Before and after the quote change

Both observations used the same ETHUSDT Testnet allocation of 150 USDT quote and zero ETH, with 15 USDT principal, 5 USDT fee headroom and the 160 USDT managed-capital ceiling. Individual orders, open orders and placement intents remained capped at 25 USDT, 4 and 8. The startup and active limits remained 300 seconds. The after observation ran `readiness-diagnostic --observe-seconds 300` once. The read-only diagnostic uses the same market-pump selection code as the strategy application. It has no trading journal, order adapter, or command authority.

| Metric | Before at `864fa67` | After |
|---|---:|---:|
| Startup to first technical readiness | 14.968 s | 12.296 s |
| Observation after synchronization | 75.000 s | 300.000 s |
| Technical readiness | 36.359 s / 48.48% | 282.279 s / 94.09% |
| Longest uninterrupted readiness | 9.641 s | 66.609 s |
| Ready-to-unready interruptions | 6 | 6 |
| Interruption durations | 5.204, 0.922, 5.921, 11.687, 11.282, and 3.625 s through cutoff | 0.422, 0.219, 14.735, 0.438, 0.438, and 1.469 s |
| Interruptions attributed to BBO freshness | 6, one coinciding with clock revalidation | 1, lasting 1.469 s |
| Selected quote sources | WebSocket bookTicker only | 83 WebSocket bookTicker and 70 REST depth observations |
| bookTicker frames, p50/p95/max gaps | 15, 93 / 16,781 / 16,781 ms | 83, 594 / 16,360 / 16,656 ms |
| Incremental depth frames, p50/p95/max gaps | 19, 718 / 10,406 / 10,406 ms | 116, 907 / 10,735 / 16,563 ms |
| Kline frames and last receipt/close age | 5, 10.047 / 57.114 s | 39, 6.719 / 43.148 s |
| REST quote confirmations | 0 | 77 attempts, all 2xx. 70 selected and 7 superseded or expired. Mean 418 ms, maximum 657 ms, no retries |
| Estimated REST quote weight | 0 | 385 units, plus 25 for the separate startup-depth snapshot |
| Estimated total REST weight over each capture | 1,485 units | 5,403 units |
| Account and trade overlap | 30 completed overlap stages, 41.832 s cumulative. Account GET mean/max 542 / 781 ms | 105 completed overlaps, account GET mean/max 528 / 1,687 ms |
| Last authenticated account age | 1.093 s | 0.187 s. One 0.219 s stale-account interruption |
| Last selected BBO age | 8.718 s | 1.594 s, REST depth |
| Queue residence p50/p95/max | Raw 0/0/16 ms, handoff 0/16/16 ms | Raw 0/0/16 ms, handoff 0/0/0 ms |
| Independent clock validations | 7 healthy | 23 healthy and 1 `corrected_clock_offset_exceeds_500ms` |
| Last clock validation RTT/uncertainty/residual | 453 / 443 / +14.5 ms | 437 / 436 / +13 ms |
| Market continuity failures | None reported during the window, no event-by-event correlation available | No generation closures or fatal connector incidents during observation. One successful snapshot bridge |
| Canonical strategy eligibility | Eligible at a technically ready observation | Eligible at the last classified technically ready observation |

The 14.735-second clock loss began with 12.829 seconds of `corrected_clock_offset_exceeds_500ms`, followed by 0.437 seconds without a current validation and 1.469 seconds of `clock_observation_unhealthy`. The three additional brief clock interruptions were `clock_not_validated`. No post-sync interruption was attributed to closed Klines. The seven unselected REST results share the `superseded_or_expired` category, so the specific subtype for the remaining quote interruption is unavailable. The observed 94.09% misses the 99% engineering target. A comparison across two market windows measures operational improvement without assigning all of the difference solely to the implementation.

Weight estimates use the documented weights and observed endpoint or completed-stage counts, including the public Kline and connector bootstrap snapshot requests. They cover different capture lengths and include startup. They are distinct from Binance's IP-wide used-weight headers. The Testnet scope of the selector and journal schema is explicit. A production integration would need separate endpoint, weight, cadence, and continuity qualification before reuse. [Spot Testnet REST request weights](https://developers.binance.com/en/docs/products/spot/testnet/rest-api)

The after artifact is `.studio/testnet/m3-eth-15-150-20261210-bbo-stability.json` in the canonical workspace, where output permissions were preflighted. SHA-256 `975e10974de61dff3b55f677d9f529d362e04010e2cd12178364ec055a688807`. The CLI exited 0 with `OBSERVED`, `order_actions: none` and no journal created. The artifact records no quote HTTP retry, no surviving authenticated refresh worker and no credential fields. The durable late-mark guard was finalized after diagnostic launch and executes only in journal processing. It was checked with the recorded application and runtime regressions.

## Source and deterministic verification

- `gridlab/src/gridlab/runtime/testnet_readiness.py` records bounded redacted stages, REST attempts, stream counts, queue timings, and elapsed readiness intervals. `testnet_application.py` composes the shared origin validation, optional preview instrumentation and the read-only diagnostic.
- `testnet_transport.py`, `testnet_private_api.py`, and `testnet_clock.py` propagate one remaining monotonic time budget through safe GET attempts, backoff, and clock sampling. `binance_public.py` exposes opt-in frame, queue, and depth timings without payloads.
- `test_ticket164_testnet_readiness.py` separates technical readiness from a canonical regime refusal, checks permanent account drift and the no-journal/no-adapter boundary, and exercises deadline and elapsed-time math. Transport tests cover slow attempts, late responses, retry timing and global cutoff. Existing connector tests cover depth bridge availability and delay, stale timestamps, queue residence and reconnect. Existing clock and application scenarios cover uncertainty, stale account evidence, long startup, digest gates and STOP during unhealthy placement readiness.
- The final affected selection used the shared venv with `PYTHONPATH=gridlab/src` and `python -B -m pytest -p no:cacheprovider -o addopts= -q --tb=short gridlab/tests/test_ticket164_testnet_readiness.py gridlab/tests/test_ticket164_testnet_application.py gridlab/tests/test_ticket164_testnet_runtime.py gridlab/tests/test_ticket164_testnet_clock.py gridlab/tests/test_ticket164_testnet_transport.py gridlab/tests/test_ticket164_testnet_public_market.py`. It passed **152 tests**, including the joined recorded M3 application.
- The final readiness-only run passed 5 tests, including a real preview entry-point regression that consumes 11 s across simulated calibration and authenticated reads against a shared 10 s budget. It records `origin_account` as the expired stage before any market pump or database opens. `tools/verify.py` selected `fast`. The version contract passed and the previously recorded runtime dependency cycle still stopped the architecture check. No new failing focused tests were observed.
- The joined recorded fixture is BTCUSDT with 25 USDT quote, 0.001 BTC initial base, 6.5 USDT rung principal, 5 USDT headroom and the 100 USDT default strategy cap. Its separate long-startup case overrides 150 USDT quote, 160 USDT cap, 15 USDT principal, and zero initial BTC. Neither is the external ETHUSDT run.

The hybrid's final focused selection passed **168 tests** across the seven `gridlab/tests/test_ticket164_testnet_{application,bbo,clock,public_market,readiness,runtime,transport}.py` modules using `python -B -m pytest -p no:cacheprovider -o addopts= -q --tb=short`. The separate `test_ticket108_binance_public.py -k 'depth_book or depth_derived_bbo or reconnect_starts_a_new_identity'` selection passed **41 tests**. This includes fresh synchronized depth-derived BBO and depth gap recovery in the existing depth book. The hybrid tests use controlled clocks for unchanged and changed REST quotes, 17 seconds of WebSocket quote silence, a competing quote, a stale response, a depth sequence gap, a disconnected and replaced generation, conflict, timeout and rate limiting. The joined recorded REST-source BTCUSDT lifecycle uses 150 USDT allocated, 160 USDT managed-capital ceiling, 15 USDT principal and zero initial base. It passes preview, START, fill, explicit restart, and stale-market STOP, and checks that safety reads the persisted selected bid and its observation time. That is local regression evidence. Neither recorded fixture represents an authenticated ETHUSDT strategy order.

Files changed in the hybrid continuation:

- `gridlab/src/gridlab/runtime/binance_public.py`
- `gridlab/src/gridlab/runtime/isolated.py`
- `gridlab/src/gridlab/runtime/testnet_application.py`
- `gridlab/src/gridlab/runtime/testnet_bbo.py`
- `gridlab/src/gridlab/runtime/testnet_private_api.py`
- `gridlab/src/gridlab/runtime/testnet_readiness.py`
- `gridlab/tests/test_ticket164_testnet_application.py`
- `gridlab/tests/test_ticket164_testnet_bbo.py`
- `gridlab/tests/test_ticket164_testnet_transport.py`
- `analysis-reports/testnet/ticket-164-runtime-readiness-analysis.md`
- `analysis-reports/testnet/ticket-164-execution-report.md`
- `.scratch/grid-trading-mvp-implementation/issues/164-binance-spot-testnet-strategy-execution.md`

## Recommendation

Keep external M3 blocked. The hybrid improved observed quote readiness, and the five-minute result still had material clock downtime, a brief account freshness loss, and one quote freshness loss. Preserve the existing gates. Partial-depth cadence and independently comparable frame-by-frame public delivery remain unverified. A REST timeout, rate limit, stale snapshot, or public generation failure can still remove decision readiness. The run exercises the actual read-only connectors and market selection, while the trading lifecycle, order consequences and STOP remain recorded-fixture evidence for this change.

Initial diagnostic evidence is `.studio/testnet/m3-eth-15-150-20261210-readiness-initial.json`. Follow-up evidence is `.studio/testnet/m3-eth-15-150-20261210-readiness-follow-up.json`. Their SHA-256 hashes are respectively `99581519d62fb75a18063128949dc00cd9ca462fe680f05bb94b7d4de554b6fb` and `afc5579bb007a650f9dec62dcf1fb359857ea5b7a03c9fd95899f719bbb87069`. Both diagnostics exercise read-only inputs. Neither establishes live M3 PASS.

## Clock validation and recovery from the 94.09% baseline

The `c4cbdf3` artifact establishes that a validation crossed the effective 500 ms bound. It also establishes why unavailability lasted 14.735 seconds. A failed clock check stayed in force until the next routine check, and the diagnostic published the resulting typed clock evidence only when the shared account/Kline worker completed. The artifact has final clock metrics and stage timings without the failed check's individual RTT, residual, or uncertainty. That prevents exact retrospective attribution to server timing, request-path delay or host scheduling within the round trip.

| Time from diagnostic start | Evidence |
|---:|---|
| 74.187–75.843 s | Previous scheduled recalibration and independent validation stage, 1.656 s total |
| 130.015–130.562 s | Later validation stage took 547 ms |
| 130.671–143.500 s | `corrected_clock_offset_exceeds_500ms` for 12.829 s |
| 143.500–143.937 s | `clock_not_validated` during replacement calibration verification |
| 143.937–145.406 s | Live discipline was validated while the consumer still retained the old rejected clock evidence, pending account overlap |

### Clock lifecycle and controlled reproduction

Calibration attempts three public server-time samples inside the shared REST budget. Each sample measures raw server-minus-host offset from the UTC wall midpoint, RTT from monotonic elapsed time, and the disagreement of the elapsed clocks. The sample filter requires RTT at most 1,000 ms, absolute raw offset at most 5,000 ms and wall/monotonic disagreement at most 100 ms. At least two samples must agree within a 500 ms offset spread. The lowest-RTT usable sample supplies the effective epoch. The calibration uncertainty rounds up half its RTT, half the offset spread, wall/monotonic disagreement, and a 1 ms allowance. Signing and independent observations use the effective time advanced by monotonic elapsed time. The OS wall clock is used for calibration and raw offset diagnostics.

The independent check compares Binance time with the effective request/receipt midpoint. It adds half that check's RTT, rounded up, to calibration uncertainty. The gate requires absolute corrected residual plus combined uncertainty at most **500 ms**. A calibration alone grants no readiness. Scheduled recalibration is every 60 seconds and calibration/validation must stay within the existing 90-second age bound. A rejected recalibration remains fail-closed with the existing refresh retry schedule.

The deterministic fixture calibrates with a +120 ms raw server-minus-host offset and about 420 ms RTT, advances wall and monotonic clocks together, then validates with 547 ms RTT and +25 ms residual. The same refusal results from about 211 ms calibration uncertainty plus 274 ms independent-read uncertainty and the residual, despite a stable host clock. A later short successful read restores readiness; a rejected reading never opens the gate. The fixture establishes that modest latency and residual together are sufficient. It does not reconstruct the exact failed sample. A large raw offset alone is corrected, and changing Windows time was neither required nor performed. Windows Time service status was unavailable to the process, so the historical host synchronization state remains unverified. [Spot Testnet server-time endpoint](https://developers.binance.com/en/docs/products/spot/testnet/rest-api#check-server-time)

The application rechecks a rejected independent sample after at least 0.5 s, with one clock read in flight. The diagnostic publishes each completed clock result independently from the account/Kline worker, keeps sampling market evidence, and retains per-check offset, residual, RTT, uncertainty, calibration age and wall-versus-monotonic disagreement distributions. Becoming eligible again still requires a passing independent measurement. There is a bounded gap while a freshly installed calibration awaits its independent check. The runtime's active path also uses the failed-validation retry schedule.

```mermaid
sequenceDiagram
    participant C as Testnet clock
    participant T as Public server time
    participant D as Readiness diagnostic
    participant A as Account and Kline worker
    C->>T: Three bounded calibration samples
    T-->>C: Epoch and measured round trips
    C->>T: Independent validation
    par Clock recovery
        T-->>C: Corrected bound exceeds 500 ms
        C-->>D: Publish clock refusal
        Note over C: Wait at least 0.5 s
        C->>T: New independent validation
        T-->>C: Passing corrected bound
        C-->>D: Publish fresh validated clock evidence
    and Account and market
        A-->>D: Publish authenticated account and Kline evidence
        Note over D: Continue consuming quote records
    end
```

### Completed public depth comparison

The collector opened its evidence file exclusively before opening its WebSocket. The writable location is the canonical workspace's local `.studio/testnet/` directory, while the feature checkout remains the source directory. This directory is untracked on the current main checkout. Use an absolute fresh path there and preflight create/write/close permissions before any authenticated diagnostic. The original evidence was preserved.

The credential-free ETHUSDT capture measured 295.029 s connected. `bookTicker`, incremental depth and partial depth5 produced 87, 94 and 63 frames. Their largest gaps were 16.713, 16.417 and 16.984 s. Partial depth5 median gap was 2.986 s, and 21 of its gaps exceeded five seconds. Partial depth continued in all 22 ticker gaps over five seconds. Incremental depth continued in 21 of those gaps, with no observed update-range gaps or regressions across the capture. The single receive timeout coincided with the planned observation end. That establishes sampling continuity evidence, while payloads outside the captured update ranges remain unknown.

Exact decimal comparisons at shared native update IDs matched on price and quantity on both sides for all 19 ticker/partial pairs, all 19 REST/partial pairs and all 7 REST/ticker pairs. There were 20 successful small public REST reads at 291.918 ms median latency. This establishes agreement for the comparable pairs and confirms that a WebSocket can keep delivering other valid data while the ticker is quiet. Partial depth5 itself did not meet the five-second freshness condition in this window. [Spot Testnet stream semantics](https://developers.binance.com/en/docs/products/spot/testnet/web-socket-streams)

Evidence file `.studio/testnet/m3-eth-20261210-public-depth-comparison-verified.json` in the canonical workspace. SHA-256 `1ae61e60d69cc8e2d2171f34291185755c9e877c0f241a1f8b84c580726c8d00`.

The quote fallback review found one in-flight bounded read, a one-second global schedule and three-second per-symbol schedule, existing safe-GET retry and throttle handling, and independent sequencing of WebSocket ingestion. Completion is rejected on generation replacement, a newer selected mark, an older update ID than observed depth, or request/receipt expiry. Same-update disagreement fails closed. The durable projection also compares observed and received times. No quote-source policy changes were made for clock recovery.

### Authenticated five-minute result

The same ETHUSDT profile ran once through the actual read-only connectors with `readiness-diagnostic --observe-seconds 300`. The process exited 0 with `OBSERVED`, zero order actions and no journal created. The startup-to-first-ready time was 63.844 s and the total process span was 369.172 s. One account transport operation was pending at cutoff, and the clock worker finished inside the window.

| Metric | Baseline `c4cbdf3` | Clock recovery build |
|---|---:|---:|
| Post-sync observation | 300.000 s | 300.000 s |
| Technical readiness | 282.279 s / 94.09% | 294.689 s / 98.23% |
| Total unavailable | 17.721 s | 5.311 s |
| Longest uninterrupted ready interval | 66.609 s | 54.844 s |
| Largest interruption | 14.735 s, clock validation and publication | 1.437 s, quote freshness |
| Selected quote sources over capture | 83 ticker, 70 REST | 113 ticker, 91 REST |
| REST quote confirmations over capture | 77 attempts, 385 weight units | 102 attempts, 510 weight units, all 2xx |
| Selected / superseded or expired REST quotes | 70 / 7 | 91 / 11 |
| REST quote RTT mean / max | 418 / 657 ms | 447 / 1,469 ms |
| bookTicker p50/p95/max interarrival | 594 / 16,360 / 16,656 ms | 0 / 16,250 / 16,656 ms |
| Diff depth p50/p95/max interarrival | 907 / 10,735 / 16,563 ms | 1,516 / 12,297 / 16,406 ms |
| Raw and handoff max queue residence | 16 and 0 ms | 16 and 47 ms |
| Last quote, account and Kline receipt age | 1.594 / 0.187 / 6.719 s | 2.312 / 2.391 / 7.031 s |
| Market continuity | One bridged snapshot, zero failures | One bridged snapshot, zero generation closures or fatal incidents |

#### Every post-sync interruption

| Start after synchronization | Duration | Observed cause |
|---:|---:|---|
| 52.438 s | 1.437 s | `current_bbo_unavailable` |
| 61.031 s | 0.328 s | `clock_not_validated` during scheduled calibration verification |
| 96.359 s | 0.875 s | `corrected_clock_offset_exceeds_500ms`, 44 ms residual + 468 ms uncertainty = 512 ms |
| 122.172 s | 0.437 s | `clock_not_validated` during scheduled calibration verification |
| 145.641 s | 1.000 s | `corrected_clock_offset_exceeds_500ms`, 51 ms residual + 457 ms uncertainty = 508 ms |
| 183.469 s | 0.344 s | `clock_not_validated` during scheduled calibration verification |
| 197.188 s | 0.437 s | `closed_kline_evidence_stale` |
| 244.703 s | 0.453 s | `clock_not_validated` during scheduled calibration verification |

All eight interruptions recovered within the window. Scheduled verification gaps accounted for 1.562 s and the two corrected-offset refusals accounted for 1.875 s. The quote and Kline losses accounted for the other 1.874 s. The trace reports the quote and Kline freshness gate causes. It does not tie the quote loss to a particular unselected response or establish the underlying Kline delivery delay. There were no post-sync account-age interruptions.

#### Clock distributions

There were 29 post-sync checks, of which 27 passed. Distribution values are in milliseconds unless marked seconds. The artifact includes the individual observations and the separate startup-inclusive distribution.

| Measurement | Minimum | p50 | p95 | Maximum |
|---|---:|---:|---:|---:|
| Raw host minus effective time | -75.013 | -64.711 | -53.398 | -52.070 |
| Selected raw server-minus-host offset | 61.218 | 65.013 | 73.600 | 73.600 |
| Corrected residual | -23.5 | 11 | 44 | 51 |
| Selected calibration RTT | 390 | 391 | 406 | 406 |
| Independent validation RTT | 375 | 422 | 484 | 515 |
| Calibration uncertainty | 199 | 216 | 241 | 241 |
| Combined validation uncertainty | 402 | 429 | 468 | 468 |
| Effective bound | 402.5 | 444 | 508 | 512 |
| Selected sample wall/monotonic disagreement | 0.654 | 7.728 | 11 | 11 |
| Calibration age (s) | 0.375 | 23.484 | 59.281 | 59.375 |

Before synchronization, the initial calibration selected a 516 ms RTT sample with 94.724 ms sample spread and a 313 ms calibration uncertainty. It caused 57 `clock_offset_uncertainty_exceeds_500ms` refusals. Even a 390 ms independent read gave a 508 ms combined bound before adding any residual. Effective raw offset stayed within tens of milliseconds and calibration age was within bounds. A lower-uncertainty recalibration allowed readiness. This is measured evidence of RTT and calibration uncertainty consuming the safety budget. It does not indicate a 500 ms Windows wall-clock error.

The sustained run used the independent revalidation worker and short retry. In response to the observed startup failure, the final code additionally makes recalibration due after two consecutive uncertainty-only failures, with at least five seconds between calibrations and the existing five-second backoff after recalibration failure. This avoids repeating a check for a full 60-second cycle when the installed estimate cannot validate. The replacement still requires an independent passing check. The early recalibration was added and verified locally after the only authorized external run. Its sustained Testnet effect remains unmeasured.

The engineering threshold remains **unmet** by 2.311 s of unavailable time. Periodic calibration verification, occasional latency/residual excursions, and quote and Kline freshness remain measured blockers. The last separate strategy classification was a `TestnetStartRefusal`; the captured build retained its category only. The final code retains its structured reason code in future diagnostics. External M3 remains blocked and needs separate strategy and order-lifecycle qualification.

Evidence file `.studio/testnet/m3-eth-15-150-20261210-clock-recovery.json` in the canonical workspace. SHA-256 `acb4c60ea0df50bcf2d84cb025bcf03e40171a736a0a01e47bfc1f4541b92046`.

Focused verification passed **29 clock, readiness, and BBO cases** including the separately selected diagnostic refusal-code case, plus **7 selected application tests** including the recorded REST-source lifecycle through restart and STOP. The two controlled clock regressions exercise fail-closed revalidation and the bounded early-recalibration trigger.

## Atomic calibration renewal and interruption attribution

The continuation starts from `4451c07`. The table replays the prior artifact's complete post-sync transition ledger. Local timestamps are the artifact's UTC start anchor plus monotonic offsets, displayed in Europe/Berlin on 2026-12-10. They carry the sampling resolution, while durations use the artifact's exact millisecond entries. Every interval contained one active refusal reason at the sampled transitions.

| Start → end (CET) | Duration | Initiating and sole recorded refusal | Observed recovery and attribution |
|---|---:|---|---|
| 18:45:23.072 → 18:45:24.509 | 1.437 s | `current_bbo_unavailable` | A qualifying quote returned. Source, fallback result and exact freshness age at transition were absent. Earlier snapshots establish sparse publication and 1,469 ms maximum REST latency across the capture. They do not distinguish source cadence, request latency, supersession, or scheduling for this interval. Avoidability unresolved. |
| 18:45:31.665 → 18:45:31.993 | 0.328 s | `clock_not_validated` | Independent check passed with the replacement calibration. Avoidable application handoff gap. |
| 18:46:06.993 → 18:46:07.868 | 0.875 s | `corrected_clock_offset_exceeds_500ms` | New independent check passed on the same calibration. At failure 44 ms residual + 468 ms uncertainty = 512 ms. Safety contract required refusal for that measurement. |
| 18:46:32.806 → 18:46:33.243 | 0.437 s | `clock_not_validated` | Independent check passed with the replacement calibration. Avoidable application handoff gap. |
| 18:46:56.275 → 18:46:57.275 | 1.000 s | `corrected_clock_offset_exceeds_500ms` | New independent check passed on the same calibration. At failure 51 ms residual + 457 ms uncertainty = 508 ms. Safety contract required refusal for that measurement. |
| 18:47:34.103 → 18:47:34.447 | 0.344 s | `clock_not_validated` | Independent check passed with the replacement calibration. Avoidable application handoff gap. |
| 18:47:47.822 → 18:47:48.259 | 0.437 s | `closed_kline_evidence_stale` | Current closed-bar evidence returned. Historical data omitted whether receipt age or close age expired and whether a REST or WebSocket update recovered it. Avoidability unresolved. |
| 18:48:35.337 → 18:48:35.790 | 0.453 s | `clock_not_validated` | Independent check passed with the replacement calibration. Avoidable application handoff gap. |

Non-overlapping attribution was 1.562 s of application handoff, 1.875 s of safety-required clock refusals, 1.437 s of quote freshness, and 0.437 s of Kline freshness. Total unavailability was 5.311 s. Fixing all four measured handoff gaps alone would leave 3.749 s unavailable, 0.749 s above the 99% budget.

### Scheduled verification and the safety contract

Starting normal background sampling was already compatible with retaining valid evidence. The disruption came at installation. The existing code set the replacement calibration and cleared the prior check before the independent request. The prior calibration and check had a 90-second age bound, while the replacements were scheduled at 60 seconds. At the end of each gap, the new calibration was only 0.375–0.438 s old. The four healthy results appeared 16–94 ms before their readiness transition, so consumer publication lag was a minor component. Starting earlier with the old installation sequence would move the gap earlier.

The replacement clock now collects a candidate, checks the recalibration step, and validates the candidate against a separate public server-time response before atomically installing it with its own check. The prior estimate and check remain usable under their original age checks until that installation. A confirmed inconsistent step, failed validation or expired prior still denies readiness. A test covers valid prior evidence during the candidate read, a rejected replacement and an already expired prior.

The uncertainty calculation includes half the selected calibration RTT and half the independent validation RTT. They bound two distinct request windows, and either path can be asymmetric. The calibration additionally allows for sample spread, wall/monotonic disagreement and timestamp precision. The actual residual checks can exceed 500 ms by 8–12 ms even when the combined uncertainty remains below 500 ms. There is no measured joint bound or guarantee that the two request asymmetries cancel. The existing uncertainty formula and 500 ms threshold are preserved.

```mermaid
sequenceDiagram
    participant D as Readiness or active runtime
    participant C as Testnet clock
    participant T as Public server time
    D->>C: Start scheduled renewal
    C->>T: Sample candidate calibration
    Note over C: Existing check retains its original expiry
    C->>T: Independently validate candidate
    alt Candidate passes
        C-->>D: Publish candidate and passing check together
    else Step or validation fails
        C-->>D: Refuse placement with recorded reason
    end
```

### Startup, market evidence, and strategy classification

All 57 high-uncertainty refusals in the prior artifact occurred before the scored window. They delayed first technical readiness to 63.844 s. Scoring still starts at the first mutually current technical sample and covers 300 seconds thereafter. Startup latency and refusal counts are reported independently. The quote path and the Kline receipt/close-age rules remain in force. The new trace records transition ages, the last Kline source, the pending-worker flags, categorized REST quote outcomes, observed used-weight headers and the advertised request-weight limit.

The prior capture made 102 quote reads costing 510 documented weight units across a 369.172 s process span, an average of approximately 83 quote weight units per minute. Its recorded utilization covered startup and carried no IP-wide weight header, so peak headroom could not be calculated from it. Its 11 rejected completions shared a single category, which prevented attribution to a specific update, snapshot or expiry. The newer trace keeps those outcomes independently while preserving the bounded request schedule and diff-depth validation.

Technical readiness describes the diagnostic input grounds, while strategy eligibility applies canonical plan and safety evaluation to those inputs. Execution authorization requires a fresh confirmed operator start and the runtime checks. External M3 qualification separately requires authorized execution and reconciled venue evidence. The prior strategy refusal record contains the exception category only. Source and timing support a reconstruction: the seed builder's explicit `TestnetStartRefusal` is `SAFETY_POSTURE_REFUSED`, the subscription handshake completed at about 6.719 s, and the last closed bar could not have been classified before approximately 333.144 s. The diagnostic supplied the subscription receipt as its private-stream freshness mark, so that mark exceeded the 300-second seed ceiling at that classification. This implies stale private-stream evidence for that check. The artifact does not carry its exact evaluation timestamp or any concurrent safety reason. The new diagnostic retains each evaluated decision and structured safety reasons.

### Single authenticated run after atomic renewal

The same ETHUSDT profile ran once for 300.000 scored seconds after synchronization. CLI exit was 0 with `OBSERVED`, zero order actions and no journal created. A read-only overlap worker was pending at cutoff, and the clock worker completed. The retained artifact is `.studio/testnet/m3-eth-15-150-20261210-atomic-renewal.json` in the canonical workspace. SHA-256 `aa7165fb43d97b7365c34df0c23e1100e18e6e860abb764e069b515547614ce7`.

| Metric | Before | Atomic renewal |
|---|---:|---:|
| Startup to first technical readiness | 63.844 s | 13.437 s |
| Rejected startup validations | 57 | 4 |
| Scored technical readiness | 294.689 s / 98.23% | 289.531 s / 96.51% |
| Total unavailable | 5.311 s | 10.469 s |
| Excess above three-second unavailability budget | 2.311 s | 7.469 s |
| Longest uninterrupted ready interval | 54.844 s | 104.344 s |
| Scheduled clock handoff gaps | 4 / 1.562 s | 0 / 0 s |
| Confirmed clock-quality refusal time | 1.875 s | 8.797 s |
| Quote / Kline freshness loss | 1.437 / 0.437 s | 1.672 / 0 s |

#### Startup recovery

The initial uncertainty was 293 ms at 515 ms selected calibration RTT. Three uncertainty-only rejections and one corrected-bound rejection occurred at 2.796, 6.968, 8.140, and 9.140 seconds from process start. One early recalibration began at 9.156 s, took 1.672 s and validated with 219 ms calibration uncertainty, 423 ms combined validation uncertainty, and 391 ms selected calibration RTT. The first rejected check to the passing check took 8.032 s. The last rejection to the passing check took 1.688 s. First technical readiness followed at 13.437 s once the remaining inputs were current. There was one initial calibration and one replacement attempt during startup, plus four scheduled renewal attempts in the scored window. Startup checks were outside the scored window in both runs.

#### Complete scored interruption ledger

| Start → end (CET) | Duration | Observed refusal and recovery |
|---|---:|---|
| 19:08:46.405 → 19:08:48.077 | 1.672 s | `current_bbo_unavailable`. Prior REST quote age reached 5.031 s. An older-than-observed-depth response had been rejected at 25.218 s from process start. The next valid REST quote recovered readiness at age 0.562 s. |
| 19:09:17.624 → 19:09:18.499 | 0.875 s | Corrected bound 510 ms. New independent check passed. |
| 19:09:32.155 → 19:09:34.155 | 2.000 s | Combined uncertainty 527 ms, then 511 ms on retry, after a renewal. A later independent check passed. |
| 19:09:58.437 → 19:09:59.327 | 0.890 s | Corrected bound 522 ms. New independent check passed. |
| 19:10:11.452 → 19:10:13.359 | 1.907 s | Combined uncertainty 503 ms for 0.891 s, followed by corrected bound 512 ms for 1.016 s. New independent check passed. The two reasons were successive. |
| 19:11:08.359 → 19:11:09.390 | 1.031 s | Corrected bound 538.5 ms. New independent check passed. |
| 19:11:34.671 → 19:11:35.812 | 1.141 s | Corrected bound 508.5 ms on renewal. New independent check passed. |
| 19:11:47.874 → 19:11:48.827 | 0.953 s | Corrected bound 503 ms. New independent check passed. |

The ledger contains no simultaneous refusal reasons. Non-overlapping attribution is 5.906 s for `corrected_clock_offset_exceeds_500ms`, 2.891 s for `clock_offset_uncertainty_exceeds_500ms`, and 1.672 s for quote freshness. The clock losses were actual failed checks, including candidate checks whose result immediately closed the gate. The absolute residual and uncertainty values support a valid refusal. Observed RTT includes external delivery and local execution time, so one-way network asymmetry and exact local scheduling contribution remain unattributed.

#### Clock, quote, and strategy measurements

The scored window had 33 clock observations. Of those, 24 passed, six failed the corrected bound and three failed combined uncertainty. Distributions are min / p50 / p95 / max.

| Measurement | Before | Atomic renewal |
|---|---|---|
| Residual (ms) | -23.5 / 11 / 44 / 51 | -48.5 / 10.5 / 43 / 48 |
| Independent RTT (ms) | 375 / 422 / 484 / 515 | 390 / 422 / 547 / 547 |
| Calibration uncertainty (ms) | 199 / 216 / 241 / 241 | 205 / 216 / 253 / 253 |
| Combined validation uncertainty (ms) | 402 / 429 / 468 / 468 | 400 / 435 / 511 / 527 |
| Effective bound (ms) | 402.5 / 444 / 508 / 512 | 403.5 / 456.5 / 538.5 / 554.5 |

The after run recorded 80 selected ticker quotes and 78 selected REST quotes, with 80 bounded REST depth attempts and 400 estimated quote request-weight units. Mean and maximum quote read latency were 443 and 828 ms. The two refused snapshots were older than observed depth and superseded by a newer selected quote, respectively. All depth reads returned 2xx. The highest observed one-minute used-weight header across traced endpoints was 1,156 against the advertised 6,000 limit, a measured margin of 4,844 units at that sample. REST quote weight averaged about 75 units per minute across the process span, including startup. No quote read was rate-limited.

Ticker interarrival p50/p95/max was 0/16,453/16,812 ms. Diff-depth interarrival was 1,297/16,406/16,766 ms. Kline frame interarrival was 5,750/31,953/53,032 ms, including in-progress updates. One startup snapshot bridged and there were zero fatal market continuity events. Raw and handoff residence peaked at 32 and 46 ms. Kline freshness caused no scored interruptions. The final ages were 2.578 s for the ticker quote, 2.219 s for the account, 10.547 s for the REST Kline receipt, and 33.246 s for its close.

Six canonical evaluations were eligible, including the last at 280.437 s from process start. The read-only window exercised no execution authorization. At cutoff the diagnostic subscription receipt was 306.880 s old. The last eligibility result belongs to its evaluated bar and does not establish a fresh private-stream mark for a later START.

The quote outage demonstrated a recoverable scheduling problem after an older snapshot was correctly refused. The final code permits one earlier retry after this specific refusal under the existing global one-second request spacing and backoff. It retains the full update-ID, freshness, and generation checks and returns to regular per-symbol cadence after the retry. Both successful and repeatedly stale retry paths passed locally. This correction was made after the one authenticated run, so its external effect remains unmeasured.

**The 99% acceptance criterion remains unmet.** Atomic renewal eliminated the application handoff gap, and early recalibration recovered the measured startup uncertainty. The scored window still had 8.797 s of clock-quality refusals. Even removing the whole quote interruption would leave the window below the acceptance criterion. No threshold, strategy setting, or M3 authorization changed.

Verification covered **61 distinct focused cases** across the Testnet clock, readiness, BBO and transport modules, plus **7 selected application cases** including the recorded REST-source lifecycle through restart and STOP. Verification used the workspace virtual environment with `python -B -m pytest -p no:cacheprovider -o addopts= -q --tb=short`. The two additional quote cases demonstrated rejection of the old snapshot, recovery within five seconds when the replacement was current, and return to normal spacing when the retry was also stale.

## Approved 800 ms Testnet clock policy

The continuation began at `f1fadd3`. Policy `binance-spot-testnet-clock/v2` raises the inclusive effective and combined uncertainty limits from 500 to 800 ms for Binance Spot Testnet. The absolute measured residual remains limited to **500 ms**. Calibration separately retains 500 ms maximum uncertainty and spread, 1,000 ms maximum sample and validation RTT, 90 seconds maximum evidence age, and the 60-second periodic refresh. The existing quote expiry, risk limits, account reconciliation, STOP, and restart behavior continue to apply.

Binance compares the actual signed timestamp with its server clock. A timestamp must be strictly less than one second ahead, and its age must fit the request window both initially and before forwarding. The Testnet connector retains `recvWindow=5000` ms. The internal uncertainty threshold leaves additional room for measurement quality while preserving the measured-offset gate. Request queuing, delivery delay, and exchange-side timing still affect individual signed request acceptance. [Binance Spot Testnet Timing Security](https://developers.binance.com/en/docs/products/spot/testnet/rest-api#timing-security)

The clock policy performs exact Decimal comparisons. Combined uncertainty adds half the independent validation RTT rounded up to the existing calibration uncertainty. The effective bound adds the absolute residual. The Testnet clock and durable diagnostic readiness/dispatch both use the same policy. The canonical measured-offset FROZEN rule, first-live qualification, and Paper policies continue to use their existing contracts. Order and authenticated read timestamp rejections clear Testnet placement clock readiness. A rejection during renewal prevents publishing that in-flight calibration, so recovery needs a fresh calibration and independent validation. Cancels and reads retain their existing safe paths.

```mermaid
flowchart LR
    C["Existing bounded calibration"] --> V["Independent Testnet validation"]
    V --> R{"Absolute residual ≤ 500 ms"}
    R -->|Pass| U{"Combined uncertainty and effective bound ≤ 800 ms"}
    U -->|Pass| A["Atomic calibration and check publication"]
    R -->|Fail| F["Placement clock refused"]
    U -->|Fail| F
    A --> G["Testnet readiness, durable validation and dispatch guard"]
    G -->|Binance timestamp rejection| F
    F -->|Bounded recovery| C
```

### Historical replay

The prior atomic-renewal evidence SHA-256 remained `aa7165fb43d97b7365c34df0c23e1100e18e6e860abb764e069b515547614ce7`. All 38 recorded calibrations, combined uncertainties, and effective bounds were reproduced with Decimal arithmetic. Calibration reconstruction used the selected RTT, spread, wall/monotonic disagreement and 1 ms precision allowance. The historical field `validation_uncertainty_ms` is the combined uncertainty. New observations preserve that field and separately retain the validation contribution and exact numeric strings. Historical records retain their original semantics and reason codes.

| Counterfactual effective bound | Rejected startup checks | Rejected scored checks |
|---|---:|---:|
| 500 ms | 4 / 5 | 9 / 33 |
| 600 ms | 1 / 5 | 0 / 33 |
| 750 ms | 0 / 5 | 0 / 33 |
| 800 ms | 0 / 5 | 0 / 33 |

The largest startup bound was 724.5 ms, the largest scored bound was 554.5 ms, and the largest scored absolute residual was 48.5 ms. Removing the prior 8.797 seconds of clock loss and retaining the 1.672-second quote loss would yield 298.328 ready seconds, or 99.4427%. This is a retrospective estimate. The changed clock decisions can change retries, calibrations, synchronization timing, and the market window.

### Verification

The controlled tests cover the inclusive 800 ms effective and combined bounds, the independent positive and negative 500 ms measured-residual limits, representative historical readings, and rejection just above each limit. Durable diagnostic preview/START and final dispatch pass a recorded 750 ms combined uncertainty plus 50 ms residual, exactly 800 ms. The clock tests also exercise calibration quality, stale and missing evidence, atomic renewal, early recalibration, and fail-closed timestamp rejection including a rejection during renewal. Tests that invoke START or order paths use recorded transports.

Commands used the workspace virtual environment with `PYTHONPATH=gridlab/src` and `python -B -m pytest -p no:cacheprovider -o addopts= -q --tb=short`.

- Clock, readiness, transport, BBO, Testnet public market, canonical safety posture, Ticket 27 adapter/signing, and Ticket 24 reconciliation selection passed 180 tests. The clock cases were superseded by the final clock-only result.
- Clock, application and isolated Testnet runtime selection passed 143 tests, including the recorded application lifecycle, REST-source lifecycle, restart, STOP and final dispatch. The clock cases were superseded by the final clock-only result.
- The final clock module passed 36 tests. Synchronized depth tests in `test_ticket108_binance_public.py -k 'depth_book or depth_derived_bbo or reconnect_starts_a_new_identity'` passed 41 tests.
- No failures or skips remained in these selections. Ruff found 20 baseline findings and zero new findings on the changed Python files. `git diff --check` passed.

### Single authenticated validation of the 800 ms policy

The authorized ETHUSDT Testnet run used the existing 150 USDT allocation, 160 USDT managed-capital limit, 15 USDT rung principal, 5 USDT fee headroom, 25 USDT order limit, four open orders and eight intents. The CLI exited 0 with `OBSERVED`. Both read-only workers completed at the cutoff. The redacted artifact is `.studio/testnet/m3-eth-15-150-20261210-clock-policy-800ms.json` in the canonical workspace. SHA-256 `cf425dfad87ba040232ebc63e22e6b9aa2dd25c7053d0d044d9e1ecc9eed6989`.

| Metric | Atomic renewal baseline | 800 ms policy |
|---|---:|---:|
| Effective and combined clock limits | 500 ms | 800 ms |
| Scored duration | 300.000 s | 300.000 s |
| Technically ready | 289.531 s (96.51%) | **299.110 s (99.70%)** |
| Total unavailable | 10.469 s | **0.890 s** |
| Clock downtime | 8.797 s | 0.890 s |
| Quote downtime | 1.672 s | 0 s |
| Kline downtime | 0 s | 0 s |
| Longest uninterrupted ready interval | 104.344 s | 184.672 s |
| Time to first readiness, excluded from scoring | 13.437 s | 12.812 s |
| Startup clock refusals | 4 | 0 |
| Runtime clock refusals | 9 | 1 |
| Median scored validation RTT | 422 ms | 422 ms |
| Median scored combined uncertainty | 435 ms | 456 ms |
| P95 scored effective bound | 538.5 ms | 583 ms |
| Maximum scored effective bound, including refusals | 554.5 ms | 2,694 ms |
| Eligible strategy evaluations | 6 / 6 | 6 / 6 |
| Trading commands | 0 | 0 |
| Trading journal created | No | No |

The unrounded evidence is 300.0 s observed, 299.10999999998603 s ready and 0.8900000000139698 s unavailable. Both acceptance checks passed, leaving 2.110 s of the three-second budget. The maximum outage was the single 0.890 s event.

| Start–end on 2026-12-10 (CET) | Duration | Initiating and concurrent reasons | Evidence and recovery |
|---|---:|---|---|
| 21:30:26.935996–21:30:27.825996 | 0.890 s | `clock_round_trip_exceeded` only | A public server-time validation took 2,657 ms against the unchanged 1,000 ms limit. The bounded retry independently passed at 438 ms RTT, 6.5 ms residual and 461.5 ms effective bound. |

The failed measurement also yielded a 1,129 ms corrected residual and a 2,694 ms effective bound. The diagnostic records one clock reason because the RTT check refused first. The same endpoint reported one transport error and a 250 ms backoff in the run. The recovered residual and the calibration's maximum wall/monotonic disagreement of 4.212 ms support attributing the outage to poor server-time observation quality. The evidence cannot distinguish network transit, endpoint processing and host scheduling within the round trip or establish a wall-clock step. Quote age was 1.923 s at refusal and 2.813 s at recovery. The clock kept its fail-closed behavior while the quote, Kline, account and private stream remained ready.

#### Startup and clock distributions

Both startup validations passed, with 293 ms calibration uncertainty, 453 ms selected calibration RTT, and effective bounds of 528 and 543 ms. No early recalibration or high-uncertainty recovery was needed during this run. The initial calibration and five scheduled replacements all succeeded. The diagnostic recorded 31 validations, of which 30 passed and one was refused. The scored subset was 28 passes and one refusal. The startup market observations initially lacked both a current BBO and a fresh closed Kline. REST supplied a qualifying Kline at 8.984 s, and the first technical readiness followed at 12.812 s. Binance timestamp rejections observed during signed reads were zero.

Scored distributions below include the rejected observation. Residual is signed. Each row has 29 observations and uses the diagnostic's percentile convention.

| Quantity | Min | Median | P95 | Max |
|---|---:|---:|---:|---:|
| Raw local clock deviation (ms) | -186.464 | -168.031 | -151.152 | -149.474 |
| Corrected residual (ms) | -44.5 | 6.5 | 32.5 | 1,129 |
| Calibration uncertainty (ms) | 231 | 245 | 293 | 293 |
| Validation uncertainty contribution (ms) | 195 | 211 | 282 | 1,329 |
| Combined uncertainty (ms) | 434 | 456 | 575 | 1,565 |
| Effective bound (ms) | 439 | 466.5 | 583 | 2,694 |
| Validation RTT (ms) | 390 | 422 | 563 | 2,657 |
| Selected calibration RTT (ms) | 391 | 421 | 453 | 453 |
| Calibration age (s) | 0.390 | 27.766 | 59.172 | 59.282 |

| Effective bound strictly exceeded | Startup (2 checks) | Scored (29 checks) |
|---|---:|---:|
| 500 ms | 2 | 7 |
| 600 ms | 0 | 1 |
| 750 ms | 0 | 1 |

#### Market, account and execution boundaries

- Quote and Kline freshness caused zero scored interruptions. The market feed reported zero continuity events, including zero fatal events. Maximum WebSocket inter-arrival was 16.656 s for 87 book ticker frames, 16.406 s for 83 depth frames, and 34.484 s for 36 Kline frames. Maximum frame residence was 16 ms raw and 62 ms at handoff.
- REST quote fallback made 78 requests and selected 72 snapshots. All six discarded responses had a newer quote already selected. There were zero outdated-depth refusals, so the earlier retry recorded zero attempts and zero successes. Its trigger remains covered by the focused deterministic tests. Estimated depth request weight was 390 across the observation. The largest observed one-minute weight across instrumented endpoints was 1,104 of the 6,000 limit, with no rate-limit response.
- There were 110 successful account reads, including the origin snapshot, and 109 completed authenticated overlap stages. No reconciliation or private stream continuity failure was recorded. All six strategy checks were independently eligible. This tool records readiness and strategy observations. It does not instantiate the execution safety posture, so there is no execution-posture transition ledger.
- Zero submissions, cancellations, amendments, or trading commands occurred, no trading journal was created, and no production endpoint was accessed. Testnet execution was outside the read-only run. The remaining M3 qualification requires actual bounded external execution and its authenticated lifecycle evidence.

#### Acceptance traceability

| Criteria | Verification |
|---|---|
| AC-01 through AC-05 | Shared Testnet policy, exact threshold and durable dispatch fixtures, and audit of Testnet validation sites |
| AC-06 and AC-07 | Focused recovery, reconciliation, signing, market, restart and STOP regressions, plus observed bounded RTT recovery |
| AC-08 | Exact replay of all 38 historical observations |
| AC-09 through AC-11 | Persisted single 300-second run, 99.70% readiness and 0.890 s unavailable on unrounded measurements |
| AC-12 and AC-13 | Existing quote, continuity and account contracts and targeted regressions. No scored market or account refusal in the run |
| AC-14 through AC-17 | Zero execution actions, absent journal, Testnet-only policy, preserved production checks and redacted artifact |
