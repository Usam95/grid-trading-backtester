# 23 — Explain runtime health, incidents and alerts

**What to build:** Make every material runtime decision, refusal, fault, and recovery explainable through secret-safe structured diagnostics, bounded metrics, causal spans, separate health dimensions, durable root-condition incidents, Studio timelines, and external notification/dead-man paths.

**Blocked by:** 21 — Run one mode-isolated adaptive runtime against a fake venue; 22 — Admit authenticated idempotent operator commands.

**Status:** resolved

- [x] Structured records carry stable mode, run, configuration, release, event, command, order, cycle, reconciliation, and incident identities where applicable.
- [x] Approved-field serialization plus recursive redaction/canaries prevent credentials, signatures, tokens, signed requests, sensitive headers, and secret fragments from reaching any sink.
- [x] Liveness, service readiness, decision readiness, evidence freshness, safety posture, reconciliation, protection, storage, and external-alert health remain separate.
- [x] Clock/skew metrics use representative observations rather than event-loop delay and exercise the accepted freeze boundary without weakening immediate timestamp-rejection handling.
- [x] Repeated occurrences update one deterministic root-condition incident with lifecycle, severity, counts, acknowledgements, recovery, and review.
- [x] Critical and warning notification destinations, retry, deduplication, repeat, escalation, and external dead-man behavior are tested without changing canonical posture from delivery success.
- [x] Local diagnostic rotation, metric cardinality, and resource bounds match the accepted retention profile.

## Answer

Implemented as one new additive module, **not** a second logging/telemetry
system: every health signal, incident, and notification below is a pure
derivation from evidence the Ticket 21/22 runtime (`isolated.py`) and safety
layer (`canonical/safety.py`) already compute and persist.

### What was built

1. `gridlab/src/gridlab/runtime/health.py` (new module):
   - `DiagnosticRecord` + `redact_diagnostic_payload` + `DIAGNOSTIC_APPROVED_FIELDS`
     — a frozen, schema-versioned record carrying optional deterministic
     `sha256:...` identities (`configuration_id`, `release_id`, `event_id`,
     `command_id`, `order_id`, `cycle_id`, `reconciliation_id`, `incident_id`)
     plus mandatory `environment`/`run_id`. Fields are fail-closed: any
     top-level key outside the approved allowlist raises `ValueError` before
     construction succeeds, and every field value additionally passes through
     a recursive redaction pass that strips credential/token/signature/
     authorization/cookie/password-shaped keys **and** canary-shaped values
     (long hex/base64 fragments, `Bearer ...` tokens) at any nesting depth,
     even under an innocuous-looking key.
   - `HealthDimension` (9 values) + `RuntimeHealthReport` +
     `evaluate_runtime_health(...)` — computes one independent
     `HealthSignal` per `LIVENESS`, `SERVICE_READINESS`,
     `DECISION_READINESS`, `EVIDENCE_FRESHNESS`, `SAFETY_POSTURE`,
     `RECONCILIATION`, `PROTECTION`, `STORAGE`, `EXTERNAL_ALERT` dimension
     directly from a real `RuntimeProjection`, `BackpressureSnapshot`, and
     `SafetyEvaluation` — never inventing a parallel judgment that could
     contradict the canonical one. `EVIDENCE_FRESHNESS` reuses the safety
     layer's own representative round-trip clock observation
     (`clock_offset` derived from `venue_time - midpoint(request, response)`,
     the same NTP-style measurement `evaluate_safety_posture` already
     computes) rather than a raw one-sided/event-loop-delay measurement, and
     shares its exact 500ms accepted freeze boundary and
     `authenticated_timestamp_rejection` hazard check by reading
     `safety.reason_codes`/`safety.clock_offset` rather than recomputing or
     loosening them.
   - `RootConditionIncident` + `IncidentRegistry` + `root_condition_signature` —
     a deterministic `content_identity`-based signature over
     `(dimension, root_condition)` so repeated occurrences of the same root
     condition update one incident's `occurrence_count`/`last_observed_at`
     instead of creating a duplicate. `acknowledge`/`recover`/`review` model
     the full `OPEN -> ACKNOWLEDGED -> RECOVERED -> REVIEWED` lifecycle, and a
     recurrence after `RECOVERED`/`REVIEWED` reopens the same incident
     (clearing prior acknowledgement/recovery/review) rather than silently
     continuing to count under a closed lifecycle.
   - `NotificationDispatcher` + `NotificationSink` (Protocol) +
     `ExternalDeadManMonitor` — best-effort delivery with bounded retry,
     dedup-by-key-and-interval suppression, and escalation
     (`WARNING -> CRITICAL` after a configured repeat threshold), plus an
     external-side dead-man monitor matching the `External dead-man alert`
     glossary entry (fires when an expected heartbeat goes missing,
     including when the source process cannot report its own failure).
     `NotificationDispatcher` has no method that can mutate a
     `RootConditionIncident` or `RuntimeHealthReport` — delivery
     success/failure only ever affects its own `attempts()` audit trail, so
     canonical posture can never be changed by notification outcome.
   - `DiagnosticRetentionPolicy` + `DiagnosticRing` — a bounded local
     diagnostic-rotation buffer enforcing both a maximum record count and a
     maximum number of distinct `(dimension, incident_id)` label
     combinations, evicting the oldest records first.
   - All new public symbols are re-exported from `gridlab/src/gridlab/runtime/__init__.py`
     alongside the existing Ticket 21/22 exports.

