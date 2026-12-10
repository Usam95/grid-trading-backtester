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

## Source and deterministic verification

- `gridlab/src/gridlab/runtime/testnet_readiness.py` records bounded redacted stages, REST attempts, stream counts, queue timings, and elapsed readiness intervals. `testnet_application.py` composes the shared origin validation, optional preview instrumentation and the read-only diagnostic.
- `testnet_transport.py`, `testnet_private_api.py`, and `testnet_clock.py` propagate one remaining monotonic time budget through safe GET attempts, backoff, and clock sampling. `binance_public.py` exposes opt-in frame, queue, and depth timings without payloads.
- `test_ticket164_testnet_readiness.py` separates technical readiness from a canonical regime refusal, checks permanent account drift and the no-journal/no-adapter boundary, and exercises deadline and elapsed-time math. Transport tests cover slow attempts, late responses, retry timing and global cutoff. Existing connector tests cover depth bridge availability and delay, stale timestamps, queue residence and reconnect. Existing clock and application scenarios cover uncertainty, stale account evidence, long startup, digest gates and STOP during unhealthy placement readiness.
- The final affected selection used the shared venv with `PYTHONPATH=gridlab/src` and `python -B -m pytest -p no:cacheprovider -o addopts= -q --tb=short gridlab/tests/test_ticket164_testnet_readiness.py gridlab/tests/test_ticket164_testnet_application.py gridlab/tests/test_ticket164_testnet_runtime.py gridlab/tests/test_ticket164_testnet_clock.py gridlab/tests/test_ticket164_testnet_transport.py gridlab/tests/test_ticket164_testnet_public_market.py`. It passed **152 tests**, including the joined recorded M3 application.
- The final readiness-only run passed 5 tests, including a real preview entry-point regression that consumes 11 s across simulated calibration and authenticated reads against a shared 10 s budget. It records `origin_account` as the expired stage before any market pump or database opens. `tools/verify.py` selected `fast`. The version contract passed and the previously recorded runtime dependency cycle still stopped the architecture check. No new failing focused tests were observed.
- The joined recorded fixture is BTCUSDT with 25 USDT quote, 0.001 BTC initial base, 6.5 USDT rung principal, 5 USDT headroom and the 100 USDT default strategy cap. Its separate long-startup case overrides 150 USDT quote, 160 USDT cap, 15 USDT principal, and zero initial BTC. Neither is the external ETHUSDT run.

## Recommendation

Keep the next order session unapproved. External synchronization worked and the regime could qualify, but readiness was intermittent under the unchanged BBO age condition. Preserving the five-second bound requires a sustained same-generation executable quote source. If further work considers depth-derived or bounded REST quote evidence, it needs an explicit provenance, freshness and continuity contract, followed by separate validation. Preserve the current clock, capital, queue-age, STOP and reconciliation gates.

Initial diagnostic evidence is `.studio/testnet/m3-eth-15-150-20261210-readiness-initial.json`. Follow-up evidence is `.studio/testnet/m3-eth-15-150-20261210-readiness-follow-up.json`. Their SHA-256 hashes are respectively `99581519d62fb75a18063128949dc00cd9ca462fe680f05bb94b7d4de554b6fb` and `afc5579bb007a650f9dec62dcf1fb359857ea5b7a03c9fd95899f719bbb87069`. Both diagnostics exercise read-only inputs. Neither establishes live M3 PASS.
