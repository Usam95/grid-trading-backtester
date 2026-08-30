# 68 — Surface live research progress and runtime estimates

**What to build:** Give the operator truthful, backend-owned feedback while a
durable research job is executing a long canonical replay, including the
current phase, elapsed time, heartbeat freshness, completed work, and a
carefully qualified runtime estimate. The Research Studio V2 status surface
must explain whether a job is active, slow but alive, stale, resumable, or
terminal without fabricating progress or changing research evidence.

**Blocked by:** 56 — Configure and execute durable parameter search (resolved);
64 — Repair durable research-job lifecycle and reviewed-plan execution
(resolved).

**Status:** resolved

- [x] The durable research job records and exposes periodic activity updates
  during canonical replay, including a phase/checkpoint, last-activity time,
  elapsed time, and a bounded processed-work/total-work measure where the
  engine can provide one; updates do not create a second job store or mutate
  immutable research inputs/evidence.
- [x] Selected-configuration and parameter-search jobs retain truthful planned,
  attempted, completed, failed, invalid, and duplicate trial counts while
  reporting in-flight work separately from sealed trial evidence.
- [x] Runtime estimates are derived from the admitted range/work size and
  observed execution rate or a clearly identified calibrated baseline; the
  system displays `estimating` or an explicitly approximate estimate when
  evidence is insufficient and never presents a fixed ten-second promise for a
  long replay.
- [x] Research Studio V2 shows `running for`, current phase, last activity,
  processed work where available, and estimated remaining time where justified;
  it distinguishes an active/slow worker from a stale or resumable job and
  preserves the existing cancel and reattach behavior.
- [x] Refresh and browser reattachment restore the same job status and timing
  facts, and a terminal transition replaces the live status with the sealed
  outcome and final elapsed time.
- [x] Regression tests cover a long single-trial replay whose progress remains
  at the trial-start boundary, prove heartbeat/progress updates and honest
  count semantics, and verify the browser renders elapsed/phase/stale/ETA
  states without calculating financial metrics.

## Evidence motivating this ticket

The live selected-configuration job for the SOLEUR project replayed about
92,160 one-minute bars. It remained `RUNNING` at `10%`, checkpoint
`trial-0-started`, with no durable update for more than 15 minutes while the
worker continued consuming CPU. The persisted preview reported an estimated
runtime of 10 seconds. The current status row does not show elapsed time,
phase, heartbeat freshness, or processed work, so the operator cannot
distinguish normal long execution from a stalled worker.

**Non-goals:** Do not change strategy semantics, canonical accounting,
candidate ranking, promotion gates, or result identities. Do not make the
browser infer financial progress or invent an ETA from wall-clock time alone.

## Answer

Implemented on branch `codex/ticket-68-live-research-progress`.

- The durable job contract now persists phase/checkpoint, last activity,
  elapsed time, bounded replay work, rate, ETA, and activity state. Heartbeats
  renew the existing lease and preserve truthful trial counters without adding
  another job store or changing immutable research evidence.
- Canonical replay reports bounded progress at bar checkpoints. Runtime
  planning is range-scaled and explicitly labeled as a conservative baseline;
  the UI reports `estimating`, active, slow-but-alive, stale, resumable, and
  terminal states while retaining cancel/reattach behavior.
- Research Studio V2 renders phase, running/elapsed time, last activity,
  replay work, and qualified ETA. The browser does not calculate financial
  metrics.
- Added backend, engine, service, and V2 regression coverage for long replay
  progress, heartbeat/lease behavior, honest count semantics, estimate states,
  and UI activity states.

Verification:

- Focused Python tests for Ticket 68, lifecycle, and engine: passed.
- Ticket 68 backend tests: 5 passed.
- Research Studio V2 unit tests: 50 passed; typecheck and production build
  passed.
- `frontend-typed` typecheck and changed-file Ruff checks passed.
- The isolated browser run had 3/8 passing and 5 baseline failures caused by
  the uninitialized synchronized production archive fixture (including the
  existing stale-revision alert strictness); no Ticket 68-specific browser
  failure was identified.
- Selected mypy still reports eight pre-existing errors in unrelated legacy
  locations; no new Ticket 68 callback error remains.

## Answer — 2026-08-31 status-response repair

The live follow-up exposed a response-size defect at the same lifecycle seam:
the durable job list and create/cancel responses serialized each completed
trial's full immutable replay evidence. The affected SOLEUR run was roughly
344 MB, so the browser could fail with `Unexpected end of JSON input` and show
no prior runs even though the jobs had been accepted and completed.

Status responses now omit only the embedded trial `result` payload. The durable
SQLite record and exact Ticket 57 Results endpoints still retain and retrieve
the full immutable evidence by job and trial identity. Empty successful JSON
responses in the V2 client also produce an actionable reattach message instead
of leaking a raw parser exception.

Verification: the focused Ticket 57 and Ticket 68 backend suites passed; V2
unit tests passed 66/66; V2 typecheck, production build, and Ruff passed.

The follow-up also adds a separate lightweight search-job summary table and
indexed status-only restart decisions. Existing legacy rows are backfilled
once; subsequent startup and status-list requests do not deserialize the
multi-hundred-megabyte evidence blobs. Full job loading remains reserved for
execution and exact result retrieval.

## Answer — 2026-08-31 project-load repair

The live Studio diagnosis found a second performance failure at the same
boundary. `SqliteStudioRunStore` rebuilt and committed the full idempotent
schema on every request. When a Results catalogue rebuild was also in flight,
project navigation waited on SQLite and could return `database is locked`.
The catalogue cache was additionally invalidated by unrelated project edits,
which needlessly triggered that expensive rebuild.

Store construction now uses a read-only schema marker after bootstrap and a
bounded SQLite busy timeout. Results cache tokens now depend only on search and
benchmark result rows; cached responses refresh the displayed project revision
without rebuilding immutable evidence.

Live verification against the preserved project database: project load 200 in
about 20 ms, research jobs 200 in about 30 ms, and Results catalogue 200 in
about 40 ms. No project, job, or evidence data was deleted.
