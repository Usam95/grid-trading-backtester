# REGIMEGRID-18 — Tests, fixtures, and compatibility verification

## Status

`resolved`

## Blocked by

`00-epic.md`

## Can run in parallel with

All implementation tickets, with final completion blocked by `15`, `16`, and `17`.

## Objective

Maintain the behavior-first test matrix and prove the new workflow does not contaminate Experiments.

## Required test groups

- Configuration and compatibility.
- Dataset readiness and identity.
- Indicator no-lookahead.
- Classifier state boundaries.
- Persistence and material-change gates.
- Epoch transition safety.
- Late-fill and inventory accounting.
- Evidence provenance.
- Frontend/backend contract.
- Browser workflow.
- Existing Experiments regression.

## Required behavioral fixtures

1. Stable range: no unnecessary transitions.
2. One-bar spike: no transition.
3. Sustained uptrend: one confirmed transition.
4. Sustained downtrend: no exposure-increasing buys.
5. High volatility: configured high-volatility action.
6. Ambiguous indicators: `UNCERTAIN` and fail-closed behavior.
7. Late fill during cancellation: reconciled before activation.
8. Tight spacing: economic warning or rejection.

## Acceptance criteria

- Tests prove behavior, not merely schema shape.
- Tests run against the canonical route and engine seam.
- Existing Experiments tests pass unchanged.
- Focused tests and repository baseline verification are recorded.

## Done when

The orchestrator can demonstrate the new behavior and prove that the old workflow remains a valid control group.

## Answer

This was an audit-and-gap-fill ticket, not a rewrite. Tickets 10-17's existing test files
were mapped against the 11 required test groups and 8 required behavioral fixtures; only
genuine gaps received new, narrowly-scoped tests.

**Coverage confirmed by existing tests (no new test needed):**
- Configuration/compatibility, dataset readiness/identity, indicator no-lookahead,
  classifier state boundaries, persistence/material-change gates, epoch transition safety,
  late-fill/inventory accounting, evidence provenance, frontend/backend contract, browser
  workflow, and existing-Experiments regression are all already covered by ticket
  10-17's own test files (`test_ticket11_regime_config.py`,
  `test_ticket11_regime_configuration_contract.py`,
  `test_ticket10_gridlab_dataset_readiness.py`, `test_ticket13_regime_snapshot.py`,
  `test_ticket14_regime_transition.py`, `test_ticket15_guarded_epoch_transition.py`,
  `test_ticket16_gridlab_evidence.py`, `GridLabPanel.test.tsx`/`GridLabAnalysis.test.tsx`/
  `GridLabComparison.test.tsx`, `App.test.tsx`, and the Playwright specs). Full mapping
  table is in the implementing agent's report (kept in session history); I independently
  re-verified the two genuinely new tests below plus the full suite myself.

**Genuine gaps found and closed with narrow new tests:**
- Fixtures 1/2 (stable range / one-bar spike stay closed) had no single dedicated test
  proving both explicitly — added
  `gridlab/tests/test_ticket14_regime_transition.py::test_stable_range_and_one_bar_spike_stay_closed`
  (parametrized over both scenarios, asserts `HOLD`/no confirmed change).
- Fixture 5 (high volatility enforces its configured action policy) was only tested at the
  classifier level (ticket 13), not at the gate/action-policy level — added
  `test_high_volatility_state_enforces_its_configured_action_policy` in the same file,
  proving a confirmed `RANGE_HIGH_VOLATILITY` state is blocked from
  `exposure_increasing_buy` per its configured `range_high_volatility_allowed_actions`.
- Fixture 8 (tight spacing) — audited the full stack (config validation, engine
  rejections, evidence `warnings`) and found NO existing economic guard for
  unreasonably-tight ATR-multiplier spacing anywhere in production code. Rather than
  inventing new production behavior under an audit ticket, added
  `gridlab/tests/test_ticket15_guarded_epoch_transition.py::test_ticket15_tight_spacing_does_not_yet_emit_an_economic_guard`,
  which honestly documents the CURRENT behavior (a very tight `spacing_atr_multiplier`
  activates without any rejection or warning today).

