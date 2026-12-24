# Ticket 164 — Binance Spot Testnet strategy execution, accounting, and recovery

**Type:** runtime / Binance Spot Testnet / execution accounting / reconciliation
**Status:** resolved

## Concurrent Azure collection scope

Preserve authenticated execution, generation, custody, STOP and predecessor evidence for 183. The six-hour Testnet result is a baseline for campaign behavior. Its disabled trade streams leave market recording to 180. Verify that recorder backpressure and Paper failures cannot authorize, duplicate or renew Testnet submissions.
**Blocked by:** None
**Related background:** [Ticket 27 — Testnet adapter](27-qualify-binance-testnet-adapter.md) and [Ticket 108 — isolated ENGINEERING_PAPER runtime](108-implement-isolated-engineering-paper-runtime.md) are resolved.

## User-visible outcome

Run the existing GridLab grid strategy on Binance Spot Testnet through a mode-isolated runtime that reads Testnet market/account state, submits only bounded Testnet orders, records authenticated executions and fees exactly once, and recovers through reconciliation after ambiguity, STOP, reconnect, or restart. This is functional exchange integration only; it grants no production trading authority, profitability qualification, or Paper acceptance.

## Source and handoff

- Starting revision: `8f63c6aecdf29522578ea772313dffefae9b4edf` (`codex/ticket-108-local-paper-main`).
- Authorized task-specific exception: this feature branch starts from that Ticket 108 feature revision instead of `main`; do not merge the 38 inherited Paper commits into `main` as a prerequisite.
- Implementation branch/worktree: `codex/ticket-164-binance-spot-testnet`, `C:\Users\W4TV5V8\PROJECTS\Codex\.codex-home\worktrees\ticket-164-binance-spot-testnet\backtester`.
- Read-only handoff: `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\analysis-reports\copilot-findings\paper-to-testnet-handoff.md`; supplied task: [full implementation brief](../briefs/ticket-164-binance-spot-testnet-implementation-brief.md).
- Consolidated evidence: `analysis-reports/testnet/ticket-164-execution-report.md`.

## Scope and fixed bounds

Binance Spot **Testnet only**, isolated credentials/account/run/database, current Testnet market data as the executable-price source, existing strategy and reusable runtime/accounting. Default symbol is BTCUSDT subject to current Testnet availability and filters. Keep the Paper simulator for offline use. Do not use production execution or credential fallback, production data as executable-price evidence, futures/margin/leverage/withdrawals/transfers, PaperSimulationEngine executions, fabricated strategy evidence, or a plugin-framework rewrite.

Order-lifecycle smoke: at most one open bot-owned order; at most two new intents; at most 25 USDT per intent and 50 USDT cumulative submitted notional; reserve fee headroom within the allocation; derive quantity from current venue filters. First order is passive limit and may fill. Optional second marketable limit is allowed only after the first is fully reconciled and is bounded to at most 0.5% beyond the relevant current Testnet best quote. Never repeat orders to force a fill.

Strategy run: 300 seconds active after confirmed START, separate startup/readiness deadline default 300 seconds, at most four open managed orders and eight new placement intents across restart, and at most 25 USDT per order. The 2026-12-10 continuation authorizes a Testnet-only ceiling of 160 USDT total strategy-managed capital for a fresh ETHUSDT run with explicit 150 USDT quote allocation, 15 USDT principal per rung, 5 USDT fee headroom, and zero initial ETH. The default ceiling remains 100 USDT. Persist limits and counters across restart and honor stricter risk and admission policies.

Credentials remain local and are never printed or requested in chat. The prompt authorizes the bounded Testnet validations when credentials and permissions are available. Production trading is not authorized.

## Requirements R1–R12

- **R1 — Durable intent and ownership:** persist intent, stable client-order binding, reservation/exposure, and run/account/environment scope before network I/O; prove ownership from the durable registry, not a client-ID prefix.
- **R2 — Real executions:** authenticated typed executions reach durable runtime processing/accounting directly; never turn public aggregate trades into fill proof or discard an exchange execution because a new strategy decision is blocked.
- **R3 — Separate identities:** deduplicate financial postings by stable exchange trade identity scoped to environment/account-generation/symbol; process order-state updates independently and idempotently; reject conflicting facts and prevent old status regression.
- **R4 — Cumulative quantities:** account individual authenticated trades; use cumulative quantities to detect missing/inconsistent trades and retrieve missing evidence without inventing prices or fees.
- **R5 — Partial fills and commissions:** settle each unique execution, preserve remaining commitment until terminal reconciliation, support base/quote/third-asset and zero fees, and represent partially filled/cancelled obligations correctly.
- **R6 — Event/ack races:** correlate pre-ack executions, timeout discoveries, duplicate acknowledgements, and REST/stream overlap without duplicate orders, reservations, fills, or fees.
- **R7 — Ambiguous submissions:** never automatically resubmit an ambiguous placement; use bounded authenticated reconciliation, keep OUTCOME_UNKNOWN/UNRESOLVED explicit, and prohibit a replacement while unresolved.
- **R8 — STOP/cancel:** immediately block new exposure, keep reconciliation/accounting available, narrowly cancel only proven bot-owned orders without clearing the placement interlock, and reconcile cancellation/fill races.
- **R9 — Recovery:** restore durable state; reconcile open/uncertain orders, missing trades, and account state; require explicit START/continuation before new exposure; close stream gaps with bounded REST overlap and never silently drop private events.
- **R10 — Account scope:** separate whole-account balances, this grid allocation, unrelated holdings/orders, confirmed trades/fees, and external changes; never overwrite accounting to match an asynchronous snapshot.
- **R11 — Current API and bounded I/O:** verify current official Binance Spot Testnet APIs; provide authenticated order/open-order/trade/account reads, public rules/time, correct key-compatible user-data subscription, finite deadlines, bounded safe-read retry/backoff, and no placement retry.
- **R12 — Trust and routine work:** validate external facts at the boundary, re-evaluate dynamic authorization for new decisions, avoid Paper history reconstruction on Testnet, and measure before optimizing.

## Milestones and definitions of done

