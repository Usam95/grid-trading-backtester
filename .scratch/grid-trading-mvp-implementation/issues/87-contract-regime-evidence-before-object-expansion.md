# 87 — Contract regime evidence before object expansion

**What to build:** Preserve complete regime-aware research meaning without
constructing tens of thousands of repeated transition and indicator evidence
objects. Selected-configuration results must retain every meaningful regime
decision, grid plan epoch, safety posture, and gate input through a deterministic
bounded representation that existing Results consumers can read.

**Blocked by:** Ticket 86 — Preserve end-to-end research phase timings.

**Status:** ready-for-agent

- [ ] The representation is defined by ordered domain events and intervals, not
      by a chosen 90-day range, and remains bounded for arbitrary
      backend-admissible strict replay ranges.
- [ ] Repeated non-transition and blocked outcomes are represented as
      deterministic intervals or changes before Pydantic evidence expansion.
- [ ] Actual grid plan epochs and every semantically meaningful regime
      transition remain exact, ordered, and attributable to their source bars.
- [ ] Indicator evidence uses bounded chunks or a change-oriented form where
      exact per-bar values are not contractually required, with deterministic
      reconstruction for views that require them.
- [ ] Existing and migrated evidence produce equivalent transition decisions,
      posture intervals, warnings, hard gates, admissibility, and candidate
      outcomes.
- [ ] Focused cases cover no-transition ranges, prolonged blocked posture,
      rapidly oscillating regimes, warmup/missing values, cancellation, and
      restart.
- [ ] On a representative measured 93,000-bar workload, raw
      `regimes_and_adaptation` bytes
      fall by at least 75 percent and peak working set remains below 2 GiB.
- [ ] Existing immutable artifacts remain readable and are not silently
      reinterpreted; any schema evolution is explicit and identity-bound.

## Implementation contract

- Feature branch: `codex/ticket-87-contract-regime-evidence`
- Commit message: `perf(research): contract regime evidence at source`
- Preserve backend authority and fail-closed evidence semantics; do not omit
  evidence merely to meet a size or speed target.
