# 72 — Expand a lightweight durable research-progress seam

**What to build:** Make research heartbeats, progress, cancellation, leases, and
restart recovery operate on compact durable lifecycle state independent of
large immutable trial results. Existing jobs must continue to work throughout
the migration.

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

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

- [ ] Heartbeat time and bytes written are independent of detailed-result size
      and completed-trial count.
- [ ] Active, stale, resumable, cancelling, cancelled, failed, and completed
      transitions remain durable and deterministic.
- [ ] Refresh and backend restart reattach to the same job and expose truthful
      current progress.
- [ ] A large legacy payload remains readable while new heartbeats avoid loading
      its result bodies.
- [ ] Concurrent claim/heartbeat/cancel tests prove one worker cannot overwrite
      another worker's lease or terminal state.
- [ ] Existing job APIs remain compatible during the migration.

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
