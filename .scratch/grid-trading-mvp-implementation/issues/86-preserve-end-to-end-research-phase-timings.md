# 86 — Preserve end-to-end research phase timings

**What to build:** Give operators a durable, low-overhead timing breakdown for
one research trial from admitted work through persisted artifact. The breakdown
must identify where elapsed time is spent without changing scientific evidence
or any identity used for reuse and admissibility.

**Blocked by:** Ticket 85 — Remove production allocation-tracing overhead.

**Status:** resolved

- [x] Timing and count diagnostics work for every backend-admissible range and
      scale with actual bars and evidence; no calendar duration or bar count is
      hard-coded.
- [x] Durable diagnostics separately report data preparation, canonical replay,
      evidence construction, model projection, hard-gate evaluation, artifact
      encoding/compression, staging, verification, and persistence durations.
- [x] Existing engine input, preparation, replay, and finalization timings are
      retained instead of being discarded at the evidence boundary.
- [x] Diagnostics include relevant record counts, raw and compressed byte
      counts, and process peak working set for interpreting each phase.
- [x] Phase totals reconcile with worker elapsed time within a documented
      tolerance, including failed and cancelled trials.
- [x] Timings survive restart and job reattachment but remain explicitly
      non-identity-bearing and cannot affect reuse, gates, or candidate status.
- [x] Instrumentation adds less than two percent wall-clock overhead in a
      bounded repeated comparison.
- [x] A representative 93,000-bar production-shaped selected-configuration run identifies its
      three most expensive phases; the test may use an injected bounded fixture
      and must not download an archive or run the historical capacity matrix.

## Implementation contract

- Feature branch: `codex/ticket-86-research-phase-timings`
- Commit message: `perf(studio): expose research phase timings`
- Extend existing durable lifecycle and artifact diagnostics; do not create a
  telemetry store or put nondeterministic timings into evidence identities.

## Answer

Implemented on the isolated feature branch `codex/ticket-86-research-phase-timings`.

Phase results:

- Added durable diagnostics for data preparation, canonical replay, evidence
  construction, model projection, hard-gate evaluation, artifact
  encoding/compression, staging, verification, and persistence. The existing
  canonical engine and durable lifecycle remain authoritative; a phase is zero
  only when that path is not applicable.
- Retained engine input-materialization, strategy-preparation, replay,
  finalization, compiled cold-startup, and compiled warm-replay timings in the
  diagnostic envelope. Evidence serialization uses a timing-free provenance
  projection, so timing values cannot alter evidence identity.
- Counts, raw/compressed byte lengths, and process peak working set are recorded
  from actual bars, fills, evidence sections, artifacts, and the existing
  process metric. No calendar duration or bar-count branch was added.

Reconciliation and overhead:

- The recorder documents and reports a 2% reconciliation tolerance with a
  10-millisecond floor for both worker-only and end-to-end phase totals.
  Worker failures, cooperative cancellation, process fallback results, and
  coordinator finalization receive terminal diagnostic envelopes.
- The bounded 93,000-bar injected fixture reported
  `data_preparation`, `canonical_replay`, and `evidence_construction` as its
  three most expensive phases, with a final 0.466308-second phase total and
  both worker/end-to-end reconciliation checks passing. It does not download
  an archive or run a historical matrix.
- The repeated production-shaped timing comparison measured plain `25.998454s`
  versus timed `26.133121s` (`0.52%` observed overhead; within the `<2%`
  acceptance bound).

Durability and safety:

- Trial diagnostics are stored in the existing result-free SQLite summary and
  lifecycle metadata, and remain available after closing/reopening the store
  and reattachment. Lease-bound writes reject stale workers after terminal
  finalization.
- Timings are explicitly excluded from artifact identity, reuse keys, hard
  gates, ranking, and candidate eligibility. Artifact encoding and verification
  remain content-addressed and deterministic; cancellation, restart, leases,
  bounded workers, durable admission, and cache behavior remain on their
  existing paths.

Verification:

- Passed: `gridlab-studio/tests/test_ticket86_research_phase_timings.py -q -s`
  (4 tests, including the bounded 93,000-bar fixture, repeated overhead
  comparison, stale-lease protection, and SQLite restart check).
- Passed: non-heavy Ticket 85 worker regressions (7 tests), Ticket 64 lifecycle,
  Ticket 73 artifact integrity, Ticket 83 admissibility, and Ticket 48 evidence
  and schema regressions.
- Passed: Ruff, Python compilation, `git diff --check`, OpenAPI export, and
  typed frontend contract generation/typecheck for both Studio frontends.
- The inherited Ticket 85 93,000-bar canonical-versus-tracing comparison was
  intentionally stopped after roughly ten minutes of single-core work; it was
  previously isolated and passing before this ticket. No archives, historical
  matrices, full staged searches, capacity trials, or complete baseline gate
  were run.

Warnings:

- The unchanged Ticket 69 scaling test reports `1471` units for the 1,000-bar
  case instead of `1000`; Ticket 86 does not touch that code.
- The host emits an unrelated missing Anaconda PowerShell-profile warning and
  pytest emits existing Pydantic/FastAPI deprecation warnings.

Changed files:

- `gridlab-studio/backend/research_timing.py`
- `gridlab-studio/backend/gridlab_runs.py`
- `gridlab-studio/backend/research_artifacts.py`
- `gridlab-studio/backend/research_search_parallel.py`
- `gridlab-studio/backend/research_search_service.py`
- `gridlab-studio/backend/schemas.py`
- `gridlab-studio/backend/studio_runs.py`
- `gridlab/src/gridlab/engine/compiled.py`
- `gridlab-studio/tests/test_ticket86_research_phase_timings.py`
- regenerated `gridlab-studio/frontend-typed/` and `gridlab-studio/frontend-research-v2/`
  OpenAPI/type declaration files.

Branch: `codex/ticket-86-research-phase-timings`

Commit SHA: `4d2b3e5c0ce8df90080df88f3fb60615164a99d9`.

Integration readiness: ready for review and merge into
`codex/regime-aware-research-studio-migration`; not merged here.
