# 97 — Preserve terminal search cancellation consistency

**Type:** correctness / durable research lifecycle / operator-studio

**System topic:** The backend-owned lifecycle of a durable staged parameter-search
job when cancellation races with in-flight trial sealing and coordinator stage
advancement. This is research-workstation orchestration, not strategy economics,
candidate promotion, or online trading authority.

**What to build:** Ensure that a durable parameter-search job reaches one coherent,
immutable `CANCELLED` outcome even when cancellation arrives while trials are
running, results are being sealed, or the staged coordinator is advancing from
broad exploration through local refinement and finalist replay.

**Blocked by:** None — can start immediately.

**Status:** resolved

## Why this ticket exists

An independent review of the Ticket 95 cancellation-polling optimization found
that the store correctly rejects `CANCELLING`/`CANCELLED -> RUNNING` transitions,
so the originally suspected job resurrection is not the defect. It identified
two narrower failure scenarios that must be reproduced against the current
checkout before implementation:

1. sealing an in-flight trial while the job is `CANCELLING` may terminalize the
   job without closing its other unfinished trials; and
2. compatibility full-job saves with the same terminal status may overwrite a
   cancelled job's phase, checkpoint, stage, terminal summary, or trial plan.

If reproduced, either scenario violates the durable-job contract: terminal state
must agree with the trial ledger and must not be rewritten by a stale coordinator.
The 250 ms cancellation-status polling interval may widen the race window, but it
is not the root cause and must not be removed merely to hide an inconsistent store
transition.

## Required behaviour

- A transition to `CANCELLED` atomically closes every unfinished `PENDING` or
  `RUNNING` trial under the existing cancellation rules while preserving already
  sealed completed or failed trial evidence.
- Once a job is terminal, stale or compatibility full-job saves cannot change its
  phase, checkpoint, staged-search position, terminal summary, owner, or trial
  ledger.
- A cancellation observed during broad exploration, local refinement, or
  finalist replay cannot create later-stage trials or leave work claimable after
  the job is terminal.
- Worker lease loss immediately after cancellation remains fail-closed and cannot
  prevent terminal cleanup.
- Missing jobs and store-read errors retain the existing fail-closed polling
  semantics.
- Restart and reattachment expose the same durable terminal identity and complete
  cancellation state; the browser remains a renderer and does not repair jobs.

## Acceptance criteria

- [x] A focused regression first demonstrates whether sealing a completed or
      failed trial while its job is `CANCELLING` can leave any other trial
      `PENDING` or `RUNNING`.
- [x] A focused regression first demonstrates whether a same-status full-job save
      can mutate an already `CANCELLED` job's terminal lifecycle or trial facts.
- [x] After the repair, every terminal cancelled job has no unfinished trials,
      including cancellation during each staged-search phase.
- [x] Already sealed artifacts, compact outcomes, trial identities, and immutable
      evidence remain unchanged when the remaining trials are cancelled.
- [x] Terminal lifecycle facts are immutable without breaking legitimate cache,
      migration, compatibility, result-retrieval, or historical-job callers.
- [x] Cancellation racing with trial completion, trial failure, progress
      heartbeat, stage advancement, and coordinator lease loss is covered by
      deterministic store/service tests.
- [x] Restart recovery, reattachment, staging cleanup, one-heavy-job admission,
      and the existing 250 ms cancellation polling bound remain correct.
- [x] Serial and process-parallel execution retain identical cancellation outcome
      semantics; no financial result, evidence identity, ranking rule, or search
      admission boundary changes.

## Implementation constraints

- Inspect every full-job-save caller before making terminal rows globally
  immutable. Prefer the narrowest store-owned invariant that is compatible with
  persisted legacy jobs.
- Keep cancellation finalization in the existing durable store boundary; do not
  create a second lifecycle store or browser-side repair path.
- Do not accept a service-only status check as sufficient if a concurrent writer
  can still violate the invariant after that check.
- Treat the external review as a reproducible hypothesis, not as proof. If either
  proposed scenario does not fail on the current checkout, record why and do not
  manufacture a code change for it.

