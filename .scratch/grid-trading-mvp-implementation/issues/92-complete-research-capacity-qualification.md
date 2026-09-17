# 92 — Complete research-capacity qualification and bound unsupported workloads

**Type:** qualification / performance / research-studio

**What to build:** Turn the current partial research-capacity result into an explicit, evidence-backed operating boundary. Either remediate the missed budgets and qualify the declared workload, or make every unsupported workload class visibly and enforceably unqualified.

**Blocked by:** None — the measured capacity and durable-job infrastructure are available for a bounded qualification effort.

**Status:** ready-for-agent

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
