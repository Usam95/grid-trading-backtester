# 84 — Enforce one heavy research job across Studio

**Type:** implementation / performance / operator-studio
**Priority:** P1
**Status:** resolved
**Blocked by:** 64 — Repair durable research-job lifecycle; 76 — Run bounded process-parallel research search; 81 — Qualify capacity and Studio operational readiness. All are resolved on `codex/regime-aware-research-studio-migration`.
**Blocks:** None.

## Why this ticket exists

The accepted durable-job architecture permits at most one heavy local research
job at a time. `analysis/operator-workflows-and-ui-spec.md` Decision 5 states
that other heavy jobs remain queued to preserve workstation responsiveness. The
startup hook in `gridlab-studio/backend/app.py` instead enumerated every
unfinished research, Experiments, archive, panel, GridLab, benchmark, and search
job and started a daemon thread for each. Creation routes likewise started
family-specific threads immediately. Per-job claims and the bounded search
process pool prevented duplicate ownership within a job, but there was no shared
capacity lease across job families.

## Current behavior

After restart, several heavy jobs from different families could execute
simultaneously. A new benchmark, panel, archive, or staged search could also
overlap an already-running heavy job. Each family reported its own valid
lifecycle, yet their combined CPU, memory, SQLite, and archive pressure could
exceed the capacity qualification measured for a single workload and distort
ETAs or heartbeats.

## Required behavior

Add one durable, backend-owned capacity admission seam on the existing
`SqliteStudioRunStore`. Classify job families/work units as heavy or explicitly
qualified small work. At most one heavy job owns the workstation lease; other
eligible work stays truthfully `QUEUED`. Startup recovery must reconstruct the
queue deterministically, honor cancellation, and never auto-resume incompatible
work. Lease loss or process exit must produce a recoverable/interrupted state and
allow the next job only after the durable boundary is safe.

## Scope

- Shared heavy-job classification, durable lease, and deterministic queue order.
- Startup recovery and all existing heavy job launch sites.
- Status fields needed to explain queue position and blocking workload.
- Focused multi-family admission, cancellation, crash, and starvation tests.

## Non-goals

- Do not add Redis, Celery, a distributed scheduler, or a second job store.
- Do not change per-search worker counts, financial semantics, evidence gates, or
  online runtime capacity.
- Do not claim that one-heavy-job admission qualifies full canonical throughput.

## Acceptance criteria

- [x] Concurrent submissions from two different heavy job families result in one
  durable owner and one queued job; both identities and submission order persist.
- [x] Restart with several unfinished heavy jobs starts at most one executor and
  deterministically retains the rest without duplicate claims.
- [x] Completion, cancellation, failure, or a safely classified interruption
  releases capacity exactly once and admits the next eligible job.
- [x] A cancellation request for a queued job prevents it from ever executing.
- [x] Status exposes backend-owned queue/capacity facts without loading detailed
  result payloads or inventing progress.
- [x] Explicitly qualified small work may overlap only through a declared,
  measured policy; otherwise it queues fail-closed.
- [x] Focused tests cover cross-family races, service restart, stale ownership,
  cancellation, and bounded SQLite contention.

## Verification plan

Use injected short workers for a two-to-four-job cross-family matrix and one
real SQLite restart boundary. Record maximum concurrent heavy executors as one.
Run only affected lifecycle tests and a bounded 16–32 trial search if needed.
Do not run broad production archive downloads, the historical Ticket 69–81
matrix, or a full 10,000-trial canonical replay.

## Risks and dependencies

Queue admission touches several compatibility job families, so preserve their
existing lifecycle vocabulary and artifact stores. Schema evolution must be
additive and restart-safe. Capacity measurements remain workstation-specific;
this ticket establishes isolation rather than a throughput claim.

## Answer

Implemented on isolated branch `codex/ticket-84-heavy-job-admission`, based on
`codex/regime-aware-research-studio-migration` with Tickets 80 and 81, then
merged Tickets 82 and 83 into base at integration commit
`cc842dab233b0d92e7e86e1b8b75c432f87ef695`.

Job-family classification is explicit and fail-closed. These seven existing
Studio families are all `HEAVY`: `research`, `research_search`, `benchmarks`,
`experiments`, `panel_robustness`, `archive_sync`, and `gridlab_runs`. No small
work policy was invented; an unclassified family is rejected rather than
overlapping the lease.

The existing `SqliteStudioRunStore` now owns one additive durable admission
table, a unique running-owner boundary, lease heartbeat/expiry, deterministic
admission sequence, queue position, blocking job identity, startup recovery,
queued cancellation, stale-owner interruption/requeue, and token-guarded
exactly-once release. All seven creation/startup paths dispatch through that
boundary. Queued cancellation is finalized without entering a heavy executor.

Race and restart results:

- Cross-family concurrent claims produced exactly one durable `RUNNING` owner;
  the other job remained queued with persisted family, job id, and admission
  sequence.
- Restart converted the owner to `INTERRUPTED`, retained deterministic queue
  order, and allowed only the recovered first job to claim.
- Expired ownership was requeued before the next family and the recovered owner
  then admitted the next job.
- Queued cancellation remained `CANCELLED`, was never claimable, and did not
  execute a worker. Wrong-token and duplicate releases were no-ops.
- Injected short workers spanning four different families observed maximum
  concurrent heavy executors of exactly **1**.

Exact verification:

- `C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket84_heavy_job_admission.py gridlab-studio/tests/test_ticket64_research_job_lifecycle.py gridlab-studio/tests/test_ticket41_experiments_jobs.py -q` — passed.
- Ruff check for the changed backend and Ticket 84 test — passed.
- Python `compileall` for the changed backend and Ticket 84 test — passed.
- Both checked-in Studio OpenAPI documents and both generated TypeScript
  contract files were regenerated from the backend schema.
- `git diff --check` — passed.

Warnings: focused tests retain existing Pydantic field-shadowing,
FastAPI/Starlette/httpx deprecation, and the PowerShell profile's missing
Anaconda executable warning. The first sandboxed pytest attempt could not read
the Windows temp directory; the same focused command passed with the required
test access. No archive downloads, historical Ticket 69–81 matrix, full
canonical capacity trial, or 10,000-trial replay was run.

Changed files:

- `gridlab-studio/backend/app.py`
- `gridlab-studio/backend/schemas.py`
- `gridlab-studio/backend/studio_runs.py`
- `gridlab-studio/frontend-research-v2/openapi.json`
- `gridlab-studio/frontend-research-v2/src/api/schema.d.ts`
- `gridlab-studio/frontend-typed/openapi.json`
- `gridlab-studio/frontend-typed/src/api/schema.d.ts`
- `gridlab-studio/tests/test_ticket84_heavy_job_admission.py`
- `.scratch/grid-trading-mvp-implementation/issues/84-enforce-one-heavy-research-job-across-studio.md`

Branch: `codex/ticket-84-heavy-job-admission`

Feature commit SHA: `3a99f7fe01b9cd39a25b7596f18a317ed60dee12`

The feature branch is not merged and is ready for integration.
