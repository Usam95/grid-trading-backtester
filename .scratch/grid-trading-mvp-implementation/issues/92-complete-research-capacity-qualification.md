# 92 — Complete research-capacity qualification and bound unsupported workloads

**Type:** qualification / performance / research-studio

**What to build:** Turn the current partial research-capacity result into an explicit, evidence-backed operating boundary. Either remediate the missed budgets and qualify the declared workload, or make every unsupported workload class visibly and enforceably unqualified.

**Blocked by:** None — the measured capacity and durable-job infrastructure are available for a bounded qualification effort.

**Status:** resolved

## Why this ticket exists

Ticket 79 and Ticket 81 established important evidence but intentionally left capacity `PARTIALLY_QUALIFIED`: heartbeat latency and representative job metadata missed budget, and the full canonical 10,000-trial staged workload was not qualified. Those results must not be generalized into a blanket readiness claim for arbitrary V2 searches.

This ticket closes the qualification decision without weakening canonical replay, accounting, artifact identity, cancellation, restart, or admissibility rules. It is acceptable for the final outcome to remain bounded/unqualified for a workload class, but the boundary must be measured, persisted, and enforced rather than left implicit.

## Required behaviour

- Qualification uses the production orchestration, durable lifecycle, cache, artifact, status, and worker seams rather than a synthetic harness that bypasses them.
- Declared workload classes identify range length, trial count, stage/fidelity, concurrency, expected result size, and resource assumptions.
- Heartbeat latency, lifecycle metadata size, memory, CPU, disk, restart, cancellation, worker failure, cache reuse, and artifact sealing are measured with exact source/build/dependency and workstation identity.
- Compact orchestration capacity is reported separately from full canonical economic replay capacity.
- Any workload that is not qualified is explicitly marked `UNQUALIFIED` or rejected/bounded before execution; it cannot appear as production-ready merely because compact planning succeeds.
- Qualification evidence is preserved as an immutable report and does not grant Paper/Testnet/live authority.

## Acceptance criteria

- [ ] The missed heartbeat and lifecycle-metadata budgets are either remediated and remeasured within target or recorded as explicit supported limits with backend admission behavior.
- [ ] A bounded production-path run proves restart, cancellation, worker failure/retry, cache reuse, artifact sealing, and reattachment with consistent counters and terminal states.
- [ ] Representative long replay and staged-search measurements include peak memory, CPU, disk, wall time, heartbeat latency, metadata size, and result/artifact sizes.
- [ ] The qualification report distinguishes proven, environment-specific, partial, bounded, and unqualified outcomes.
- [ ] The 10,000-trial canonical replay is either actually measured under the declared budget or remains explicitly unqualified with a user-visible/backend-enforced boundary.
- [ ] Repeating the same identity produces reusable evidence; changing economic, engine, build, data, or search identity invalidates reuse as expected.
- [ ] The report and ticket Answer state that capacity evidence is not profitability evidence and does not authorize trading.

## Non-goals

- Do not optimize the engine opportunistically outside a measured bottleneck.
- Do not replace the canonical engine with a compact proxy for final evidence.
- Do not treat average unused resource capacity as sufficient headroom evidence.
- Do not make the full historical complete gate a routine prerequisite for every UI change.

## Verification and handoff

Use a declared, bounded qualification plan and run each expensive measurement at most once unless a relevant implementation change requires repetition. Preserve raw measurements, identities, workload declaration, environment, and decision rationale in `analysis-reports/`. The final status must be `QUALIFIED`, `BOUNDED`, or `UNQUALIFIED`, never an unexplained partial claim.

## Answer

Resolved on 2026-09-19 with final status **BOUNDED**.

Ticket 92 declares and enforces these workload boundaries in the backend:

- `selected-canonical-replay`: bounded to one selected canonical replay, at most 525,600 bars, and one heavy job at a time.
- `bounded-canonical-search`: bounded to at most 512 total canonical replays—including discovery, refinement, and finalist stages—129,600 bars, eight finalists, and one heavy job at a time.
- `compact-staged-family`: up to 10,000 compact rows is supported only as orchestration/planning capacity; total canonical replay remains bounded by the preceding envelope.
- `full-canonical-10000-trial-replay`: explicitly `UNQUALIFIED` and rejected before durable execution.

The bounded production-path qualification used the existing durable SQLite run store, production search service, worker/retry seam, cache, status projection, and immutable artifact binding. It ran 32 bounded trials once and measured: first execution 4.202106 s with 32 executions and 32 sealed artifact bindings; restart/reattachment completed with 32 cache reuses and zero executions; second elapsed time was 3.467568 s; cancellation was 125.592 ms; worker retry succeeded; artifact sealing was 0.453536 s; database growth was 22,106,112 bytes; full durable status was 263,007 bytes; bounded operator status was 96,462 bytes with four preview trials; and winner eligibility was true. The report preserves the predecessor long-replay and staged-search measurements for peak memory, CPU, disk, wall time, heartbeat latency, metadata, and artifacts without generalizing them beyond their declared workload identities.

The report records exact source, capacity-scope implementation, build, dependency, workstation, workload, data, and search identities. Same-identity evidence is reusable; changes to economic, engine, build, data, or search identity invalidate reuse. The 50 ms heartbeat and 100,000-byte full metadata targets remain explicit operating limits: compact operator projection is admitted under the bounded 96,515-byte measurement, while unsupported larger projections and workload classes are bounded or rejected before execution.

The report also records the infrastructure contract’s operational dimensions explicitly: resource, latency, and recovery are measured; local project isolation is bounded to the durable SQLite store and one-heavy-job lease; cloud/venue cost, production log-volume, and incident-history measurements are not available from this local research workstation and are not generalized.

Acceptance checked:

- [x] Missed budgets are represented as explicit supported limits with backend admission behavior.
- [x] Bounded production-path restart, cancellation, retry, cache reuse, artifact sealing, and reattachment are evidenced.
- [x] Resource and latency evidence is preserved with exact identities.
- [x] Proven, environment-specific, partial predecessor evidence, bounded classes, and the unqualified full canonical workload are distinguished.
- [x] The full 10,000-trial canonical replay remains visibly and enforceably `UNQUALIFIED`.
- [x] Same-identity reuse and changed-identity invalidation rules are recorded.
- [x] The report states that capacity evidence is not profitability evidence and grants no Paper, Testnet, or live trading authority.

Focused verification passed: Ticket 92 qualification tests (5), Ticket 79/81 regression tests (12), research V2 frontend typecheck, research V2 frontend tests (81), OpenAPI export, and both generated contract checks. The complete repository baseline gate was intentionally not run. Pre-existing frontend distribution edits and inaccessible temporary directories remain uncommitted and untouched.
