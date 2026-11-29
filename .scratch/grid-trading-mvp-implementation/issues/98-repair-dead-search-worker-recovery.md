# 98 — Repair dead search-worker recovery and failure attribution

**Type:** correctness / bounded process execution / research reliability

**System topic:** The coordinator-owned bounded process pool that executes
independent canonical research trials on the local research workstation. It
covers worker replacement, retry accounting, and durable failure attribution;
it does not alter trial economics or distribute work remotely.

**What to build:** Make a bounded process-parallel search recover deterministically
when an idle or starting worker dies, without continuing through an obsolete
worker slot, losing a pending trial, corrupting retry accounting, or blaming a
trial that was never dispatched.

**Blocked by:** None — can start immediately and independently of Ticket 97.

**Status:** resolved

## Why this ticket exists

An independent review found a concrete control-flow hazard in the dead-worker
replacement loop: replacing a slot mutates the pool's authoritative slot table,
but the current loop may continue using the obsolete local slot object. If that
old object was marked ready, the coordinator can remove a pending task and then
attempt to send it through a cleared connection. The same replacement path may
attribute an exhausted startup failure to the first pending trial even though
that trial was never assigned.

These findings are specific enough for deterministic regression tests, but they
must be reproduced on the current pipe-based Windows-spawn implementation before
the repair is selected.

## Required behaviour

- After detecting a dead worker, the coordinator either continues with the
  authoritative replacement slot or restarts the dispatch iteration; it never
  reads readiness or connection state from the retired slot.
- A pending task is removed from the queue only when dispatch to a live, ready
  worker succeeds under the pool's existing ownership rules.
- A worker that dies without an assigned task is reported as a worker-startup or
  idle-worker failure, not as a failure of an innocent pending trial.
- A worker that dies with an assigned task preserves the existing bounded retry
  and durable resumability contract.
- Replacement, readiness, retry, shutdown, and cancellation remain bounded on
  Windows `spawn`; no semaphore-backed queue transport is reintroduced.
- Completion order remains irrelevant to deterministic ordinal ordering,
  identities, ranking, and final family state.

## Acceptance criteria

- [x] A focused regression first reproduces an idle, ready worker dying while
      pending work remains and proves whether the obsolete slot is reused.
- [x] After the repair, the pending task is dispatched exactly once to a live
      replacement or remains pending for a later valid dispatch; it is never
      silently removed.
- [x] No `None` or retired connection is used after replacement, and the pool
      does not abort merely because the replaced worker had previously announced
      readiness.
- [x] Startup/idle-worker retry exhaustion produces a worker-level diagnostic
      with no fabricated trial ordinal or configuration identity.
- [x] Assigned-task crashes retain bounded retry counts, correct trial
      attribution, staging cleanup, and resumable/failure behavior.
- [x] Worker death before readiness, after readiness, during a task, after a
      result, and during cancellation is covered without timing-dependent sleeps.
- [x] One-, two-, and several-worker parity preserves trial identities, compact
      outcomes, artifact digests, ordinal-sorted results, ranking, and terminal
      family state.
- [x] The pipe transport's coordinator-loss, sentinel, startup-timeout, and
      bounded shutdown guarantees from Ticket 96 remain intact.

## Implementation constraints

- Prefer a minimal control-flow correction at the replacement seam. Do not
  redesign the process pool or add a second scheduler.
- Make task dequeue/dispatch semantics explicit enough that a failed send cannot
  lose work.
- Keep the coordinator authoritative for ordinals, claims, retries, cancellation,
  and artifact publication.
- Treat the external review as a hypothesis until the regression fails on the
  current implementation.

## Required verification

- Run the focused process-pool failure and Windows-spawn transport tests.
- Include deterministic fake/controlled worker exits at each lifecycle boundary,
  plus at least one supported real-spawn smoke test when proportionate.
- Run the directly affected durable search and artifact-staging regressions.
- Report retry counts, task disposition, worker disposition, and whether any
  staging directory remains after each fault case.

## Non-goals

- Do not change worker count admission, search budgets, search generation, or
  economic replay semantics.
