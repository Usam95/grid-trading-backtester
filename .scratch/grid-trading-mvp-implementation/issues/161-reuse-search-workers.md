# 161 — Reuse process workers across Search stages

Type: performance
Status: resolved
Blocked by: 156

## What to build

If stage startup dominates, a job-scoped pool handles active stages and preserves cancellation, worker death and cleanup bounds.

## Acceptance criteria

- [x] If stage startup dominates, a job-scoped pool handles active stages and preserves cancellation, worker death and cleanup bounds.
- [x] One job-scoped pool handles active stage batches only when diagnostics show restart/preparation cost.
- [x] No prior-stage state leaks into trials; worker death, cancellation, and cleanup remain bounded.
- [x] Before changing pool lifetime, compare bounded multi-stage execution with separate pools against a job-scoped reused pool and report startup/preparation cost, process count, output identity, and cleanup behavior.
- [x] Add focused behavior or route tests for the changed seam and record exact results; do not infer economic qualification from fixture tests.

## Measurement gate

Ticket 136 measured one two-worker pool call, but explicitly did not measure
long-lived worker reuse across Search stages. The bounded comparison is recorded
in analysis-reports/ticket-161-stage-worker-reuse-evaluation.md and its
machine-readable companion. It separates worker startup/readiness, compiled
cold-start, prepared-data work, dispatch, replay, and cleanup; exercises stage
boundaries, cancellation, and worker death; and proves exact normalized evidence
identity parity. The measured savings justified job-scoped reuse.

## Boundaries

Findings: P7. Read both validation reports and the repository context/ADRs before implementation. Work only this ticket in its own feature worktree from current main after blockers resolve. Production Search capacity remains fail-closed; diagnostic Ticket 136 is separate.

## Completion

The main agent reviews the diff and focused verification, records limitations and an evidence-backed Answer, then integrates according to repository policy. Use only the repository-approved author/committer identity.

## Answer

Implemented one reusable bounded process pool per active staged Search
coordinator call. The pool retains its workers only after successful stage
batches, recreates an idle worker that died between stages, and closes on
coordinator completion, cancellation, or error. Ordinary one-batch callers keep
the default per-call cleanup behavior.

The final two-replicate comparison used 64 synthetic one-minute bars, two
workers, and two trials per stage. Median three-stage wall time was 25.619
seconds with per-stage pools and 9.371 seconds with one job-scoped pool
(63.4% lower); process starts fell from six to two per replicate. Archive loads
and normalization passes fell from 12 to 4, while worker-ready time and
compiled cold-start time also fell. Task-send dispatch and compiled warm replay
were effectively unchanged. Exact normalized evidence, result, and artifact
identities matched for all six trials in both replicates. The report records
the detailed phase timings, source file hashes, and limitations.

Focused verification passed:

- python -m pytest -p no:cacheprovider gridlab-studio/tests/test_ticket161_stage_worker_reuse.py -q — 5 passed.
- Three staged-diagnostics checks from test_ticket99_search_diagnostics.py and
  test_service_cancellation_outcome_matches_serial_and_process_paths from
  test_ticket97_terminal_cancellation_consistency.py — 4 passed.
- Ruff check with --no-cache on the changed Python files — all checks passed.

Existing Pydantic schema-field shadowing and FastAPI/Starlette deprecation
warnings remain. The synthetic lifecycle report does not qualify Search
capacity or imply profitable behavior. Fresh Search remains fail-closed pending
Ticket 163.
