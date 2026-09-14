# 87 — Contract regime evidence before object expansion

**What to build:** Preserve complete regime-aware research meaning without
constructing tens of thousands of repeated transition and indicator evidence
objects. Selected-configuration results must retain every meaningful regime
decision, grid plan epoch, safety posture, and gate input through a deterministic
bounded representation that existing Results consumers can read.

**Blocked by:** Ticket 86 — Preserve end-to-end research phase timings.

**Status:** resolved

- [x] The representation is defined by ordered domain events and intervals, not
      by a chosen 90-day range, and remains bounded for arbitrary
      backend-admissible strict replay ranges.
- [x] Repeated non-transition and blocked outcomes are represented as
      deterministic intervals or changes before Pydantic evidence expansion.
- [x] Actual grid plan epochs and every semantically meaningful regime
      transition remain exact, ordered, and attributable to their source bars.
- [x] Indicator evidence uses bounded chunks or a change-oriented form where
      exact per-bar values are not contractually required, with deterministic
      reconstruction for views that require them.
- [x] Existing and migrated evidence produce equivalent transition decisions,
      posture intervals, warnings, hard gates, admissibility, and candidate
      outcomes.
- [x] Focused cases cover no-transition ranges, prolonged blocked posture,
      rapidly oscillating regimes, warmup/missing values, cancellation, and
      restart.
- [x] On a representative measured 93,000-bar workload, raw
      `regimes_and_adaptation` bytes
      fall by at least 75 percent and peak working set remains below 2 GiB.
- [x] Existing immutable artifacts remain readable and are not silently
      reinterpreted; any schema evolution is explicit and identity-bound.

## Implementation contract

- Feature branch: `codex/ticket-87-contract-regime-evidence`
- Commit message: `perf(research): contract regime evidence at source`
- Preserve backend authority and fail-closed evidence semantics; do not omit
  evidence merely to meet a size or speed target.

## Answer

Resolved on the isolated feature branch `codex/ticket-87-contract-regime-evidence`.

Representation semantics:

- `gridlab.research.regime_evidence` contracts the strategy trace before
  backend Pydantic projection. Actual grid-plan epochs and non-blocked
  transition outcomes remain exact records. Repeated `BLOCK_EXPOSURE` outcomes
  become deterministic contiguous posture intervals retaining entry records,
  every material change, source-record bounds, exit posture, gates, and reasons.
- Indicator evidence retains every source field in fixed-size column chunks;
  values that are constant within a chunk move to a chunk constant map while
  variable columns remain exact. The backend series has a content identity and
  reconstructs legacy indexed snapshot reads on demand. The frontend consumes
  the columns directly for charts. No evidence is dropped and no
  replay-duration special case is used.
- The explicit `gridlab-run-evidence/v4` envelope adds an identity-bound
  `GridLabRegimeEvidence` ordered event index and preserves `v3` row-list
  readability through normalization. Artifact overview/audit identities and
  lazy regime partitions include the new contract without changing backend
  authority or fail-closed incomplete-run semantics.

Equivalence and measurements:

- Ticket 69 reference/incremental transition parity and Ticket 70 posture
  compaction equivalence remain green; real Ticket 16 and Phase 5 evidence
  paths validate the compact series, transition evidence, provenance, and
  incomplete-range behavior. Ticket 73 legacy/artifact projection and Ticket
  64 cancellation/restart regressions remain green.
- The measured 93,000-bar fixture reduced raw
  `regimes_and_adaptation` JSON from `60,552,280` to `6,847,083` bytes
  (`88.69%` reduction). Deterministic gzip bytes reduced from `2,005,101` to
  `1,200,611` (`40.12%` reduction). Peak traced working set was
  `29,962,086` bytes (`28.57 MiB`), below the 2 GiB bound.

Focused verification:

- `pytest gridlab/tests/test_ticket87_regime_evidence.py -q -s --disable-warnings`
  — 7 passed, including no-transition, prolonged/oscillating blocked posture,
  warmup/missing, cancellation contract, identity, and bounded 93,000-bar
  measurement.
- `pytest gridlab-studio/tests/test_ticket87_regime_schema.py -q -s --disable-warnings`
  — 5 passed; `test_ticket48_gridlab_evidence.py` plus
  `test_ticket48_evidence_schema.py` — 19 passed; Phase 5 provenance audit —
  5 passed; selected Ticket 16 evidence/provenance tests — 3 passed.
- Selected Ticket 69 parity plus all Ticket 70 posture tests — 15 passed;
  selected Ticket 64 cancellation/restart tests — 4 passed; selected Ticket 73
  artifact/legacy/restart tests — 3 passed.
- Typed frontend `typecheck` passed for both Studio frontends; the focused
  `GridLabAnalysis.test.tsx` run passed all 15 tests. Changed-file Ruff and
  `git diff --check` passed. OpenAPI and generated TypeScript contracts were
  refreshed with `tools/export_studio_openapi.py` and `contracts:generate`.

Warnings and boundaries: the repository emits its existing missing-Anaconda
PowerShell profile warning and permission warnings for preserved inaccessible
temporary directories. One initially mis-scoped frontend command also ran an
unrelated `GridLabPanel` test and exposed a divergence-note failure; the final
focused `GridLabAnalysis` run passed. No archives were
downloaded, and no historical matrices, staged searches, capacity trials, or
complete baseline gate were run.

Changed files: `gridlab/src/gridlab/research/regime_evidence.py`, its package
export and focused tests; Studio `gridlab_runs.py`, `schemas.py`,
`research_artifacts.py`, `research_results.py`, focused schema/provenance tests;
typed Studio analysis/port/tests and generated OpenAPI contracts; and the
matching generated contract for `frontend-research-v2`.

Implementation commits: `36612ba`, `51eec50`, and `246759d` (all
`perf(research): contract regime evidence at source`). The follow-up
ticket/map resolution commit records this Answer. Git author and committer
identities were verified as `usam.sersultanov@gmail.com`.
