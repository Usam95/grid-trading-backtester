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

## Ticket 59 candidate Results browser scenario

The dedicated `frontend-research-v2/playwright.ticket59.config.ts` starts a real
Studio API and Vite server against the smoke run's isolated SQLite database and
copied pre-holdout archive. It does not run the shared browser global setup or
write to `gridlab-studio/.studio`. The browser test reopens the smoke project,
submits and polls a two-trial canonical Search job, loads an exact sealed
candidate, exercises its candidate-evidence route, and presents comparison
compatibility or explicit exclusions. If the bound symbol lacks the declared
Ticket 17 calendar coverage, the expected result is a visible refusal rather
than a robustness job.

Run the smoke profile first, keeping its report directory:

```powershell
$repo = (Resolve-Path .).Path
$report = Join-Path $env:TEMP ("ticket59-smoke-" + [guid]::NewGuid().ToString("N"))
& "$repo\.venv\Scripts\python.exe" "$repo\tools\verify_research_e2e.py" `
  --profile smoke --report-dir $report
```

Then run the isolated browser test with that report's database and archive:

```powershell
$env:TICKET59_DATABASE = Join-Path $report "studio.sqlite3"
$env:TICKET59_ARCHIVE = Join-Path $report "archive"
$env:TICKET59_PYTHON = Join-Path $repo ".venv\Scripts\python.exe"
$env:TICKET59_PNPM = Join-Path $repo ".tools\pnpm-portable.cmd"
$env:Path = (Join-Path $repo ".tools\node-v24.14.0-win-x64") + ";" +
  (Join-Path $repo ".venv\Scripts") + ";" + $env:Path
Set-Location (Join-Path $repo "gridlab-studio\frontend-research-v2")
& $env:TICKET59_PNPM exec playwright test --config playwright.ticket59.config.ts
```

## Bounded Search capacity refresh

Before running a bounded Search profile, requalify if any file in the declared
Search implementation identity closure, `uv.lock`, or the measured
workstation/workload identity has changed since the current capacity report.
The source boundary is defined by
`backend.research_capacity._CAPACITY_IMPLEMENTATION_SOURCE_PATHS`; a change to
any scoped file invalidates its whole-file identity, including an unrelated hunk
in a mixed module such as `app.py` or `schemas.py`. Run the established
qualification from a clean committed source tree:

```powershell
.\.venv\Scripts\python.exe tools\qualify_ticket92.py
```

The current qualification envelope covers at most 32 requested candidates and
32 projected canonical replays, including stage expansion, with up to 129,600
bars and eight finalists. The workload version invalidates older measurements.
If the exact-input predecessor report is unavailable, run
`tools/benchmark_ticket79.py` first to measure the current 32-candidate family.
Use the backend's resulting capacity status to decide whether to run Ticket 59.

When running the complete gate from an integration worktree, set
`GRIDLAB_TEST_PRODUCTION_ARCHIVE` to the verified archive for Python's
archive-backed contract tests. Set `TICKET59_ARCHIVE` and `TICKET59_DATABASE`
for the mandatory browser run. Use an isolated browser database. The Python
archive override applies only to the modules that explicitly request it.

The requalification refreshes
`analysis-reports/research-capacity-qualification.{json,md}`. Documentation,
frontend-only, test-only, or report-only edits do not change the declared Search
source identity by themselves. Never bypass stale-capacity rejection or interpret
a bounded capacity result as profitability, candidate eligibility, or trading
authority.

`qualify_ticket92.py` reuses Ticket 79's historical raw replay and trial-family
measurements, and reruns the bounded 32-trial production-path probe. If the
workstation identity changes, that refresh alone does not remeasure the
historical workloads: the generated calibration can say `BOUNDED` while
`load_capacity_calibration` correctly returns `ENVIRONMENT_SPECIFIC` and Search
remains blocked. Refresh the raw Ticket 79 measurements on the new workstation
before treating the Ticket 92 result as current. Do not edit the recorded
workstation identity or override backend admission.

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