- Do not add remote execution, shared-memory scheduling, work stealing, worker
  affinity, or a new multiprocessing transport.
- Do not combine this correctness repair with throughput optimization.
- Do not alter the online runtime or grant trading authority.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-98-dead-worker-recovery`
- Required commit message: `fix(research): repair dead worker recovery`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer`, mark the ticket resolved only after the red/green
fault tests and focused regressions pass, and report exact tests, real-spawn
evidence, warnings, remaining risks, commit SHA, and merge status.

## Answer

Implemented on `codex/ticket-98-dead-worker-recovery`, based on
`codex/regime-aware-research-studio-migration` at `8a89e047`.

The pre-fix controlled-worker regression reproduced the ready-idle-worker
failure: after replacement cleared the old slot's connection, dispatch continued
through that stale slot and raised `AttributeError` on `.send`. The same red run
showed startup retry exhaustion attributed to pending ordinal 0 and assigned
worker failure missing its configuration identity. The injected `EOFError`
dispatch case also exercises the old dequeue-before-send path that did not
requeue on end-of-pipe.

The repair iterates the authoritative slot table by index and restarts that
dispatch iteration after replacement or startup timeout. Dispatch now peeks at
the pending task and removes it only after a successful pipe send; `EOFError`
and `OSError` both follow bounded replacement/retry. Startup and idle worker
exhaustion reports a worker-level error with `ordinal=None` and no configuration
identity. Assigned-task failures retain the task ordinal and configuration
identity and continue to remove partial trial staging before retry or exhaustion.
The Windows pipe transport, coordinator claims and publication, cancellation,
and worker-count policy were left intact.

Focused verification passed:

- `pytest gridlab-studio/tests/test_ticket98_dead_worker_recovery.py -q` — 7
  deterministic controlled-worker and durable-attribution cases passed.
- `pytest gridlab-studio/tests/test_ticket76_parallel_search.py -q` — process
  pool ordering/parity, staging cleanup, and Windows-spawn checks passed. Its
  real canonical smoke ran 3 trials with 1, 2, and 4 spawned workers; identities,
  compact outcomes, ordinal ordering, and immutable artifact digests matched.
- Ticket 81 transport selection — 7 passed, covering queued result vs sentinel,
  cancellation ordering, startup retry, partial-start cleanup, coordinator pipe
  loss, and bounded shutdown.
- Ticket 64 durable lifecycle selection — 3 passed for restart/resume,
  cancellation-safe stale claims, and duplicate claim/checkpoint behavior.
- Ticket 78 family/ranking selection — 2 passed; Ticket 97 serial/process
  cancellation final-state parity — 1 passed.
- Ruff lint and `git diff --check` passed.

Fault disposition: idle-ready death replaces the worker once, dispatches the
pending task once, and leaves no staging; failed `EOFError` dispatch is rejected
by the old worker and accepted once by its replacement, with no staging;
startup exhaustion uses the initial worker plus one bounded replacement,
attributes no trial/configuration, and leaves the durable job `RESUMABLE` with no
trial error (the claimed trial remains `RUNNING` for restart recovery); an
assigned-task death retries once, removes its partial staging, and completes on
the replacement; assigned-task exhaustion performs no retry, removes partial
staging, and retains the true ordinal/configuration; cancellation sends the
cancel message, does not replace the dying worker, admits no second task, and
leaves one pending trial with zero active workers. The queued-result/sentinel
race returns the result before retiring the dead process.

One additional pre-existing real staged-search test,
`test_bounded_real_engine_staged_family_reports_evidence_and_reuse`, stops before
worker startup because its reviewed plan is rejected by the current
workstation/source capacity identity. This ticket does not bypass that admission
gate. Ruff's formatter check also reports pre-existing formatting drift in
unmodified parts of `research_search_parallel.py` and
`test_ticket76_parallel_search.py`; those sections were not reformatted to keep
the diff scoped. Existing Pydantic schema-shadow, FastAPI/httpx deprecation, and
fixture timezone warnings remain.

No throughput/scheduling optimization or Ticket 99 diagnostics were included.
The feature commit SHA and merge status are reported in the implementation
handoff.
