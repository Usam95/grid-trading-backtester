# 85 — Remove production allocation-tracing overhead

**What to build:** Make normal heavy Studio research workers execute without
Python allocation tracing, while retaining an explicit bounded diagnostic mode.
Operators must continue to receive truthful process-memory diagnostics without
paying profiler overhead during ordinary selected-configuration or staged-search
execution.

**Blocked by:** None — can start immediately; Tickets 69–84 are complete on the
Research Studio integration branch.

**Status:** ready-for-agent

- [ ] The behavior is range-independent for every backend-admissible strict
      replay range; 93,000 bars is only a regression benchmark, never a special
      case, threshold, or execution branch.
- [ ] Normal heavy research workers do not enable `tracemalloc`; peak working
      set continues to come from the existing operating-system process-memory
      boundary.
- [ ] Allocation tracing is available only through an explicit diagnostic mode
      whose activation and limitations are visible in operational diagnostics.
- [ ] Diagnostic mode does not change submitted configuration, execution,
      evidence, artifact, or reuse identity.
- [ ] A bounded representative 93,000-bar selected-configuration comparison demonstrates at
      least a threefold normal-worker speed improvement over traced execution,
      with identical economic fingerprints and hard-gate outcomes.
- [ ] Focused tests cover every existing process-worker research job family,
      cancellation, worker failure/retry, and diagnostic-mode cleanup.
- [ ] Verification remains focused: no archive download, historical Ticket
      69–81 matrix, full staged search, or full canonical capacity trial.

## Implementation contract

- Feature branch: `codex/ticket-85-disable-worker-tracemalloc`
- Commit message: `perf(studio): remove worker tracing overhead`
- Preserve the durable heavy-job admission boundary and bounded process pool;
  do not add a scheduler, store, or alternate execution path.