**Deliberately left open (recommended follow-up, not implemented here):** a dedicated
economic/tight-spacing guard (warning or rejection) does not exist in production code.
Implementing one is out of this audit ticket's scope — flagged as backlog for a future
ticket, not fabricated here.

**No production-code regression was found during this audit.**

**Independent verification (performed by me):**
- `pytest gridlab\tests\test_ticket14_regime_transition.py gridlab\tests\test_ticket15_guarded_epoch_transition.py -v` →
  22/22 passed (reviewed both new test bodies myself; they exercise the real
  `decide_regime_transition()`/real engine run, not shape-only assertions).
- Full suite `pytest gridlab\tests\ gridlab-studio\tests\ -q` → exit code 0.
- `pnpm run typecheck` → clean (no frontend changes in this ticket).
- Re-ran the two ticket-17 real-backend browser specs the implementing agent reported as
  "timed out" — confirmed, as in ticket 17's own verification, that this was resource
  contention from running Playwright concurrently with a full backend-suite pass on the
  same machine, not a regression: rebuilt `frontend-typed-dist` and ran
  `ticket-17-gridlab-analysis.spec.ts`, `ticket-17-gridlab-comparison.spec.ts`,
  `ticket-12-grid-lab-shell.spec.ts`, `migrated-backtest.spec.ts` together in isolation —
  all 6 passed in 57s.
- `git status --short` reviewed — only the two intended test file additions, nothing else.

**Existing Experiments impact:** none.

## Addendum — tight-spacing economic warning closed (post-audit, pre-19)

The "deliberately left open" gap above (fixture 8, tight-spacing economic guard) was
subsequently closed at the user's explicit request, before REGIMEGRID-19, since 19's own
rollout checklist requires "Economic spacing warnings visible" as a gate. Implemented as a
narrow, additive, evidence-only warning (no engine rejection, no production behavior change
beyond a new string in the existing `GridLabRunEvidence.warnings` list):

- `gridlab-studio/backend/gridlab_runs.py::_economic_spacing_warnings()` — computed per
  active epoch (or the single static grid for `fixed`/`legacy_price_drift` runs) as
  `rung_fraction = ((upper-lower)/max(levels-1,1)) / ((upper+lower)/2)` compared against
  `round_trip_fee_fraction = 2 * config.fees.taker`. Emits `tight_spacing_economic_risk:...`
  when `rung_fraction < round_trip_fee_fraction`, or `thin_spacing_margin:...` when within
  1.5x of that threshold.
- `gridlab/tests/test_ticket15_guarded_epoch_transition.py::test_ticket15_tight_spacing_does_not_yet_emit_an_economic_guard`
  was renamed to `test_ticket15_tight_spacing_does_not_reject_at_engine_level` — its
  original engine-level assertion (`res.rejections == {}`) remains true and unchanged,
  since the new guard is evidence-layer-only, not an engine rejection.
- New real-route tests in `gridlab-studio/tests/test_ticket16_gridlab_evidence.py`:
  `test_gridlab_run_evidence_does_not_emit_spacing_warning_for_default_regime_spacing` and
  `test_gridlab_run_evidence_emits_tight_spacing_warning_for_tiny_regime_spacing` — both
  independently recompute the expected warning from the real route's own returned epoch/fee
  values, proving the check isn't fabricated.
- Minimal, plain-list "Warnings" rendering added to
  `gridlab-studio/frontend-typed/src/gridlab/GridLabAnalysis.tsx` (`evidence.warnings` was
  not previously displayed anywhere) — no charts/analysis, just a `<ul>` of raw warning
  strings.

**Independent verification (performed by me):** focused tests 14/14, full backend suite
exit 0, frontend typecheck/vitest (57/57) clean, and all 6 relevant Playwright specs
(`ticket-17-gridlab-analysis`, `ticket-17-gridlab-comparison`, `ticket-12-grid-lab-shell`,
`migrated-backtest`) passed together in one isolated run (48.4s) — no CPU-contention flake
this time. `git status --short` reviewed — only the intended files changed.

**Remaining limitation (documented, not a defect):** this check only runs where
lower/upper/levels bounds are available at the evidence-assembly layer; it does not add a
hard engine-level rejection, only a visible advisory warning — this was an explicit,
approved scope boundary (the user chose "add the warning" over "add a rejection").
