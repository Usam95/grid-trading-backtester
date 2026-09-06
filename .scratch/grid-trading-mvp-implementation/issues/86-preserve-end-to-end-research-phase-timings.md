# 86 — Preserve end-to-end research phase timings

**What to build:** Give operators a durable, low-overhead timing breakdown for
one research trial from admitted work through persisted artifact. The breakdown
must identify where elapsed time is spent without changing scientific evidence
or any identity used for reuse and admissibility.

**Blocked by:** Ticket 85 — Remove production allocation-tracing overhead.

**Status:** ready-for-agent

- [ ] Timing and count diagnostics work for every backend-admissible range and
      scale with actual bars and evidence; no calendar duration or bar count is
      hard-coded.
- [ ] Durable diagnostics separately report data preparation, canonical replay,
      evidence construction, model projection, hard-gate evaluation, artifact
      encoding/compression, staging, verification, and persistence durations.
- [ ] Existing engine input, preparation, replay, and finalization timings are
      retained instead of being discarded at the evidence boundary.
- [ ] Diagnostics include relevant record counts, raw and compressed byte
      counts, and process peak working set for interpreting each phase.
- [ ] Phase totals reconcile with worker elapsed time within a documented
      tolerance, including failed and cancelled trials.
- [ ] Timings survive restart and job reattachment but remain explicitly
      non-identity-bearing and cannot affect reuse, gates, or candidate status.
- [ ] Instrumentation adds less than two percent wall-clock overhead in a
      bounded repeated comparison.
- [ ] A representative 93,000-bar production-shaped selected-configuration run identifies its
      three most expensive phases; the test may use an injected bounded fixture
      and must not download an archive or run the historical capacity matrix.

## Implementation contract

- Feature branch: `codex/ticket-86-research-phase-timings`
- Commit message: `perf(studio): expose research phase timings`
- Extend existing durable lifecycle and artifact diagnostics; do not create a
  telemetry store or put nondeterministic timings into evidence identities.
