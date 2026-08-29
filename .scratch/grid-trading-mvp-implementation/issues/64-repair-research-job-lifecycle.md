# 64 — Repair durable research-job lifecycle and reviewed-plan execution

**What to build:** Make both Ticket 56 execution modes honor one durable,
project-scoped lifecycle and execute exactly the immutable plan the operator
reviewed. Cancellation, restart, progress, attempted-trial accounting, browser
refresh, and reattachment must remain truthful at every checkpoint.

**Blocked by:** 56 — Configure and execute durable parameter search.

**Status:** resolved

## Why this ticket exists

The current implementation passes its contract tests but has four lifecycle
defects: a persisted `CANCELLING` job can be changed back to `RUNNING`; a
cancellation arriving during an engine call can be overwritten when the trial
is sealed; every planned trial can be reported as attempted after only one ran;
and the browser polling interval can retain the initial empty job list. The
frontend also allows parameters to change after preview while leaving **Start
research run** enabled, so the request submitted can differ from the plan the
operator reviewed.

These are evidence-integrity defects. Do not treat them as cosmetic UI work.

## Required behaviour

- Prefactor the research-search orchestration into a bounded application service
  with one shared transition/claim policy, leaving HTTP routes thin. Do this as
  part of the ticket rather than adding more lifecycle branches to the existing
  route module.
- Define and enforce one explicit durable state-transition policy for queued,
  running, cancelling, cancelled, resumable, failed, completed, and cached
  research jobs.
- A `CANCELLING` or `CANCELLED` job must never transition back to `RUNNING` on
  restart or resume.
- Cancellation is cooperative at the engine boundary. If cancellation arrives
  during a synchronous trial, preserve the completed or failed trial attempt,
  seal the family as cancelled before starting another trial, and keep
  `winner_eligible = false`.
- Repeated cancellation requests are idempotent. Cancelling a terminal job does
  not rewrite its evidence or create another execution.
- Distinguish planned, attempted, completed, failed, invalid, and duplicate
  trials. A trial becomes attempted only when it actually enters execution.
  Pending family members must not inflate attempted or multiple-testing counts.
- Restart resumes only unfinished eligible work, preserves sealed trials, and
  cannot execute an already completed trial twice.
- Claim/resume must be atomic enough that two backend workers or startup hooks
  cannot execute the same job or trial concurrently.
- The backend preview returns or binds an immutable reviewed-plan identity. Job
  creation must prove that the submitted request matches the reviewed plan.
  Optimistic project revision remains an admission check, not an economic
  input.
- Any change to execution mode, domains, range values, scale, resolution,
  mapping, budget, or seed invalidates the browser's prior preview and disables
  Start until a new valid preview is returned.
- The browser polls after initial loading and after a new job is started while
  any job is non-terminal. It performs a final refresh on terminal transition
  and reconnects to the same backend job after browser refresh.
- Keep both execution modes on the existing durable backend path. Do not add a
  browser-owned runner or a second job store.

## Acceptance criteria

- [x] A queued cancellation produces `CANCELLED` without executing a trial.
- [x] Cancellation during a trial never starts the next trial, preserves the
      attempted trial honestly, and leaves the family ineligible for a winner.
- [x] Restarting a `CANCELLING` job cannot revive it as `RUNNING`.
- [x] Restart preserves completed trial checkpoints and never executes them a
      second time.
- [x] Concurrent worker/startup claims allow exactly one executor for a job and
      trial.
- [x] Attempted, completed, failed, invalid, duplicate, and planned counts are
      separately correct for complete, partial, cancelled, and resumed jobs.
- [x] Editing any reviewed execution input invalidates the preview and disables
      Start.
- [x] Job creation rejects a stale or mismatched reviewed-plan identity without
      starting background work.
- [x] The V2 UI automatically updates progress and terminal state after start
      and after a browser refresh.
- [x] Focused backend and frontend regression tests fail on the old behavior and
      pass after the repair.

## Required verification

- Run focused lifecycle tests covering cancellation before execution, during
  execution, restart from every non-terminal state, idempotent cancellation,
  and preservation of completed checkpoints.
- Run focused accounting tests for partial families containing pending,
  completed, failed, invalid, and duplicate trials.
