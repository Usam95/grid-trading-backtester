# 56 — Configure and execute durable parameter search

**What to build:** Allow the operator to declare which regime-aware parameters
are fixed or searched, review each legal domain and the total bounded research
budget, then run one reproducible durable search whose complete trial family is
preserved for later evidence and candidate selection.

**Blocked by:** 55 — Store and reuse identified benchmark results.

**Status:** ready-for-agent

## Frontend target (Research Studio V2)

Implement Search and Review/Run as the remaining guided stages inside the
Research destination in `frontend-research-v2`. Follow
`research-studio-v2-ui-contract.md`; preserve the shared shell, project context,
and persistent jobs affordance. The browser submits typed domains and renders
backend preview/execution facts; it does not implement a second optimizer,
budget policy, job store, or ranking engine.

## Current problem

A few example search dimensions exist, but the desired workflow needs a complete
backend-supported parameter catalogue, practical range guidance, fixed safety and
accounting assumptions, bounded execution, and protection against selecting one
isolated lucky result.

## Required behaviour

- Derive searchable parameters from the canonical regime-aware catalogue. Each
  parameter can be fixed or assigned a legal discrete/range/domain definition
  with unit, scale, resolution, and mapping.
- Keep data, allocation/accounting, costs, execution assumptions, venue rules,
  risk limits, safety gates, evaluation design, and benchmark identities fixed
  unless the backend explicitly declares a dimension search-eligible.
- Backend preview returns normalized domains, raw combination count where
  meaningful, bounded evaluated-trial budget, validation/fold plan, seed,
  estimated work/runtime classification, storage estimate, and warnings before
  submission.
- Use the canonical deterministic search procedure already accepted by the
  domain: bounded enumeration where appropriate and staged seeded exploration
  only where implemented and justified. Do not silently substitute random search.
- Persist the complete strategy search family identity, generated/evaluated
  points, failures, early rejections, checkpoints, benchmark references, and
  evaluation evidence. Trials hidden by UI filtering remain part of the family.
- Execute through the existing durable research-job boundary with bounded
  concurrency, progress phases, cooperative cancellation, restart/resume rules,
  and reattachment after browser closure.
- A cancelled, interrupted, partially evaluated, or identity-incompatible search
  cannot present a selected winner as complete.

## Acceptance criteria

- [ ] Every backend-declared search-eligible parameter can be configured; fixed
  and prohibited dimensions are visibly distinguished.
- [ ] Invalid domains, excessive budgets, inadequate data/warm-up, and unsafe
  combinations fail before expensive execution with exact backend reasons.
- [ ] Review exposes the immutable search-family identity and all fixed
  assumptions before start.
- [ ] Refresh or browser closure reconnects to the same job without duplicate
  execution.
- [ ] Same identities and seed reproduce the same generated trial family; changed
  domains, fixed assumptions, data, or engine produce a different identity.
- [ ] Results retain every attempted trial and failure needed for
  multiple-testing treatment; the browser cannot delete losing trials.
- [ ] Tests prove domain normalization, budget bounding, determinism, materially
  different configuration evidence, cancellation, restart/reattach, and
  fail-closed partial completion.

## Non-goals

- Do not implement unbounded Bayesian optimization or manual winner cherry-picking.
- Do not open or consume the locked promotion holdout.
- Do not rank or hand off the final candidate in this ticket.

## Verification and handoff

Run focused domain/search-producer tests, durable job lifecycle tests, API
contracts, affected frontend tests, and one real backend browser submission using
a bounded development dataset. Report trial count, execution type, elapsed time,
and whether evidence was fixture, reduced-scale, or full-scale.

The primary agent owns search-family semantics, deterministic generation,
budgets, durable lifecycle, integration, review, and final acceptance. It may use
GPT-5.4 mini or another cheaper capable worker for bounded form rendering or
focused tests, but must review the complete diff and personally verify every
acceptance criterion.

## Required branch, commit, merge, and next ticket

- Integration base: `codex/regime-aware-research-studio-migration`, with Ticket 55 merged
- Feature branch: `codex/ticket-56-parameter-search`
- Required commit message: `feat(research): execute durable parameter search`

```powershell
git switch codex/regime-aware-research-studio-migration
git status --short
git switch -c codex/ticket-56-parameter-search
```

After implementation and focused verification, resolve this ticket with its
evidence-backed `Answer`, stage only ticket-owned files, create the required
commit, and confirm a clean feature branch. The integrator then runs:

```powershell
git switch codex/regime-aware-research-studio-migration
git merge --no-ff codex/ticket-56-parameter-search
git status --short
```

Report `COMPLETE` or `BLOCKED`, branch, commit SHA, integration status, tests,
warnings, and risks. If complete and merged, Ticket 57 is the next ticket.