## Required verification

- Run the focused durable lifecycle and staged-search cancellation modules.
- Include deterministic cancellation races for completed and failed in-flight
  trials, terminal full-job saves, stage advancement, lease loss, and restart.
- Run the directly affected artifact/reuse compatibility tests if the store write
  boundary changes.
- Use the situation-aware verifier only if its selected profile is proportionate;
  the historical complete gate is not required by this ticket.

## Non-goals

- Do not change parameter generation, canonical replay, evidence construction,
  ranking, candidate eligibility, or economic calculations.
- Do not redesign cancellation around a new event bus or cross-process primitive.
- Do not optimize SQLite reads or writes in this ticket.
- Do not add Paper, Testnet, live, or online-runtime authority.

## Agent, branch, commit, and completion

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-97-terminal-cancellation-consistency`
- Required commit message: `fix(research): preserve terminal cancellation consistency`

Use only `usam.sersultanov@gmail.com` for author and committer identity. Append an
evidence-backed `## Answer`, mark the ticket resolved only after the red/green
tests and focused regressions pass, and report exact tests, warnings, remaining
risks, commit SHA, and merge status.

## Answer

Implemented terminal cancellation consistency in the durable search store.
Sealing a completed or failed trial while a job is `CANCELLING` now seals that
trial and cancels every other unfinished trial in the same transaction. Stale
full-job snapshots cannot advance a `CANCELLING` job or rewrite a terminal job;
the existing embedded-to-artifact migration remains allowed only for an
otherwise identical snapshot. Startup recovery also repairs legacy `CANCELLED`
jobs with unfinished trials. The app's legacy cancellation callers now use the
store finalizer directly.

The focused regressions first reproduced both reported hypotheses. The initial
red run showed all three expected direct failures (the completed/failed seal
variants and the same-status full save); after adding stage and restart cases,
the full pre-fix module had 7 failures and 1 pass. The final Ticket 97 module
has 10 passing tests, covering those races, each staged phase, heartbeat,
coordinator lease loss, restart repair, artifact and trial identity preservation,
and matching serial/process-coordinator cancellation snapshots. The process
parity test uses a deterministic pool double; Ticket 76's actual process-pool
cancellation test also passes.

Focused verification passed:

- `gridlab-studio/tests/test_ticket97_terminal_cancellation_consistency.py` —
  10 passed.
- `gridlab-studio/tests/test_ticket64_research_job_lifecycle.py::test_cancellation_during_trial_seals_attempt_then_cancels_family` — 1 passed.
- `gridlab-studio/tests/test_ticket76_parallel_search.py::test_cancellation_stops_admission_and_reports_no_active_workers` — 1 passed.
- `gridlab-studio/tests/test_ticket95_search_phase_diagnostics.py::test_cancellation_status_poll_is_bounded_and_keeps_cancel_visible` — 1 passed.
- Ruff on `app.py`, `studio_runs.py`, and the Ticket 97 test — passed.

The broader lifecycle/artifact/reuse/staged compatibility run exposed failures
already present on the required integration base. The two Ticket 64 service
failures were rerun on that clean base and reproduce the same reviewed-plan
identity error. The Ticket 73 artifact round-trip failure was also reproduced
on the clean base: `research_results.py:1194` references an unimported
`_compact_mapping`. The integration branch does not contain the user's separate
uncommitted import fix, which was preserved outside this feature worktree and
not included in this ticket. Caller inspection confirms whole-search cache hits
save a new job ID, result migration uses the store migration boundary, and
result retrieval remains read-only. These baseline failures prevent a clean
compatibility-suite result; no Ticket 97 change caused them.

The 250 ms cancellation poll and process-pool admission behavior remain intact.
No economic calculation, evidence identity, ranking, or search admission rule
changed. `tools/verify.py` and the complete baseline gate were not run because
the focused backend checks were proportionate to this change. No merge has been
performed. Ticket 98 remains the next unblocked ticket and was not started.