- **M0 — Working baseline and contract:** verified feature revision/worktree, preserved user work, correct import resolution, relevant existing adapter tests, and published normalized event contract/file ownership. Current evidence: `gridlab` import resolves to this worktree; five Ticket 27 modules pass (62 passed). Contract is still to be implemented/published.
- **M1 — Deterministic application lifecycle:** through public runtime/application interfaces with recorded transport: durable intent → submit/ack → partial execution → duplicate → execution/cancel → reconcile → restart. Also cover pre-ack execution, ambiguous no-resubmit, late trade, fee asset, STOP/fill race, stream/REST overlap, and environment mismatch. Prove exact once accounting, reservations, STOP, restart, and no duplicate actions.
- **M2 — Actual bounded Testnet order lifecycle:** through the application read state/rules, establish allocation, persist intent/binding, submit one actual limit order, observe identity/status, account executions, cancel remainder, and reconcile. Pass only with reconciled outcomes, no smoke-owned open order or unresolved outcome, accounting agreement, and reproducible evidence.
- **M3 — Existing strategy on Testnet:** actual Testnet bootstrap/rolling inputs and real canonical strategy admission; demonstrate confirmed START, at least one accepted canonical strategy order, actual execution accounting if any, partial/full follow-on behavior in local tests, controlled restart/reconciliation, explicit continuation, then STOP with all strategy orders reconciled. Remain within persisted limits. Do not fabricate a regime or label a diagnostic order as strategy output.

Zero-fill smoke can pass order submit/query/cancel; it does not prove fill behavior. Zero-fill strategy operation can prove integration only. If market conditions or credentials block M2/M3, finish independent local implementation and validation, report the exact blocker, and do not call the milestone a pass.

## Work ownership

- **Agent A — transport/exchange evidence:** `testnet.py`, `testnet_signing.py`, `testnet_transport.py`, `testnet_rules.py`, new authenticated read/stream/reconciliation transport modules and focused tests. Own protocol decoders; consume the published normalized contract. Do not edit `contracts.py`, `isolated.py`, or allocation accounting.
- **Agent B — runtime/accounting/strategy:** sole owner of `contracts.py`, `isolated.py`, `accounting/allocation.py`, `persistence/allocation_journal.py`, shared canonical/safety changes and tests. Implement ingress, atomic partial-fill/fee accounting, Testnet-compatible canonical intents, STOP cancellation allowance, recovery, durable follow-on policy, and public-path recorded lifecycle coverage.
- **Agent C — application/config/market bootstrap:** new Testnet config/launcher, public-data endpoint configuration as agreed, bootstrap/rolling input integration, operational reporting/instructions and focused tests. Do not edit shared runtime/canonical contracts.
- **Controller:** settle/publish the shared contract and dependencies; integrate/review; own Git, ticket/report, focused validation and any live sequence; run an independent final review.

## Test and live-run limits

Use narrow tests for changed behavior and affected shared contracts; include Paper regressions when shared code changes. Do not run broad suites speculatively, parameter sweeps, Monte Carlo, throughput probes, or repeated live sequences without a concrete fix/question. M1 must pass and the controller must review execution/accounting/STOP before any order. Run at most one actual smoke sequence and one bounded strategy sequence; within a sequence use bounded reconciliation/reconnect. Do not abandon an open/uncertain order after a duration bound: disable new exposure and reconcile/cancel within policy.

## Implementation, validation, and live status

- **Implementation:** M0/M1/M2 remain PASS. M3 strategy capital uses only the explicit quote allocation; terminal strategy fill consequences are durable across deferral/restart; placement acknowledgements are admitted and reconciled against authenticated order/trade/account evidence before the next placement; STOP rescans after an in-flight placement acknowledgement; and the canonical plan now exposes exact per-rung/cycle economics without changing the existing activation API or gates. The main checkout and unrelated user changes remain untouched.
- **Validation:** M3 implementation and recorded-input validation are local evidence only. The latest focused run passed 38 canonical and Testnet preview/seed tests. Exact commands, an earlier timing-boundary test failure and isolated pass, and the independent review are recorded in Section W of the [execution report](../../../analysis-reports/testnet/ticket-164-execution-report.md). No local result is presented as Binance execution evidence.
- **Live Testnet evidence:** M3 is **BLOCKED**. The latest single ETHUSDT strategy `plan-preview` used 15 USDT principal and a 50 USDT explicit quote allocation, then stopped at `first_run_market_readiness` with public connector incident `CONNECT_FAILED`, before account/open-order/trade reconciliation or canonical plan evaluation. It created no database or preview digest; no START or order endpoint was called. Redacted attempt: [2026-12-10 connector blocker](../../../analysis-reports/testnet/ticket-164-m3-preview-connect-failed-20261210.json). The earlier `STALE_MARKET_EVENT` and depth bridge causes remain unknown. Credential rotation remains deferred under the user's instruction.

Keep this ticket open while required milestones remain failed, blocked, or not run. The controller alone updates this ticket and links each completed criterion to actual tests or observed evidence.

## Normalized authenticated event contract

This contract is the shared implementation boundary for Agents A and B. Agent B is the sole owner of its runtime types/serialization in `contracts.py`; Agent A is the sole owner of Binance payload decoding in `testnet.py` and transport. Agent C consumes the account scope/generation defined by its configuration and does not change these runtime types.

1. `TestnetOrderUpdate` carries `environment="testnet"`, opaque non-secret `account_scope_id`, `generation_id`, `symbol`, `client_order_id`, `venue_order_id`, execution type, order status, original base quantity, cumulative base/quote executed quantities, exchange update time, local received time, source channel, and source-event provenance. Status-only updates never create financial postings. Apply state transitions idempotently and monotonically; old status must not regress newer state.
2. `TestnetExecution` carries the same environment/account/generation/symbol and client/venue-order identities, the durable `managed_order_id` resolved only through the pre-existing intent registry, exchange `trade_id`, side, last executed base quantity, last executed quote quantity/price, exact commission quantity and nullable commission asset, exchange transaction time, local received time, source channel, and provenance. Use `ExactDecimal` for all financial amounts. A null commission asset is valid only for zero commission.
3. A parsed `executionReport` yields an order update and yields a separate execution only for an actual trade with a valid non-sentinel trade ID. REST `myTrades` and stream trade facts use the same execution identity. Never interpret `tradeId=-1` or cumulative quantities as a fresh execution.
4. Trade identity is `content_identity("binance-testnet-trade/v1", {environment, account_scope_id, generation_id, symbol, trade_id})`; source channel, receipt time, payload hash, and order status are excluded. Compare all economic facts for that identity and raise a specific conflict on disagreement. Order-update identity/ordering is separate.
5. `TestnetAccountState` carries authenticated asset balances (free and locked as exact decimals), account scope/generation, exchange update time, local received time, source channel, and provenance. It is reconciliation evidence, never authority to overwrite the allocation journal.
6. The durable client-order binding is resolved before any update can mutate a managed order or be cancelled. Client-ID prefix is only a discovery hint. Stream and REST observations may overlap; runtime accounting and order-state idempotence remain separate.
7. New ingress payloads are versioned using existing schema conventions and old persisted payloads remain readable. Network I/O stays outside SQLite write transactions.

