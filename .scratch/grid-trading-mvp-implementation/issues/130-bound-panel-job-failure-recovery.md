# 130 — Bound panel job failure recovery

**Type:** correctness / research integrity
**Status:** claimed
**Blocked by:** None
**Source:** analysis-reports/copilot-findings/2026-12-05-panel-evidence-review-e62362c.md (reviewed e62362c; later AGENTS.md changes do not fix these paths).

## Implementation protocol

Read AGENTS.md, CONTEXT-MAP.md, applicable domain contexts/ADRs and the complete source report. Reconfirm the finding against current main. Claim this ticket and rename the chat to the exact ticket number/title. Use a dedicated codex/ticket-NN-* branch/worktree from current main. Preserve user changes and copy required untracked issue/report files without overwriting existing files.

The main agent owns financial semantics, identity decisions, review, validation and integration. Luna workers may implement narrowly assigned work. Use small deterministic inputs and temporary databases. Do not access locked holdout values, mutate production archives/.studio, bypass capacity guards, run capacity qualification or large Search workloads. Do not weaken provenance, economic or eligibility gates.

Record exact focused verification commands/results and limitations in an Answer only after acceptance is met. Review the final diff and follow repository identity/commit rules. Do not run full baseline verification unless explicitly authorized or required by acceptance.

## Problem and scope

F2: _execute_panel_robustness_job records every non-cancellation exception as RESUMABLE/FAILED. Deduplication returns that dead job without dispatch; startup retries it without a persistent bound. Read app.py heavy dispatch/panel/benchmark executors, studio_runs.py leases and recovery, schemas.py and Tickets 46/84/97/98.

## Required behavior

Classify deterministic validation/identity failures as terminal FAILED and reserve resumability for explicitly retryable failures. Persist attempts and a documented finite retry budget across restarts. Exhaustion becomes terminal with a visible reason. Identical resubmission of an eligible resumable job safely redispatches through shared capacity leases; terminal failure permits a new attempt according to the existing creation contract. Avoid duplicate workers, stale publication and cancellation resurrection. Preserve error/attempt history, complete timestamps and status/phase consistency. Define backward-compatible treatment of old RESUMABLE records and schema defaults; do not introduce a second job store.

## Acceptance

- [ ] Deterministic failure becomes terminal; identical resubmission creates a new job, and restart does not retry the old failure.
- [ ] Transient failure can resume by resubmission and recovery, respecting a durable finite attempt limit.
- [ ] Repeated restarts cannot reset the retry budget; exhaustion is terminal.
- [ ] Concurrent resubmissions dispatch at most one active worker through shared leases; cancellation and stale workers cannot publish completion.
- [ ] Existing cancel/recovery behavior remains covered, including old record compatibility.
- [ ] Focused temporary-store tests reproduce deterministic failure, retry exhaustion, resubmission, restart and cancellation races. Start with test_ticket46_panel_robustness_jobs.py; run only affected lifecycle modules if store contracts change.

## Ownership and exclusions

Worker may own lifecycle/store changes and regression tests in an isolated worktree. Main reviews schema compatibility, concurrency and recovery transitions. No other job-family redesign. Coordinate app.py edits with Ticket 129; implementation can be scheduled serially without a domain blocking edge.
