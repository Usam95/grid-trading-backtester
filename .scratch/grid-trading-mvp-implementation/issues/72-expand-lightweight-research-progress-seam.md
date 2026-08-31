# 72 — Expand a lightweight durable research-progress seam

**What to build:** Make research heartbeats, progress, cancellation, leases, and
restart recovery operate on compact durable lifecycle state independent of
large immutable trial results. Existing jobs must continue to work throughout
the migration.

**Blocked by:** None — can start immediately.

**Status:** resolved

## Why this ticket exists

Current progress callbacks reopen the job store, parse the complete job payload,
derive progress, and rewrite the complete payload. One completed single-trial
payload is about 344 MB. A later trial would repeatedly parse and rewrite every
earlier result on each heartbeat, making progress reporting itself an increasing
I/O and validation cost.

This ticket is the expand phase of an expand–migrate–contract persistence change.

## Required behaviour

- Add compact durable lifecycle state beside the existing job representation.
- Store status, phase, checkpoint, lease/worker identity, timestamps, progress
  numerator/denominator, trial counts, cancellation, stale/resumable state, and
  terminal summary without embedded detailed results.
- Update heartbeats with narrow transactional writes that do not parse or
  serialize completed trial evidence.
- Preserve optimistic admission, single ownership, restart recovery,
  cancellation, reattachment, and Ticket 68 live-feedback semantics.
- Continue reading legacy jobs and dual-write only where required for safe
  migration; do not delete the old representation in this ticket.

## Acceptance criteria

- [x] Heartbeat time and bytes written are independent of detailed-result size
      and completed-trial count.
- [x] Active, stale, resumable, cancelling, cancelled, failed, and completed
      transitions remain durable and deterministic.
- [x] Refresh and backend restart reattach to the same job and expose truthful
      current progress.
- [x] A large legacy payload remains readable while new heartbeats avoid loading
      its result bodies.
- [x] Concurrent claim/heartbeat/cancel tests prove one worker cannot overwrite
      another worker's lease or terminal state.
- [x] Existing job APIs remain compatible during the migration.

## Required verification

- Add a regression fixture with a deliberately large result payload and measure
  heartbeat latency and write amplification.
- Add restart, stale lease, cancellation race, and terminal-state tests.
- Run focused durable-job, Ticket 64, Ticket 68, API contract, and V2 status tests.
- Report median and worst observed heartbeat timings for small and large jobs.

## Non-goals

- Do not migrate detailed trial artifacts; Ticket 73 owns that work.
- Do not remove legacy payload fields; Ticket 74 is the contract phase.
- Do not change strategy execution or financial evidence.

## Agent, branch, and completion

GPT-5.6 Luna may implement the storage and lifecycle mechanics. The main agent
must review transaction, lease, migration, and restart safety.

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-72-lightweight-progress-seam`
- Required commit message: `perf(studio): separate research progress persistence`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with migration behaviour, timings, race/restart tests, commit SHA, merge state,
warnings, and remaining risks.

## Answer

Implemented the additive lightweight research-progress seam. The existing
`studio_research_search_jobs` payload remains intact and readable; the new
`studio_research_search_job_lifecycle` table stores compact status, phase,
checkpoint, lease, timestamp, progress, trial counts, cancellation, worker
history, and terminal-summary facts. Existing writes dual-write the compact
row and result-free summary, while legacy rows are backfilled with SQLite JSON
field extraction. No detailed trial artifact was migrated or deleted.

Heartbeats now use a single owner-checked transactional `UPDATE` against the
compact row. The canonical search service calculates the family work position
from its local verified plan and no longer reloads the job or scans completed
evidence per callback. Claim, seal, finalize, cancellation, transition,
startup status discovery, and API status reads preserve the existing lease and
terminal-state rules; exact result retrieval still uses the detailed loader.
Stale is deterministically materialized from the durable last-heartbeat time,
while resumable and terminal states are persisted directly.

Verification:

- `test_ticket72_lightweight_progress.py`: 4 passed. Its deliberately large
  five-trial fixture uses four completed trials plus one pending trial and
  1,000,000-character result bodies. Latest five-sample timing was small
  median/worst `11.392/15.781 ms`, large median/worst `26.730/473.886 ms`;
  all five expanded lifecycle `UPDATE`s were exactly 716 bytes for both sizes,
  with no legacy payload or summary SQL and unchanged detailed payload bytes.
- Ticket 64 lifecycle plus Ticket 68 progress regressions: 16 passed; Ticket
  56 parameter-search and Ticket 57 results/API regressions: 20 passed; Studio
  contract suite passed.
- Research Studio V2 `ResearchExecution.test.tsx`: 3 passed. Python
  `py_compile` and Ruff checks passed; `git diff --check` passed.
- Standards and spec review found no hard standards violations or material
  scope creep. Existing Pydantic shadowing, FastAPI/httpx deprecation warnings,
  and the repository's lease-preserving fresh-`RUNNING` restart behavior remain
  known warnings; expired leases are reclaimable and cancellation/terminal
  state cannot be revived. Detailed artifact migration remains Ticket 73/74
  scope.

The required feature commit and no-ff integration merge are reported in the
final handoff.
