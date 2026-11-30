# Research E2E validation

`tools/verify_research_e2e.py` runs isolated, validation-only checks against the
Research Studio API, SQLite job store, canonical GridLab engine, and existing
recovery/admission contracts. It does not create a second strategy execution
path. It always sets `qualification=VALIDATION_ONLY`,
`real_candidate_admission_allowed=false`, and
`production_holdout_consumed=false`.

Research workspace terms follow the [Operator Studio glossary](../domain/operator-studio/CONTEXT.md),
and canonical execution terms follow the [Trading Engine glossary](../domain/trading-engine/CONTEXT.md).

## Commands

Run from the repository root with the project virtual environment:

```powershell
.\.venv\Scripts\python.exe tools\verify_research_e2e.py --profile smoke
.\.venv\Scripts\python.exe tools\verify_research_e2e.py --profile integration
.\.venv\Scripts\python.exe tools\verify_research_e2e.py --profile recovery
```

The smoke and integration profiles need one local, verified SOLEUR monthly
partition from before the locked holdout start (`2025-07-01`). The runner checks
the standard local archive locations and accepts an explicit archive root when
needed:

```powershell
.\.venv\Scripts\python.exe tools\verify_research_e2e.py `
  --profile smoke `
  --source-archive gridlab-studio\.studio\production-archive
```

The source archive is read-only. The runner selects the first checksum-verified,
active `monthly_archive` SOLEUR partition whose manifest ends on or before
`2025-07-01`, copies only that partition into a run-local archive, and asks the
backend to resolve and bind it. It does not open a holdout partition. If no
eligible partition is available, the report marks dataset resolution `BLOCKED`
and the command exits nonzero. No database or project preparation is required;
each invocation creates a separate SQLite store and report directory.

## Profiles and bounds

- `smoke` has a 55-second process-tree timeout. It creates/reopens a project,
  resolves and binds data, saves an effective configuration, checks a durable
  benchmark, and previews a one-configuration search. If the production search
  capacity gate admits it, the profile runs the durable search and reads its
  immutable artifact. If that gate blocks it, the runner records the block and
  separately exercises one durable canonical GridLab run; this fallback does
  not count as a search trial or a Ticket 56 artifact.
- `integration` has a 285-second process-tree timeout. It requests a small
  two-configuration search, runs the same actual API path as smoke, then invokes
  bounded Ticket 76, 101–103, 18, and 20 contract tests for process workers,
  identity/gates, candidate handoff, atomic holdout, and package lifecycle. The
  latter are isolated contract controls; they do not consume production
  holdout data or create an admitted Studio candidate.
- `recovery` is independently executable with a 1,200-second profile bound and
  five recovery suites, each with a 300-second timeout. It preserves one log
  per suite and terminates the child process tree on timeout.

Any required stage recorded `FAILED`, `BLOCKED`, or `NOT_IMPLEMENTED` makes the
profile exit nonzero. `NOT_APPLICABLE` is reserved for stages the profile does
not attempt, such as candidate promotion in the one-run smoke. A reported block
is an assessment result, not a reason to bypass the corresponding backend gate.

## Reports and timing

Reports are written under `.artifacts/research-e2e/<profile>-<run-id>/` as
`report.md`, `report.json`, and `worker.log`; integration and recovery also
write focused test logs. Failed reports are preserved. The report binds the
source commit, clean/dirty worktree state and content identity, dependency-lock
identity, dataset/range/configuration/execution identities, stage timings,
search trial counts, CPU time, working set, free disk, and run-local storage.
An explicit `--report-dir` must be new or empty; the runner refuses to replace
an earlier report directory.

`total_wall_seconds` includes process startup and shutdown. `worker_wall_seconds`
starts after Python launches the child. `cold_start_seconds` is measured from
child process launch through Studio API startup. `cold_canonical_execution_seconds`
is the first durable execution job's wall time, including job startup and status
polling. This runner does not submit a second same-worker replay, so
`warm_canonical_execution_seconds` is intentionally null; process-parallel
contract-suite wall time is reported separately and is not labeled as warm
engine throughput.

## Current readiness limits

The capacity boundary can reject the search preview when its qualification
evidence is stale for the current source/workstation identity. In that case the
report preserves the exact rejection, marks search submission and immutable
search artifacts `BLOCKED`, and records a separate successful canonical
GridLab run only if the independent run service completes it. Candidate
walk-forward and five-symbol panel evidence remain unavailable when the local
archive provides only one monthly SOLEUR partition. Candidate handoff,
project-scoped holdout consumption, and package APIs remain explicit blockers;
the runner does not implement or simulate those missing routes.

This CLI exercises the backend and existing contract tests. It does not modify
the frontend or replace the separate browser workflow verification.