## Current checkpoint

- **M0:** PASS — authorized source revision/worktree, import resolution, baseline adapter tests, and event contract recorded.
- **M1:** PASS — deterministic lifecycle behavior through runtime/application interfaces with recorded transport; exact accounting, STOP/restart, ambiguity, late fills, REST overlap, environment rejection, and independent review are covered. This is not live exchange evidence.
- **M2:** PASS — one actual bounded ETHUSDT diagnostic order lifecycle completed with exact fill accounting, explicit STOP, and authenticated final REST reconciliation in Section S of the execution report.
- **M3 implementation/validation:** implemented in the existing M2-based feature worktree and covered by focused recorded-input tests, including the late placement-ack STOP race and blocked follow-on consequence; local results are not Testnet order evidence. See the dated M3 closeout in the execution report.
- **M3 live Testnet status:** BLOCKED — the latest 15/50 preview stopped at `CONNECT_FAILED` before account reconciliation and canonical plan evaluation; its 15/50 economics remain NOT EVALUATED. No preview/digest/database or order obligation was created. The previous cycle-economics refusal is a separate historical configuration result. Freshness and timeout bounds remain unchanged.
- **Next:** retain M0/M1/M2 acceptance and keep Ticket 164 claimed. Diagnose Testnet WebSocket connectivity without an order action. Another plan-preview requires a later authorization and must not retry this unchanged attempt. Do not START until a fresh exact digest passes all readiness gates. Key rotation remains deferred by the user.

## Progress update — 2026-12-08

- **Implementation:** transport, runtime/accounting, and application/bootstrap packets are integrated. Controller fixed the reserved SELL bootstrap-backing settlement and added durable STOP for ambiguous submissions so no sibling placement can dispatch before reconciliation. Ticket 108 remains claimed and unresolved.
- **Validation:** focused runtime (8), application (34), transport (17), adapter (28), Ticket 27 baseline (62), and shared accounting/Paper regression checks passed. `git diff --check` passed with only line-ending notices. Independent standards/spec reviews found no blocker; the standards review noted application-module size as a future maintainability consideration.
- **Earlier checkpoint, before read-only Testnet requests:** no external calls or orders. The credential and order-smoke settings remain local/ignored with the 25 USDT initial quote allocation. M2 smoke and M3 strategy remain separate, bounded sequences; the newer evidence is recorded below.

## Read-only Testnet preview update — 2026-12-08

- **Requests:** authenticated read-only startup readiness and a first-run plan preview completed for ETHUSDT. An earlier BTCUSDT preview refused the canonical plan because venue quantization and fees left no positive adjacent cycle. No write/order endpoint has been called.
- **Preview:** one passive `LIMIT_MAKER` BUY for `0.00710000 ETH` at `1398.74000000 USDT`, quote notional `9.9310540000000000 USDT`. Initial quote allocation is 25 USDT; grid principal is 10 USDT; fixed smoke limits remain 25 USDT per intent, 50 USDT cumulative, and 55 USDT managed capital including fee headroom. The user’s 250 USDT availability does not raise those ticket limits.
- **Historical confirmation state:** persisted digest `sha256:ea6e3646e7d62dcfac0b60f9ee226199c69f0c3b955c8c10997a9ff981a9c890`; preview expired `2026-12-08T21:52:59.986263Z`. It is no longer actionable. No START was confirmed.
- **Local evidence:** `.studio/testnet/eth-smoke-preview-10.json` and its dedicated runtime database are ignored local files; credentials and account balances are not included in this report.
- **Fixes found during read-only admission:** unchanged unrelated wallet balances no longer block safety; repeated identical REST account polls receive fresh observation identity without changing payload identity; startup admits the latest closed REST Kline into the active generation; Kline validation binds REST and WebSocket formats to exact fields/checksum/fixed endpoint; Kline ingress freshness and persistence latency now match the canonical 75-second strategy-input bound while BBO safety remains at 5 seconds.
- **Verification:** focused Ticket 164 application/runtime/transport and Ticket 27 adapter modules plus directly shared Paper adaptation/decision modules passed; the REST account-poll freshness test and delayed Kline-ingress test also passed. The BTC economics refusal and intermediate ETH preview/refresh attempts are preserved as ignored local state; none submitted an order.

## Clock safety checkpoint — 2026-12-09

- The Dec 8 ETHUSDT preview expired before the user’s Dec 9 authorization could be applied. It cannot authorize a different or newly priced plan.
- A fresh read-only plan-preview attempt did not produce an actionable plan. Three unsigned public Binance Spot Testnet time samples showed the workstation clock ahead by `719.479 ms`, `765.075 ms`, and `761.019 ms` (request round-trip times `532.947 ms`, `444.244 ms`, and `449.643 ms`). Readiness returned `clock_observation_unhealthy` and `clock_offset_exceeds_500ms`.
- The canonical safety gate in `gridlab/src/gridlab/canonical/safety.py` blocks placement when the absolute observed exchange clock offset exceeds 500 ms. That bound remains unchanged. This is a local-clock/readiness blocker; no order endpoint or START was called.
- Next action: the workstation clock must be synchronized, then read-only readiness and a new preview must be run and reviewed. Keep the Ticket 164 allocation and order caps unchanged. The Dec 8 preview and all local diagnostic databases remain preserved as historical evidence.

## Testnet server-time compensation update — 2026-12-09

- Added `gridlab/src/gridlab/runtime/testnet_clock.py`, an isolated Binance Spot Testnet clock discipline. It samples the public Testnet `/api/v3/time` endpoint, anchors effective UTC to server time, advances using a monotonic clock, and does not change the Windows clock.
- Testnet REST and user-stream signatures, event timestamps, startup/reopen control clocks, the active loop, and the adapter placement guard are composed with this clock. The active loop refreshes calibration and independently validates server time every 60 seconds; new placements require fresh evidence within the existing 500 ms corrected residual-plus-uncertainty bound. Cancellation continues through the adapter's separate cancel path.
- Calibration or validation failure blocks placement and remains visible in the redacted `clock_sync` report. The module is composed only by the Binance Spot Testnet application, so Paper and live runtime composition can omit or replace it.
- Focused local validation passed: 9 clock tests, 37 Testnet application tests, and 29 Testnet adapter tests. `git diff --check` passed with line-ending notices.
- After local validation, fresh read-only retries passed clock calibration and REST/Kline startup. One retry failed on a stale queued depth frame (`STALE_MARKET_EVENT`); the latest reached safety evaluation and failed because current Testnet safety accounting did not match the persisted allocation and marks. Earlier sandbox attempts also hit public-stream DNS failure. No fresh preview was saved and no START/order endpoint was called. The expired run could not be refreshed because its Kline range no longer overlaps; its original database and a writable diagnostic copy remain preserved. M2 remains pending until the accounting mismatch is diagnosed and a new plan-only run produces a reviewable digest.