- Run affected V2 component tests proving preview invalidation and polling with
  fake timers.
- Run one bounded real-backend selected-configuration job and one two-trial
  parameter-search job. Record job IDs, transitions, counts, and whether the
  evidence is real, reduced-scale, or fixture-backed.
- Do not claim complete baseline verification unless the complete gate was
  actually requested and run.

## Non-goals

- Do not change benchmark economics or parameter-domain semantics; Tickets 65
  and 66 own those changes.
- Do not implement Results ranking, candidate promotion, or live trading.
- Do not delete persisted jobs or archive data to simplify recovery tests.

## Agent, Git identity, branch, commit, and merge

The implementation worker may use a cheaper capable model such as GPT-5.6 Luna.
The main agent remains responsible for lifecycle semantics, reviewing the full
diff, focused verification, and integration acceptance.

For every Git operation in this workspace, use only
`usam.sersultanov@gmail.com`. Before committing, run `git var
GIT_AUTHOR_IDENT` and `git var GIT_COMMITTER_IDENT` and verify that both contain
that exact email. Never use a corporate address and never bypass the identity
hook.

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-64-research-job-lifecycle`
- Required commit message: `fix(research): repair durable job lifecycle`

Create the feature branch from the current integration branch after confirming
that unrelated working-tree changes are preserved. Implement and commit only
Ticket 64. The main agent reviews the diff and focused evidence before merging
with `--no-ff` into the integration branch.

## Completion report

Append an evidence-backed `## Answer`, mark the ticket resolved only when every
criterion is met, and report `COMPLETE` or `BLOCKED`, branch, commit SHA, merge
status, exact tests, real-run evidence, warnings, and remaining risks. If merged,
Ticket 65 is next.

## Answer

Implemented on `codex/ticket-64-research-job-lifecycle` from
`codex/regime-aware-research-studio-migration`. The search orchestration now
lives behind `ResearchSearchApplicationService`; SQLite provides one atomic
job lease, trial claim, transition policy, cancellation request, trial seal,
and family seal. `CANCELLING` is one-way to `CANCELLED`, in-flight completed or
failed trials are preserved when cancellation arrives, terminal checkpoints are
immutable, stale worker leases are reclaimable, and completed/failed/invalid/
duplicate/pending trial statuses produce separate planned and attempted counts.
The reviewed preview family identity is carried by the V2 start request and is
validated before binding a job. The canonical dotted-path setter is used when
materialising each trial, so execution matches the reviewed plan exactly.

Research Studio V2 now invalidates its review after every execution-input edit,
including mode, domains, range-definition fields, scale, mapping, budget, and
seed. Its polling uses a live job ref after initial loading and after start,
stops on terminal state, and naturally reattaches to the same project-scoped
backend jobs after refresh. The OpenAPI contracts for both frontends were
regenerated.

Focused evidence:

- `pytest gridlab-studio/tests/test_ticket64_research_job_lifecycle.py -q` —
  11 passed.
- `pytest gridlab-studio/tests/test_ticket56_parameter_search.py -q` — 9
  passed.
- Research V2 Vitest — 46 passed, including the new preview-invalidation and
  fake-timer polling tests; V2 typecheck and production build passed.
- Shared typed frontend typecheck passed; Ruff passed on all changed Python
  files.
- Isolated real-backend selected-configuration run (SOLEUR, four-hour bounded
  range, canonical engine): job `a41b7b3f-1328-4a1b-998b-945a084b51aa`,
  `QUEUED → RUNNING → COMPLETED`, 1 planned/1 attempted/1 completed, computed
  evidence, `winner_eligible=true`.
- Isolated real-backend two-trial parameter search (`grid.levels=[8,12]`):
  job `7e1d2ca9-a481-41d7-958d-9b712382ec29`, `QUEUED → RUNNING → COMPLETED`,
  2 planned/2 attempted/2 completed, no failures or duplicates, computed
  evidence. Both runs used a copied Studio database; the source archive and
  user database were not modified.

All acceptance criteria are met. The complete baseline gate was not requested
or run. Known warnings are the repository's existing Pydantic field-shadow and
FastAPI/TestClient deprecation warnings; no Ticket 64 failure remains.
