# 89 — Optimize the small-order compiled execution adapter

**What to build:** If durable phase diagnostics show that the compiled
resting-order adapter still consumes at least ten percent of a representative
selected-configuration run after the earlier efficiency work, remove its
per-bar conversion overhead or deterministically select the faster canonical
matcher for small order books.

**Blocked by:** Ticket 86 — Preserve end-to-end research phase timings. This
ticket is conditional and must be closed `wontfix` with recorded evidence if the
ten-percent threshold is not met after Tickets 85–88.

**Status:** ready-for-agent

- [ ] Matcher behavior and selection are independent of calendar duration and
      work for every backend-admissible replay range.
- [ ] Profiling first measures order-object conversion, buffer allocation, and
      matcher execution separately on a production-shaped regime-aware run.
- [ ] Implementation proceeds only when the compiled adapter accounts for at
      least ten percent of total selected-run wall time after prerequisite work.
- [ ] The chosen path reuses bounded buffers or deterministically selects the
      faster canonical matcher without bypassing accounting or safety behavior.
- [ ] Matcher selection and implementation identity are deterministic and
      visible in execution provenance.
- [ ] Reference and compiled paths retain identical economic fingerprints over
      the established fill, fee, partial-fill, cancellation, and terminal
      disposal parity matrix.
- [ ] The production-shaped fixture improves engine replay by at least 20
      percent without regressing large-order-book or Ticket 77 qualification
      workloads.
- [ ] Verification uses bounded fixtures only; no archive download, full staged
      search, or historical complete matrix is required.

## Implementation contract

- Feature branch: `codex/ticket-89-small-order-compiled-adapter`
- Commit message: `perf(engine): optimize small-order execution adapter`
- Do not broaden the compiled kernel beyond parity-proven behavior.