## Independent M2 diagnostic path update — 2026-12-09

- **M2/M3 boundary:** first-run `order-smoke` now uses `build_testnet_diagnostic_runtime_seed`; it does not fetch Klines, classify regimes, adapt a strategy, establish a public WebSocket generation, create a strategy epoch, or emit a canonical strategy rung. Strategy mode continues to use `build_testnet_runtime_seed` and its M3 inputs. The earlier stale market-connector incident remains an M3 investigation with exact root cause unknown.
- **M2 readiness:** diagnostic startup requires current Testnet venue rules and trading permission, calibrated clock evidence, a fresh bounded REST book-ticker observation with request/response timestamps and provenance, and fresh authenticated account/open-order/trade reconciliation. It requires an explicit quote-only allocation within the fresh free balance and existing exposure caps; nonzero initial base and third-asset fee reserves are outside this first M2 scope.
- **Shared durable path:** preview and START persist and validate the same exact digest-bound diagnostic plan/readiness. Placement still passes the shared plan authorization, outbox, allocation reservation, durable intent and registry binding before network I/O. Authenticated executions use the common accounting journal. STOP does not require current placement calibration: it latches the exposure interlock, queues cancellation only for registry-bound diagnostic orders, and leaves reconciliation available. A diagnostic fill cannot emit a strategy follow-on order. The optional second marketable order remains unavailable.
- **Focused recorded-transport coverage:** `test_ticket164_diagnostic_order_preview_start_and_durable_dispatch` exercises preview, explicit START, durable reservation/binding before dispatch, stale-readiness refusal, subsequent STOP, partial fill during cancellation, and final REST order/trade/account reconciliation. `test_diagnostic_plan_preview_entrypoint_collects_readiness_before_preview` verifies the CLI preview boundary collects readiness before writing the preview. Exact latest test counts and the one unrelated M3 seed-fixture failure are recorded in the execution report.
- **External status:** no fresh read-only preview was sent after this local work and no order was placed. The user has explicitly deferred rotation of the previously pasted Testnet credentials and authorized this bounded Testnet run with the ignored local `.env.testnet.local`; no values are copied to reports. M2 is not passed until a fresh preview is reviewed and one actual application-submitted Testnet order reaches a reconciled outcome with no bot-owned open order or unexplained accounting difference.

## Controller review and final pre-preview validation — 2026-12-09

- **Review fixes:** exact authorization expiry is now exclusive; readiness/active-duration checks fail at their exact expiry boundary. Diagnostic lifecycle coverage now asserts exact allocated base/quote balances, fee, terminal reservation release, and recovery after an authenticated overlap. The application path test exercises first-run `plan-preview`, diagnostic session reopen through `_open_existing_testnet_application_session`, refreshed readiness, digest-confirmed CLI `start`, durable reservation before adapter I/O, and accepted plus ambiguous submissions with no second placement. It fails if diagnostic reopen requests the strategy public WebSocket.
- **Focused final validation before external preview:** the current worktree passed **276 tests** with **1 M3 strategy-seed fixture deselected**. Exact command and environment are recorded in Section R of the execution report. Clock, Ticket 27 adapter, Ticket 108 Paper/accounting, and Ticket 164 application/runtime/transport modules were included. This is local recorded-input evidence only.
- **Preflight:** the effective configuration is Testnet `order-smoke`, ETHUSDT, fresh `.studio/testnet/m2-diagnostic-20261209.sqlite3`, 25 USDT allocation, 10 USDT principal, 25 USDT per order, 50 USDT cumulative notional, 55 USDT managed-capital cap, and 5 USDT fee headroom. The local credential provider loaded a redacted Testnet credential object. No Binance request was made by preflight.
- **Next:** review/commit the implementation, then produce a fresh read-only preview for this unique diagnostic run. Place at most one bounded order only if the preview passes and all terms remain within the existing limits. Credential rotation remains deferred as directed. The current source remains based on `8f63c6a`; no current preview, order, open-order reconciliation, or external M2 PASS exists.

## Answer — M2 complete — 2026-12-09

**M2 acceptance: PASS. Ticket 164 remains claimed because M3 strategy execution is not part of this M2 completion and remains unrun.**

- A fresh, digest-confirmed ETHUSDT Testnet `order-smoke` run submitted one passive `LIMIT_MAKER BUY` for `0.00650000 ETH` at `1515.65000000 USDT` (`9.851725 USDT`). Binance authenticated the order as `FILLED` with one trade, the same cumulative base/quote amounts, and `0.00000000 ETH` commission. Allocation accounting records the net base inventory, exact quote spend, zero remaining reservation, and one dispatch.
- The bounded 300-second session ended and STOP latched. A follow-up cancel-only STOP performed fresh authenticated REST reconciliation: no open managed orders, unresolved bindings, or unresolved commands; account reconciliation ready; REST overlap complete; STOP reconciliation complete. Exact redacted evidence and the ignored database are recorded in Section S of the execution report.
- STOP completion initially counted 548 unchanged unrelated account assets as if they were changes. The implementation now counts only nonzero unmanaged free/locked differences while separately reporting assets examined. The final account snapshots had zero such changes. Focused regression: 8 passed; affected application module: 47 passed, one known M3 strategy-seed fixture deselected; wider bounded pre-fix suite: 276 passed, one M3 fixture deselected.
- One initial refresh used default BTCUSDT process settings and changed only an unadmitted preview in the default ignored Testnet database. It was never started and contains no new orders; it has been preserved. The intended ETHUSDT runs used separate databases and unchanged 25/10/25/50/55 USDT caps.
- Credential rotation remains deferred under the user's instruction. M3's strategy-seed budget fixture and prior public-stream stale-event root cause remain open; this answer does not accept or close Ticket 108, qualify Paper, or authorize live trading.

## M3 continuation update — 2026-12-10

