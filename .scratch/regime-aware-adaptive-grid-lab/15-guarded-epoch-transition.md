# REGIMEGRID-15 — Guarded grid-plan epoch transition

## Status

`resolved`

## Blocked by

`13-indicator-snapshot-and-classifier.md`, `14-transition-gates-and-actions.md`

## Objective

Integrate regime-aware decisions with the canonical guarded grid-plan epoch transition.

## Required transition sequence

1. Revoke new exposure from the old epoch.
2. Cancel old-epoch orders.
3. Reconcile cancellation results.
4. Reconcile late fills.
5. Recalculate base holdings, quote holdings, grid inventory, and obligations.
6. Derive and validate the replacement plan.
7. Activate the replacement epoch without overlap.
8. Persist complete transition evidence.

## Acceptance criteria

- No overlapping active epochs.
- Late fills cannot be lost or silently assigned to the replacement epoch.
- Downtrend restrictions are enforced before order creation.
- Replacement plans pass price, quantity, notional, fee, and inventory checks.
- Failed transitions leave a safe, explainable state.
- Legacy price-drift adaptive behavior remains reproducible.

## Required tests

- Partial cancellation test.
- Late-fill race test.
- Inventory reconciliation test.
- Replacement validation failure test.
- No-overlap invariant test.
- Legacy behavior regression test.

## Done when

An actual replay can perform a complete safe transition rather than simply canceling and rebuilding on price drift.

## Answer

**Architecture note first:** the repository already contained a substantial
canonical epoch-transition model (`gridlab/src/gridlab/canonical/epoch_transition.py`,
`adaptation.py`, `plan.py`) with matching phase-machine concepts, but it was
confirmed (via grep) to be completely disconnected from the live replay path
(`engine/engine.py`, `strategy/grid.py` import nothing from `gridlab.canonical`)
— exercised only by its own tests and a synthetic characterization utility.
After discussing this with the user, the ticket was scoped to build the real
runtime integration (option 1, corrected): `adaptation_mode="regime_aware"`
now performs a genuinely guarded transition inside the actual bar-driven
backtest engine, additive and isolated from `fixed`/`legacy_price_drift`.

Implemented via:
- `gridlab/src/gridlab/engine/engine.py` — one purely additive, opt-in hook:
  `prepare_run()` is called via `getattr(strategy, "prepare_run", None)` if
  the strategy defines it; strategies that don't (all pre-existing ones)
  are completely unaffected. This lets the regime-aware policy precompute
  the full past-only indicator/classifier snapshot series once per run.
- `gridlab/src/gridlab/strategy/policies/regime_aware.py` (new) —
  `RegimeAwareTransitionPolicy`, a stateful `FilterPolicy`+`RecenterPolicy`
  bridge: caches ticket-13 snapshots, exposes `allow()` blocking
  exposure-increasing BUYs during `TREND_DOWN`/`UNCERTAIN` *before* order
  creation, and `decide_transition()` delegating to ticket-14's
  `decide_regime_transition()`.
- `gridlab/src/gridlab/strategy/grid.py` — `GridStrategy` gained an
  additive `regime_aware` branch (`self._regime_mode`), fully separate
  `_regime_on_start`/`_regime_on_bar` methods. The **original non-regime
  `on_bar`/recenter/rebuild code path is untouched** and is what
  `fixed`/`legacy_price_drift` still use. The regime path implements the
  full guarded sequence: block new exposure → cancel old-epoch orders →
  wait for `ctx.open_orders` to empty (re-issuing `cancel_all()` if not)
  → capture late fills from `ctx.fills_this_bar` before cancellation was
  applied, attributed to the OLD epoch's evidence record → recompute
  holdings from `ctx.account` (authoritative engine ledger state, correct
  regardless of evidence-record timing) → derive and validate the
  candidate replacement plan (price/qty/notional/fee via
  `ExchangeQuantizer` + available cash/base checks) → only then activate,
  recording complete before/after evidence on `self.epochs` (additive
  fields only — existing keys preserved for existing Studio/test readers).
  Failed validation leaves the plan `None` and records `status: "failed"`
  with a `failure_reason` — no partial/silent state.

New tests: `gridlab/tests/test_ticket15_guarded_epoch_transition.py` (6
tests) — partial cancellation waits for reconciliation before activation,
late-fill race correctly attributed to the old epoch (fill IDs
independently cross-checked against engine event log), inventory
reconciliation independently recomputed from `res.fills` and compared to
the evidence record, replacement-validation-failure blocks activation
safely (no orders placed after), `TREND_DOWN` blocks BUY order placement
from the first bar it appears, and a no-overlap invariant proving the
last cancellation event index precedes the first replacement placement
index.

### Independent verification (orchestrator)

- Diff review: `engine.py` change is a 4-line, purely additive, opt-in
  hook (confirmed no existing strategy defines `prepare_run`, so zero
  behavior change for any other mode). `grid.py`'s original `on_bar` for
  non-regime-aware strategies is byte-identical to before. No changes to
  `canonical/adaptation.py`, no `gridlab-studio/` changes, no unrequested
  artifacts — `git status --short` confirmed clean scope.
- `pytest gridlab/tests/test_ticket15_guarded_epoch_transition.py -v` —
  6/6 passed.
- `pytest gridlab/tests/ -k "ticket11 or ticket13 or ticket14 or ticket15
  or ticket47 or adaptive or canonical_adaptive" -v` — 118/118 passed,
  including `test_ticket47_adaptive_grid.py` (legacy price-drift adaptive)
  unchanged.
- Full suite `pytest gridlab/tests/ gridlab-studio/tests/ -q` — exit code
  0, no failures.
- Manually traced the engine's per-bar sequencing (`match_resting` →
  build `ctx.fills_this_bar` → `strategy.on_bar` → `apply_actions`) to
  confirm `cancel_all()` clears `open_orders` synchronously within the
  same bar it's issued, and that `ctx.account` (used for validation and
  reconciliation evidence) always reflects the authoritative engine
  ledger regardless of any per-bar evidence-capture timing — so no
  economic value can be lost even in a hypothetical multi-bar
  cancellation wait, only evidence-completeness in that edge case would
  be limited (noted as a minor, non-blocking risk below).

### Unresolved risks (carried forward from implementer, confirmed still open)

- The live regime-aware path validates replacement plans with a
  dry-run engine-side check (price/qty/notional/fee/inventory) rather
  than fully constructing/validating a canonical `GridPlanEpoch` object.
  This is safe (proven by tests) but less richly typed than the
  canonical model; a future ticket could tighten this by routing through
  `canonical/plan.py` directly if/when the canonical layer is adopted
  more broadly by the live engine.
- If a real venue's cancellation could ever take more than one bar to
  fully resolve (not currently exercised by any test, and not possible
  in this deterministic backtest's same-bar `cancel_all()` semantics),
  the `late_fill_order_ids`/`late_fill_client_tags` evidence fields would
  only capture fills from the bar the transition was first requested,
  not from subsequent pending-cancel bars — though the economic
  reconciliation itself (`ctx.account`) would remain correct regardless.
