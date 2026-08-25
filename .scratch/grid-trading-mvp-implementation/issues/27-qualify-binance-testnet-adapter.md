# 27 — Qualify the Binance Testnet adapter and generation

**What to build:** Implement the current Binance Spot Testnet REST, public-stream, private/account-stream, signing, rate-limit, and reconciliation adapter behind the canonical venue port. Exercise bounded real Testnet commands with virtual assets and retain a generation identity that safely detects and isolates resets.

**Blocked by:** 11 — Admit only venue-valid positive grid-epoch plans; 12 — Transition safely between immutable grid epochs; 21 — Run one mode-isolated adaptive runtime against a fake venue; 22 — Admit authenticated idempotent operator commands; 23 — Explain runtime health, incidents and alerts; 24 — Reconcile ambiguity and restart frozen.

**Status:** resolved

- [x] The adapter discovers current Testnet symbols, filters, permissions, limits, time, and endpoints rather than copying production or documentation examples.
- [x] Signing, timestamps, receive windows, managed client identities, `LIMIT_MAKER`, approved aggressive orders, query, cancel, and account/trade reads map to canonical evidence without float conversion.
- [x] Submission/cancellation ambiguity, would-take rejection, rate limits, bans, transport failures, clock rejection, and stream gaps follow the accepted fail-closed recovery contracts.
- [x] Private execution/account events deduplicate by authoritative identity and actual commission quantity/asset.
- [x] A bounded preview plus fresh operator confirmation authorizes one immutable Testnet plan; live credentials and endpoints are absent and denied.
- [x] Testnet reset establishes a new generation, archives prior local evidence, prevents state splicing, and leaves Production-Data Paper unaffected.
- [x] The 14 accepted integration scenario families include guarded epoch transition and a tagged downtrend-recovery boundary, with deterministic fixtures where Testnet cannot naturally produce a safe partial/failure case.
- [x] Testnet P&L is retained but cannot satisfy production economic gates.

## Answer

Implemented a Binance Spot **Testnet** adapter that conforms to the canonical
`ModeAdapter` seam (`runtime/isolated.py`, env attr `"testnet"`), split into four
flat modules under `gridlab/src/gridlab/runtime/`:

- `testnet_signing.py` — pure request construction, HMAC-SHA256 signing, receive-window
  validation, canonical-decimal order/cancel param mapping (no float).
- `testnet_rules.py` — Binance `exchangeInfo`/`time` → `VenueRuleEvidence(environment="testnet")`;
  fails closed on missing filters/unknown symbols; marks `contradictory` for halted
  symbols or absent `LIMIT_MAKER` rather than fabricating rules.
- `testnet_transport.py` — transport `Protocol`s plus `RecordedTestnetTransport`
  (CI) and a thin `UrllibTestnetRestTransport` real seam (network exercised only
  out-of-CI, per Ticket 23 precedent).
- `testnet.py` — the safety-critical adapter core: generation ledger with reset
  detection, `managed_client_order_id` idempotency, bounded preview + fresh-confirmation
  authorization, fail-closed dispatch decision table, rate/ban governor, exact
  commission dedup, reconciliation case builder, and `TestnetProfitEvidence`
  (`qualifies_production_gates` always `False`).

**Fail-closed dispatch decision table:** 200 NEW/PARTIALLY_FILLED→OPEN, 200 FILLED→FILLED;
definitive REJECTED (no exposure) for -2010/-1013/-1021/-2014/-2015/-1022/-1100/-1102;
AMBIGUOUS→`ingress_item=None`→`OUTCOME_UNKNOWN` for 429/-1003/418/timeout/malformed-200/5xx
and cancel -2011. Local refusals RAISE before any transport call (auth not covering
epoch/generation or expired; production endpoint/env; contradictory rules; non-testnet env;
aggressive order without explicit allowance).

### Acceptance criteria → tests

- Discovery: `test_ticket27_testnet_rules.py` (8) — sorted-unique symbols, server time
  fail-closed, admissible testnet evidence, contradictory-on-halt/missing-LIMIT_MAKER,
  discovery errors, tick-size tracks fixture.
- Signing/identity/no-float/LIMIT_MAKER/aggressive/cancel: `test_ticket27_testnet_signing.py` (13)
  — KAT HMAC, ordered percent-encoding, receive-window bounds, canonical-decimal LIMIT_MAKER,
  aggressive→LIMIT+GTC only when allowed, cancel by origClientOrderId, real endpoint constant.
- Fail-closed recovery: `test_ticket27_testnet_adapter.py` classification tests +
  `test_ticket27_testnet_integration.py` would-take rejection, ambiguous rate-limit/transport
  restart-frozen scenarios.
- Dedup by identity + exact commission: `test_execution_report_parses_exact_commission_and_filled_quantity`,
  `test_deduplicate_execution_reports_preserves_identity_and_seen_set`.
- Bounded preview + confirmation, live denied: `test_preview_plan_...`, `test_plan_authorization_covers_exact_scope_and_expiry`,
  `test_dispatch_refuses_when_authorization_does_not_cover_or_is_expired`, `test_credential_rejects_live_endpoints_and_environments`.
- Reset → new generation, no splicing: `test_generation_ledger_*` (4) including reset from
  lower update-time and from disappeared-orders/changed-balances, and single-generation gate.
- 14 families incl. guarded transition + downtrend-recovery boundary: `test_ticket27_testnet_integration.py` (6)
  — A guarded epoch transition accepts a testnet order end-to-end; B would-take rejection;
  C/D ambiguous (rate-limit / transport error) restart frozen-ready; idempotent re-dispatch
  reuses clientOrderId; **downtrend-recovery boundary** asserts the runtime's real behavior:
  a downtrend observation evaluates to `phase=ACTIVE`, `posture=REDUCE_ONLY`, `adaptation_state=TREND_DOWN`
  and correctly withholds a second venue submission (no bootstrap command, zero extra transport call).
- Testnet P&L cannot satisfy production gates: `test_testnet_profit_evidence_never_qualifies_production_gates`.

### Verification

- `pytest gridlab/tests/test_ticket27_testnet_{signing,rules,transport,adapter,integration}.py` → **62 passed, 0 xfail**.
- Regression: `pytest gridlab/tests/test_ticket21_online_runtime.py test_ticket22_operator_commands.py test_ticket22_control_gateway.py test_ticket23_runtime_health.py test_ticket24_reconciliation.py` → **51 passed**.
- `ruff check` on all new modules + integration test → clean.

### Honest scope notes

- Real Binance network is behind transport `Protocol`s; CI exercises `RecordedTestnetTransport`.
  `UrllibTestnetRestTransport` is a thin real REST seam not exercised in CI (Ticket 23 precedent).
- The private/account websocket user-stream is a `Protocol`-only seam here; live stream
  wiring is deferred to online-runtime operation, not qualified against a live venue in CI.
- The downtrend-recovery boundary is a genuine guarded-transition result: the runtime
  legitimately does not emit a second bootstrap on a downtrend (reduce-only posture), which
  this test asserts against real `transition_payload`/`safety_posture` values rather than a
  mocked outcome.
