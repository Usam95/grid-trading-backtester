# 71 — Reject statically infeasible trials before replay

**What to build:** Prevent selected runs and generated search trials from
consuming replay capacity when their declared grid plan cannot be funded,
quantized, or admitted under the immutable configuration and venue rules. The
operator receives exact backend-owned rejection reasons before starting work.

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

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

- [ ] A provably unfunded initial grid is rejected before worker execution with
      exact base/quote requirements and available allocation.
- [ ] Venue step size, tick size, minimum notional, order-capacity, and fee/edge
      failures reuse canonical admission rules rather than browser calculations.
- [ ] Valid boundary configurations remain admitted and produce the same engine
      identity as the reviewed plan.
- [ ] Parameter-search preview identifies rejected points without consuming the
      replay budget or changing the deterministic legal family.
- [ ] No performance-derived, future-aware, or candidate-ranking pruning is
      introduced.
- [ ] The Research Studio presents actionable rejection reasons before Start.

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