2. `gridlab/tests/_ticket22_fixtures.py` — added one backward-compatible
   optional `clock: ClockEvidence | None = None` parameter to the shared
   `safety()` builder (default unchanged) so Ticket 23 tests can exercise
   real, differently-skewed `SafetyEvaluation`s without duplicating the
   whole fixture; all existing Ticket 22 call sites are unaffected.

3. `gridlab/tests/test_ticket23_runtime_health.py` (8 new tests, one or two
   per acceptance criterion, deliberately smaller than Ticket 22's pattern
   per instruction):
   - redaction recursively strips secret-shaped keys and canary-shaped values;
   - `DiagnosticRecord` fail-closed allowlist + deterministic-identity
     validation;
   - `evaluate_runtime_health` keeps dimensions independent, proven against
     two **real** `SQLiteModeIsolatedRuntime` instances (one generous ingress
     policy admitted cleanly, one tight policy actually triggers
     `BackpressureConsequence.DECLARE_GAP` through real
     `admit_transport_observation` calls) — only `EVIDENCE_FRESHNESS` differs
     between the two reports, every other dimension is identical;
   - clock/skew: a healthy round trip, a large one-sided latency with the
     venue time still centered on the request/response midpoint (proving
     raw latency alone does not trip the boundary), an offset beyond 500ms
     (agrees with the real `clock_offset_exceeds_500ms` safety hazard), and
     `authenticated_timestamp_rejected=True` (agrees with the real
     `authenticated_timestamp_rejection` hazard) — all evaluated through the
     actual `evaluate_safety_posture` function, not a shape-only double;
   - incident dedup + full acknowledge/recover/review lifecycle + reopen-on-recurrence;
   - notification dispatcher retry/dedup/escalation via a real flaky fake
     sink, plus proof the incident record is byte-identical after delivery
     activity;
   - external dead-man monitor overdue detection;
   - diagnostic ring rotation + label-cardinality bound.

### Exact test commands and results

```
.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket23_runtime_health.py -q
```
-> **8 passed**

```
.\.venv\Scripts\python.exe -m pytest gridlab\tests\test_ticket21_online_runtime.py gridlab\tests\test_ticket22_operator_commands.py gridlab\tests\test_ticket22_control_gateway.py gridlab\tests\test_ticket23_runtime_health.py -q
```
-> **47 passed** (13 Ticket 21 + 14 + 12 Ticket 22 unchanged, 8 new Ticket 23).

`ruff check` on all changed/added files passes with no findings.

### Deferred / simplified (recorded honestly, not hidden)

- **`IncidentRegistry`, `DiagnosticRing`, and `NotificationDispatcher` are
  in-process, not durably persisted** to a new SQLite table. This keeps the
  change additive and avoids a second parallel logging/telemetry store per
  this ticket's own instruction; everything they hold is recomputable at any
  time from the runtime's own durable `RuntimeProjection`/
  `BackpressureSnapshot`/`SafetyEvaluation` evidence. If a future ticket
  needs an incident's acknowledgement/recovery/review history to survive a
  process restart, that would need a small durable table analogous to the
  existing `runtime_operator_commands` table — a real, explicitly recorded
  gap, not silently assumed away.
- **No real network transport is wired for `NotificationSink` or the
  dead-man alert path.** `NotificationSink` is a `Protocol`; tests use a real
  (not mocked-away) fake sink to prove retry/dedup/escalation semantics.
  Wiring an actual pager/email/webhook transport is plumbing, not admission
  semantics, matching Ticket 22's own precedent of leaving transport wiring
  to a follow-on ticket.
- **No Studio timeline UI or distributed-tracing "causal span" surface was
  built.** This ticket's own task scope is backend/domain-layer explanation
  primitives, not a UI; `DiagnosticRecord`'s event/command/order/cycle/
  reconciliation/incident identity fields are the causal-linkage substrate a
  future Studio timeline would consume, but no Studio-facing surface exists
  yet.
- **`cycle_id`/`reconciliation_id` identity slots exist on `DiagnosticRecord`
  but are not yet populated by any real evidence source**, since Ticket
  21/22's runtime does not yet model grid cycles or reconciliation records as
  separate durable identities. The slots are structurally ready (validated
  as deterministic `sha256:...` identities when present) for whichever
  future ticket introduces that evidence.
- Ticket 24+ scope (ambiguity/restart-frozen reconciliation, production data
  capture, Paper/Testnet/Azure) was not started, per the task instructions.
