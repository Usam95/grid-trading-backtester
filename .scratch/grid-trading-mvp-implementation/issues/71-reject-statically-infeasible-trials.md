# 71 — Reject statically infeasible trials before replay

**What to build:** Prevent selected runs and generated search trials from
consuming replay capacity when their declared grid plan cannot be funded,
quantized, or admitted under the immutable configuration and venue rules. The
operator receives exact backend-owned rejection reasons before starting work.

**Blocked by:** None — can start immediately.

**Status:** resolved

## Why this ticket exists

The observed configuration combined twelve grid levels, fixed quote sizing of
80, initial quote allocation of 250, and a 50% bootstrap. Its completed result
recorded thousands of insufficient-base and insufficient-quote rejections. Some
such outcomes may be legitimate dynamic evidence, but impossible initial plan
funding and venue admission can be determined without replaying market history.

## Required behaviour

- Extend backend plan review with exact static feasibility derived from the
  declared allocation, bootstrap, direction, sizing policy, grid geometry,
  fees, venue filters, order capacity, and warm-up/range requirements.
- Apply one authoritative validation seam to selected-configuration and
  parameter-search trials.
- Classify failures precisely: invalid input, insufficient declared principal,
  venue-invalid plan, economically non-positive adjacent cycle, unavailable
  range, or unsupported execution combination.
- Preserve configurations whose feasibility genuinely depends on future replay;
  do not use observed returns, trades, regimes, or future data for admission.
- Show rejected-trial counts and reasons separately from attempted and failed
  runtime trials.

## Acceptance criteria

- [x] A provably unfunded initial grid is rejected before worker execution with
      exact base/quote requirements and available allocation.
- [x] Venue step size, tick size, minimum notional, order-capacity, and fee/edge
      failures reuse canonical admission rules rather than browser calculations.
- [x] Valid boundary configurations remain admitted and produce the same engine
      identity as the reviewed plan.
- [x] Parameter-search preview identifies rejected points without consuming the
      replay budget or changing the deterministic legal family.
- [x] No performance-derived, future-aware, or candidate-ranking pruning is
      introduced.
- [x] The Research Studio presents actionable rejection reasons before Start.

## Required verification

- Add table-driven admission tests for funded/unfunded principal, both grid
  directions, each sizing mode, venue boundaries, and fee-versus-spacing edges.
- Add a route-level test proving rejected trials never reach the executor.
- Add frontend tests for preview counts and reason presentation.
- Run focused canonical admission, search-plan, API contract, and V2 UI tests.

## Non-goals

- Do not reject a configuration merely because a historical run performed
  poorly or produced few trades.
- Do not introduce adaptive early stopping.
- Do not change existing venue or accounting semantics.

## Agent, branch, and completion

GPT-5.6 Luna may implement validation and presentation. The main agent must
review the financial feasibility rules and fail-closed boundary.

- Integration base: `codex/regime-aware-research-studio-migration`
- Feature branch: `codex/ticket-71-static-trial-feasibility`
- Required commit message: `feat(research): reject infeasible trials before replay`

Use the required personal Git identity. Append an evidence-backed `## Answer`
with rejected/admitted examples, exact tests, commit SHA, merge state, warnings,
and remaining risks.

## Answer

Implemented on branch `codex/ticket-71-static-trial-feasibility`.

- Added one backend-owned, replay-free static-feasibility seam for selected and
  parameter-search trials. It dry-runs canonical grid seed geometry, bootstrap
  inventory, sizing, fees, `ExchangeQuantizer`, and `ConstraintChecker`, then
  records exact quote/base requirements and available allocations.
- Static failures are classified as invalid input, insufficient declared
  principal, venue-invalid plan, economically non-positive adjacent cycle,
  unavailable range, or unsupported execution combination. Future-dependent
  adaptive, regime-aware, legacy-drift, and ATR spacing cases remain deferred
  instead of being guessed or pruned from replay.
- Rejected trials remain in the deterministic family but are excluded from
  replay work and runtime attempted/failed counts. V2 presents the rejected
  count and exact backend reasons before Start; all-rejected plans cannot start.
- The generated OpenAPI and typed contracts expose the per-trial feasibility
  evidence and separate rejection counters.

Evidence:

- A funded static Spot grid is admitted for neutral/long direction and all four
  sizing modes. An unfunded `20` quote allocation reports required quote `20.02`
  versus available quote `20`, required base `0.18768328` versus available base
  `0`, and is rejected before replay. Venue step/minimum/order-capacity and a
  20% maker-fee edge case are rejected through canonical rules; regime-aware
  geometry is deferred.
- Focused backend verification passed: 6 Ticket 71 admission tests, 8 Ticket 56
  parameter-search tests, 25 Ticket 66 search-domain tests, 43 canonical engine
  tests, and 1 OpenAPI contract test. The route-level executor regression passed
  with zero executor calls, zero attempted trials, and one rejected trial.
- Focused V2 verification passed: 7 `ResearchExecution` tests and V2 TypeScript
  typecheck. Ruff checks and `git diff --check` passed. The normal Vite build was
  blocked by the sandbox's `spawn EPERM` while loading the existing Vite config;
  the single-threaded V2 Vitest run passed.
- Implementation commit SHA:
  `3c1e33d45f6647ce8b3ba8af581e06067cd88622`.
- Merge state: ready for the required `--no-ff` merge into
  `codex/regime-aware-research-studio-migration`; the merge SHA will be recorded
  in the final handoff.

Known warnings and risks: focused backend tests emitted existing Pydantic,
FastAPI, and Starlette/httpx deprecation warnings; the shell profile reports a
missing Conda executable. No historical complete baseline or real-backend
Playwright workflow was run because this ticket requires focused verification.