M2 remains PASS and unchanged. M3 local implementation and focused recorded-input validation continue on the existing `codex/ticket-164-binance-spot-testnet` worktree from M2 commit `ba93ca0e712b869dd84f5f02e0d23ecb942926ba`. The quote-capital mismatch is corrected, initial BUY rung/pair conflicts are guarded, placement-intent capacity is reserved at admission, and recorded tests cover fill consequences, STOP/cancel races, and restart/recovery behavior.

The one fresh isolated strategy preview reached canonical plan construction after public market startup and authenticated read-only reconciliation, then was refused because `adjacent_cycle_economics` and `activation_eligibility` were not positive after fees, rounding allowance, and margin. It created no database or preview evidence. START, order submission, cancellation, or modification was not called. M3 is **BLOCKED**; no Testnet strategy order/fill/fee/inventory change/reservation or final strategy STOP/reconciliation was demonstrated. The earlier depth bridge timeout was not reproduced; its cause and the historical `STALE_MARKET_EVENT` cause remain unknown. Redacted evidence is [ticket-164-m3-readiness-blocker-20261210.json](../../../analysis-reports/testnet/ticket-164-m3-readiness-blocker-20261210.json); the full continuation is in [the execution report](../../../analysis-reports/testnet/ticket-164-execution-report.md#u-m3-continuation--local-strategy-validation-and-testnet-readiness--2026-12-10).

The selected local nine-module regression passed 298 tests; the selected canonical order-decision module passed 14 tests with the unrelated pre-decision v1 fingerprint byte-stability golden excluded. `tools/verify.py` selected `fast`: version contract passed; architecture check retained the dependency cycle already recorded at the M2 baseline. The complete baseline gate was not run. Ticket 164 remains claimed and M3 remains unaccepted. Do not repeat an unchanged session or alter strategy economics to force a placement; a future attempt requires naturally qualifying market economics or a separately authorized strategy change.

## M3 economic qualification continuation — 2026-12-10

The focused continuation added an observational canonical economic diagnostic and a non-actionable rejection artifact without changing `derive_initial_epoch`'s public signature, the strict `net_cycle_margin > 0` gate, M2, or any risk limits. The diagnostic records exact quantized rung and cycle quantities, rounding residuals, notionals, maker-fee assumptions, venue filter evidence, and partial quote-reservation completeness. The final focused canonical/Testnet selection passed 38 tests; see Section W of the execution report.

The offline effective configuration reported ETHUSDT Strategy mode, 15 USDT principal per rung, 50 USDT explicit quote envelope, zero initial base, 300/300-second limits, four managed orders, eight intents, 25 USDT/order, 100 USDT managed-capital limit, and 5 USDT fee headroom. The canonical reservation formula still includes actual BUY principal, gross SELL-bootstrap quote commitment, existing quote commitments, and fee reserve; this attempt did not evaluate its actual amount or the current free quote balance.

The one fresh read-only strategy preview for this configuration failed at `first_run_market_readiness` with `CONNECT_FAILED` before account/open-order/trade reconciliation or canonical plan evaluation. The new isolated DB and preview/economic-rejection artifacts do not exist; no digest, START, order, cancellation, or amendment occurred. The current configuration's cycle economics and venue validity are NOT EVALUATED. M3 remains BLOCKED, and another preview requires a later authorization after the connector blocker is diagnosed. Machine-readable evidence: [connector blocker](../../../analysis-reports/testnet/ticket-164-m3-preview-connect-failed-20261210.json).

## M3 readiness-clock correction and offline economics — 2026-12-10

The Testnet readiness anchor is now the injected decision time (`testnet_readiness_started_at`, required for new journals, never reset on reopen; legacy back-fill uses the seed's original time), with deterministic boundary tests (130 focused tests passed). The earlier DNS failure did not reproduce (Windows and Python resolution and a direct TCP/TLS check succeeded); its root cause is unconfirmed. A read-only offline evaluation of ETHUSDT 15/50 with public Testnet klines and venue filters gave canonical economic PASS (net cycle margin +0.19607 USDT; reservation 49.7723 of 50) — mathematical viability only. M3 stays unaccepted: market WebSocket revalidation, authenticated balance, and full admission are not demonstrated. See Section Y of the execution report and the [offline evidence](../../../analysis-reports/testnet/ticket-164-m3-offline-economics-15-50-20261210.json).

## M3 read-only preview attempt — 2026-12-10 — PREVIEW BLOCKED

Market startup, authenticated reconciliation and the canonical seed passed, but the post-initialization active REST overlap refresh rejected an observation (inferred: a ~16 h old pre-existing ETHUSDT trade fails the ingress freshness limit). No digest, START or order action occurred; M2 stays PASS and M3 is not complete. See Section Z and [evidence](../../../analysis-reports/testnet/ticket-164-m3-plan-preview-blocked-20261210.json).

## REST overlap ingress fix and preview 3 — 2026-12-10 — PREVIEW BLOCKED (market startup)

Confirmed in the recorded application path: a pre-run unrelated trade returned by null-cursor myTrades was refused by the 75 s live-freshness rule (FREEZE_RUNTIME). Commit 4a4c890 admits REST-recovered executions with receipt-time freshness, separates unowned pre-origin trades, and keeps WebSocket freshness, queue-age, backpressure and ownership fail-closed behavior unchanged; focused regressions pass. The single preview 3 attempt stopped earlier with a first-run depth-bridge STALE_MARKET_EVENT (2250 ms > 2000 ms), so the fix is not yet live-validated. No START or order action; M2 stays PASS, M3 not complete. See Section AA and [evidence](../../../analysis-reports/testnet/ticket-164-m3-plan-preview3-blocked-20261210.json).
## Depth-bridge diagnosis and preview 4 — 2026-12-10 — PREVIEW BLOCKED

Preview 3's STALE_MARKET_EVENT was reproduced deterministically as a slow depth snapshot aging buffered frames past the unchanged 2 s gate; the live snapshot duration is unmeasured, so the cause is bounded, not confirmed. Bounded depth-bridge diagnostics were added (7f87c1d and the following commit). Preview 4 then failed with DEPTH_BRIDGE_TIMEOUT before its detail was surfaced; no START or order action. M2 stays PASS, M3 not complete. See Section AB and [evidence](../../../analysis-reports/testnet/ticket-164-m3-plan-preview4-blocked-20261210.json).
## Preview 5 and diagnostic propagation — 2026-12-10 — PREVIEW BLOCKED

At `54162b4`, startup-incident diagnostics now reach a redacted artifact (application-level test). One authorized preview failed `DEPTH_BRIDGE_TIMEOUT`: snapshot 514 ms, `lastUpdateId` 2077068, zero frames observed by the reader (including `bookTicker`) over the 5 s bridge deadline. This rules out slow-snapshot staleness, sequence gaps and consumer delay for this run; the cause is a silent/non-delivering stream or reader receipt, undetermined. REST overlap and economics not reached; no START or order action. M2 PASS, M3 BLOCKED. Next: bounded credential-free WebSocket frame-count probe. See Section AC and [evidence](../../../analysis-reports/testnet/ticket-164-m3-plan-preview-20261210-preview5.json).

## Previews 6-9 and 30 s Testnet bridge profile - 2026-12-10 - M3 BLOCKED

Bridge fix (30 s Testnet deadline) live-validated by preview 6 (economic PASS, margin +0.19784 USDT, reservation 49.6745). Subsequent START attempts refused before dispatch (minute-boundary terms change; safety refusal; startup safety; then market regime unconfirmed_classification). Refusal details and a BBO refresh before the startup decision were added (9641ae9, abc9458). No order action occurred; no accepted canonical order yet. M2 PASS; M3 BLOCKED. See analysis-reports/testnet/ticket-164-execution-report.md section AD.


## Preview-to-START stabilization - 2026-12-10 - M3 BLOCKED

Offline: preview-bound cause fix for the preview 6 mismatch, structured START refusals (exit 4), and application-level scenario matrix. No live action. See execution report section AE. Next M3 attempt requires user authorization.



## M3 live preflight - 2026-12-10 - PASS (offline)

START now revalidates classification/eligibility (STRATEGY_ELIGIBILITY_CHANGED); initial_buy_order_count explained (planned rungs, paired-rung skip); flaky BBO fixture made deterministic; FROZEN and strategy-change app-level tests. No live action. See report section AF.


## M3 attempt 10 - 2026-12-10 - BLOCKED (no order action)

First-run preview refused SAFETY_POSTURE_REFUSED (strategy_input_missing_or_stale, strategy input age ~15.8 s) / startup mark-refresh error; START not reached; no orders. See report section AG.

### Note 2026-12-10 — final readiness orchestration (`82b2c14`)
Root cause: seed-time strategy-input evaluation on ~16 s-old Kline evidence. Fixed with a pre-seed Kline re-observation and a bounded final readiness boundary (`STARTUP_EVIDENCE_STALE` refusal). Read-only attempt 11 produced a valid preview (digest `sha256:022fad0c…3271`, expired). M3 live strategy START remains unobserved; see report section AH.

### Note 2026-12-10 — attempt 12
One authorized attempt: preview refused at startup (STALE_MARKET_EVENT, kline_1m queue age 4453 ms > 2000 ms). No START/order. M3 remains BLOCKED; see report section AI.

## Answer — 150/160 USDT continuation — 2026-12-10

**M3 BLOCKED.** The first-run preflight now prepares authenticated overlap before opening the public stream. A slow startup can age the account snapshot past the funding limit, so startup reacquires and validates it before creating the allocation. The ETHUSDT strategy accepts the explicit 150 USDT quote allocation and 160 USDT managed-capital limit. The final application suite passed 74 tests, including the reproduced 7.750 s funding race and a recorded partial-fill, paired rung sell dispatch, and application STOP case. Application restart and full final cancellation reconciliation still need a single joined recorded lifecycle.

Two bounded read-only previews exercised the new configuration. The first reached canonical seed construction and blocked at stale funding evidence. The reproduced defect was corrected before the second preview, which refused with `FROZEN` and `clock_observation_unhealthy`. The later public clock-only observation passed independently. Neither preview produced a digest or sent an order. M2 remains PASS. See [the consolidated execution report](../../../analysis-reports/testnet/ticket-164-execution-report.md#al-external-previews-and-m3-disposition--2026-12-10).

## Answer — Joined lifecycle continuation — 2026-12-10

The joined recorded application scenario passed through confirmed START, partial and terminal BUY executions, one paired rung sell, explicit continuation with the original budget, and REST-only STOP with terminal reconciliation and no open orders, reservations, or unknown commands. Preview refusals now preserve the exact clock-validation reason when clock evidence is available.

**M3 remains BLOCKED externally.** The one fresh read-only ETHUSDT preview exhausted its 300-second readiness deadline after authenticated REST overlap, before market startup, seed creation, or a clock-quality gate refusal. It produced no database or digest. No START or order action occurred. M2 remains PASS. See [the continuation evidence](../../../analysis-reports/testnet/ticket-164-execution-report.md#am-joined-lifecycle-and-clock-diagnostic-continuation--2026-12-10).

## Answer — Read-only infrastructure readiness — 2026-12-10

The startup path now records the deadline, phase timings and redacted transport attempts. Safe GET and clock sampling consume the same startup budget. The historical 300-second incident lacks the timing needed for attribution. The joined recorded lifecycle passed in the affected regression selection.

**M3 remains BLOCKED.** Both read-only ETHUSDT diagnostics reached readiness, and both recorded frequent losses of current BBO evidence. The follow-up was technically ready for 48.48% of 75 seconds after synchronization and observed a 16.781-second quote gap. Current limits remain in force. The diagnostic is structurally unable to create a runtime journal, authorize START, or dispatch a command. See [the runtime readiness analysis](../../../analysis-reports/testnet/ticket-164-runtime-readiness-analysis.md).

## Answer — Hybrid market quote evidence — 2026-12-10

The application now uses the same validated quote for accounting, strategy, and safety. It retains change-driven WebSocket BBO and requests an independent, bounded Testnet REST depth snapshot when that evidence approaches expiry. A stale response, superseding observation, conflict, or invalid market generation cannot refresh quote readiness. The five-second freshness limit and the existing queue, clock, account, and exposure gates remain in force. The REST-source joined recorded lifecycle passed through restart and STOP.

The single authenticated read-only diagnostic recorded **94.09% readiness over 300 seconds** after synchronization versus **48.48% over 75 seconds** before. It selected 70 REST quotes. One readiness interruption involved quote freshness and the longest interruption was clock-related. The public comparison artifact could not be written after its one authorized observation, leaving partial-depth cadence and frame-by-frame agreement unverified. **M3 remains BLOCKED.** The five-minute result missed 99%, and this continuation did not place a Testnet order. See [the before/after evidence](../../../analysis-reports/testnet/ticket-164-runtime-readiness-analysis.md#before-and-after-the-quote-change).

## Answer — Clock recovery and partial-depth observation — 2026-12-10

**M3 remains BLOCKED.** Read-only ETHUSDT technical readiness rose from 94.09% to **98.23%** in the 300-second window. There were 5.311 seconds unavailable. Clock refusals recovered in under or equal to one second with independent revalidation and bounded retry. The new evidence identifies elevated calibration uncertainty as the startup blocker. Early recalibration after repeated uncertainty failures has controlled verification and awaits external proof. The latest strategy check remained separately refused.

The credential-free capture is now available. Partial depth5 had a 16.984-second maximum gap, with exact top-of-book agreement at comparable update IDs. Both captures were read-only and the five-second quote and 500 ms clock thresholds still apply. See [the clock recovery and delivery evidence](../../../analysis-reports/testnet/ticket-164-runtime-readiness-analysis.md#clock-validation-and-recovery-from-the-9409-baseline).

## Answer — Atomic clock renewal — 2026-12-10

The application independently validates a replacement clock before installing it and its check together. Existing evidence retains its original age and safety bounds. The single authenticated read-only observation eliminated the four prior artificial handoff gaps and reached first readiness in 13.437 s after one early recalibration. Four rejected startup checks remained outside scoring.

**M3 remains BLOCKED.** The scored window was **96.51%** technically ready, with 10.469 s unavailable. Genuine clock quality accounted for 8.797 s, and an older-depth quote response plus retry timing accounted for a 1.672 s quote gap. All six evaluated bars were eligible, and no execution authorization was exercised. The final code includes a locally verified earlier stale-depth retry whose external effect remains unmeasured. See [the before/after ledger](../../../analysis-reports/testnet/ticket-164-runtime-readiness-analysis.md#atomic-calibration-renewal-and-interruption-attribution).

## Answer — Revised Testnet clock policy — 2026-12-10

Policy `binance-spot-testnet-clock/v2` applies inclusive 800 ms effective and combined uncertainty limits on Testnet. It preserves the independent 500 ms measured-residual gate, calibration bounds, clock evidence age limits, and existing market, account and execution gates. Exact boundary and recorded lifecycle regressions passed. The prior 38 clock observations reproduced exactly in offline replay.

**Technical readiness passed. External M3 execution remains unqualified.** The one authenticated 300-second read-only ETHUSDT run recorded 299.110 seconds ready (99.70%) and 0.890 seconds unavailable from a single RTT refusal. Six of six strategy evaluations were eligible. The diagnostic issued zero trading commands and created no journal. See the [runtime readiness analysis and acceptance traceability](../../../analysis-reports/testnet/ticket-164-runtime-readiness-analysis.md#approved-800-ms-testnet-clock-policy).

## Answer — External M3 order identity incident — 2026-12-10

**External M3 did not qualify.** Confirmed START submitted one canonical ETHUSDT maker BUY and Binance accepted it. The acknowledgement stored the client ID as the venue order ID, so authenticated reconciliation and standard STOP reopen failed closed. STOP latched, and targeted cancellation and authenticated follow-up verified zero fills, zero commissions, zero managed orders open at the venue, and unchanged ETH and USDT balances. The original journal still contains the mismatched binding and a 14.889056 USDT reservation.

Placement and cancellation now persist the native exchange order ID and verify the corresponding client identity. Focused offline and joined recorded tests passed. External restart and continuation remain unqualified. The one-hour phase remains blocked. [Consolidated execution report](../../../analysis-reports/testnet/ticket-164-extended-strategy-execution-report.md)

## Answer — Audited terminal order identity recovery — 2026-12-10

The application repaired the prior journal after authenticating the canceled,
unfilled order by both its client ID and Binance order ID. It released
14.889056 USDT exactly once, retained the STOP latch, and settled the unsent
cancel request as no effect. The read-only original backup and all prior
journal entries remain available. No further cancellation was sent.

The recorded lifecycle exercises the production Binance adapter with realistic
REST acknowledgements and authenticated private order updates. Controlled
restart uses the same durable plan, active deadline and placement counters.
External qualification is tracked separately in the [consolidated execution
report](../../../analysis-reports/testnet/ticket-164-extended-strategy-execution-report.md).

## Answer — Post-recovery external M3 attempt — 2026-12-10

**External M3 remains unqualified.** The one authorized fresh preview passed.
At START confirmation, the durable BBO was already 5.031 seconds old and
the safety evaluation refused it. There were no placements, reservations or
executions. Standard STOP now completes authenticated reconciliation for an
unadmitted run, and the same journal verified zero open managed orders and
zero unresolved outcomes.

The application rechecks and can re-observe startup evidence after operator
confirmation within the original deadline. The five-second BBO limit and
exact plan checks still apply. The corrected admission timing remains
externally unverified. The one-hour phase remains gated. [Consolidated
evidence](../../../analysis-reports/testnet/ticket-164-extended-strategy-execution-report.md#one-fresh-external-m3-attempt-after-identity-recovery)

## Answer — External M3 qualification — 2026-12-10

**External M3 passed.** The third bounded attempt placed ETHUSDT maker order
`2007244`, retained its single durable binding across explicit restart and
used standard STOP at the original 300-second deadline. STOP canceled the
unfilled order and verified zero remaining managed orders, unresolved
commands or reservations. The first two attempts created no placement
intent. [Consolidated evidence](../../../analysis-reports/testnet/ticket-164-extended-strategy-execution-report.md#external-m3-qualification-on-2026-12-10)

## Answer — Continuous one-hour Testnet session — 2026-12-11

The authorized 3,600-second session completed. Binance accepted the single
ETHUSDT maker BUY `2010269`, and standard STOP canceled it unfilled at the
original deadline. Authenticated reconciliation and journal checks verified
zero remaining managed orders, unresolved outcomes or reservations and
150 USDT free quote allocation.

The native monitor failed before producing a valid sample. The offline-tested
correction is committed. A full-window reconstruction measured 97.9967%
joint durable quote freshness and account receipt age. Overall technical
readiness for the hour is unscored, and six-hour qualification remains
pending. [Consolidated evidence](../../../analysis-reports/testnet/ticket-164-extended-strategy-execution-report.md#one-hour-external-outcome-on-2026-12-10-and-2026-12-11)

## Answer — Six-hour preflight — 2026-12-11

The pinned corrected build passed the scoped offline checks. The external
preview refused a Kline frame with 4,875 ms in the delivery queue against
the 2,000 ms limit. START remained unissued. Standard STOP reconciled with
150 USDT available and zero orders, reservations or unresolved outcomes.
The first-hour, six-hour and 24-hour qualification states remain pending.
[Endurance report](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md)

## Answer — Revised Kline queue policy and endurance continuation — 2026-12-11

The explicitly approved 15.000-second inclusive Testnet Kline queue policy
passed its recorded connector regression. The new external preview and
START passed. The first six-hour monitor snapshot failed before dispatch
because it attempted to summarize an empty downsampled numeric bucket.
Standard STOP reconciled with 150 USDT available, zero order transmissions
and zero unresolved outcomes. One placement intent is retained behind the
STOP interlock. The monitor correction passed offline verification, and
the first-hour and endurance qualification remain pending.
[Endurance report](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#continuation-with-the-approved-15-second-kline-policy)

## Answer — Six-hour fill-observation profile preflight — 2026-12-11

The named five-rung profile passed the scoped recorded verification. The
fresh maker gate refused START with a 1,443.52 USDT selected BUY against a
1,442.35 USDT ask. Authenticated STOP reconciled with 150 USDT available
and zero placements, fills, reservations or unresolved outcomes. External
fill coverage and the first-hour and six-hour qualification remain pending.
[Fill-observation report](../../../analysis-reports/testnet/ticket-164-fill-observation-profile.md#external-preflight-and-stop-on-2026-12-11)

## Answer — Six-hour fill-observation START and STOP — 2026-12-11

The authorized fresh preview and START passed. One ETHUSDT maker BUY
reached the venue and was canceled unfilled after the active runner
encountered an unrecognized public connector record. An accepted depth
snapshot reproduced the failure locally. The focused correction passed
verification. Authenticated STOP left 150 USDT available, no open orders
and no unresolved outcomes. The first-hour checkpoint was not reached,
and six-hour endurance and external fill coverage remain pending.
[Fill-observation report](../../../analysis-reports/testnet/ticket-164-fill-observation-profile.md#authorized-external-continuation-from-3efa757)

## Answer — Six-hour campaign continuation after fc283ce — 2026-12-11

The focused recorded test covered the accepted snapshot after order
acknowledgment, the next validated quote, and STOP after an unsupported
record. The authorized fresh preview refused a 1,448.74 USDT maker BUY
against a 1,447.65 USDT ask. No START applied. Authenticated STOP confirmed
150 USDT available and zero orders, reservations or unresolved outcomes.
External active snapshot coverage and endurance qualification remain pending.
[Six-hour report](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#continuation-after-fc283ce-on-december-11-2026)

## Answer — Live campaign with a BUY fill — 2026-12-11

Preview and START passed. The active monitor recorded 2,079.125 seconds
before the host's Modern Standby network interruption and the ensuing
private-stream STOP. Authenticated reconciliation closed all order
outcomes and reservations. The BUY fill and inventory-backed paired
SELL admission are verified. The paired SELL was canceled unfilled.
The allocation retained 135.095282 USDT and 0.0103 ETH.
The first-hour checkpoint and six-hour qualification remain pending.
[Live campaign evidence](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#live-campaign-with-an-authenticated-buy-fill-on-december-11-2026)

## Answer — Readiness evidence and retained lot — 2026-12-11

The disjoint interval reconstruction verified 249.178500 seconds of
unknown first-30-minute coverage. An independently reproduced monitor
defect extended evidence lifetime by computation time. The corrective
change and bounded diagnostics passed focused verification. A separate
35-minute order-disabled AC rehearsal completed with zero monitor
gaps and released its scoped Windows power request. The stopped
allocation and its original journal remain preserved. A redacted
BASE fixture replays the original fill, paired SELL reservation and
cancellations. Endurance qualification remains pending.
[Diagnosis and handoff](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#readiness-evidence-and-retained-lot-diagnosis)

## Answer — Real-feed order-disabled endurance — 2026-12-11

The authenticated observation at `ce1736f` ended after 1,101.156
seconds on a conflicting closed-Kline overlap. The observed prefix
had 96.4925% monitoring coverage and remains unscored. Synchronous
clock refresh overlapped 22.657 seconds of missing evidence. The
terminal check found zero open orders and unchanged balances.
`375b220` passed controlled diagnostic quarantine and exact-overlap
recovery verification. The stopped allocation remains preserved.
The six-hour order-enabled decision is NO-GO.
[Real-feed observation report](../../../analysis-reports/testnet/ticket-164-six-hour-endurance-report.md#real-feed-order-disabled-observation-on-december-11-2026)

## Answer — Six-hour five-symbol baseline on 2026-12-23

The [campaign report](../../../analysis-reports/testnet/five-symbol-six-hour-results-2026-12-23.md)
records 21,600 seconds on main revision 73726e71. STOP at deadline
reconciled with zero unexplained differences and zero unsettled deltas.
All five report hashes matched the retained local evidence. Monitoring
recorded 99.167519% simultaneous readiness, below threshold, and the
first-hour checkpoint failed. There were no fills or completed cycles.
This adds endurance evidence only. Ticket 164 remains claimed.

## Answer — Recorder fault at the wire boundary

On the 890377a7 baseline, `pytest gridlab/tests/test_ticket164_recorder_isolation.py -q`
passed one recorded two-grid case. After the durable claim and before
submission, injected recorder backpressure latched the campaign guard.
An independent failed Paper restore granted no authority. The dispatch
fact became REJECTED, the adapter sent zero orders and reopened authority
rejected a second attempt. Allocation and outbox state were unchanged on
retry. Network access was disabled in the test. The test substitutes
healthy market and fee checks and observes a mocked STOP request.
This verifies the placement interlock only. The six-hour result still
falls below the readiness threshold. No new authenticated access occurred.

## Answer — bounded functional qualification

The M0–M2 passes and the later [M3 confirmation, continuation and STOP](../../../analysis-reports/testnet/ticket-164-extended-strategy-execution-report.md#external-m3-qualification-on-2026-12-10)
meet the functional milestones. Attempt 3 supersedes the earlier blocked
preview. The retained preview, START and restart records support the
accepted order 2007244 and reconciliation with zero unresolved commands.
The original SQLite integrity check is report evidence. The journal was
unavailable for a new check. The later authenticated BUY and cancellation
of its paired rung sell are documented above. The wire interlock and
recorded overlap tests cover isolation and duplicate handling through d24afdb7.

The owner directed sustained validation to Azure. The first-hour and
six-hour readiness gates remain failed at 99.167519% simultaneous readiness
over the six-hour baseline. This closure covers bounded strategy operation
only. It grants no further order authority, endurance pass or deployment.
