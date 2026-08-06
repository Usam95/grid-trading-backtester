# REGIMEGRID-17 — Grid Lab analysis and baseline comparison

## Status

`resolved`

## Blocked by

`10-dataset-selection-and-readiness.md`, `12-studio-shell-and-configuration.md`, `16-evidence-and-replay-contract.md`

## Objective

Build the new result-analysis experience for regime-aware runs without changing the existing Experiments result page.

## Required views

- Price with EMA overlays.
- RSI, ADX, ATR, and volatility evidence.
- Regime timeline.
- Epoch transition markers.
- Gate-outcome table.
- Exposure-blocked periods.
- Inventory and obligation changes.
- Epoch duration and transition-frequency summary.
- Comparison against fixed and legacy price-drift baselines.

## Acceptance criteria

- All authoritative values come from the backend result.
- Transition markers contain reasons and evidence links/details.
- The UI clearly distinguishes regime-aware transitions from legacy recenter events.
- A result with incomplete evidence says so visibly.
- Existing Experiments analysis remains unchanged.

## Required tests

- Component tests for evidence states.
- Browser test for regime timeline and transition details.
- Browser test for baseline comparison.
- Empty/incomplete evidence tests.

## Done when

The user can evaluate not only performance, but whether the adaptive policy behaved as designed.

## Answer

Implemented entirely as browser-side rendering of ticket-16's real backend evidence, plus
one additive backend field (`indicator_snapshots`) needed because per-bar EMA/RSI/ADX/ATR
values weren't previously exposed outside the engine.

**Backend (additive only):**
- `gridlab-studio/backend/schemas.py` — new `GridLabIndicatorSnapshotEvidence` and
  `GridLabRunEngineEvidence.indicator_snapshots: list[...]`. Field names match
  `gridlab.indicators.regime.RegimeIndicatorSnapshot` exactly (`fast_ema`, `slow_ema`,
  `ema_relationship`, `ema_slope`, `rsi`, `adx`, `atr`, `atr_pct`,
  `volatility_percentile`, `warmup`, `missing_values`, `state`, `reason`), plus one added
  `close` value per bar for chart overlay convenience.
- `gridlab-studio/backend/gridlab_runs.py` — `indicator_snapshots` is populated by reading
  `strategy._regime_policy.snapshots`, the SAME array `classify_regime_snapshots()` builds
  once per run and that ticket 15's live decision logic already reads bar-by-bar
  (`self.snapshots[: ctx.bar_index + 1]`) — I traced this myself; it is not a separate or
  parallel re-classification, so the displayed indicator evidence is guaranteed identical
  to what the run actually decided on, and each entry is still causal (verified during
  ticket 15's review that the classifier never looks ahead of its own index).
- No changes to `gridlab/src/gridlab/strategy/grid.py` or `engine/engine.py` — confirmed by
  diffing their line counts against the state already verified in tickets 15/16 (still
  exactly the same 4-line engine hook / ~445-line grid.py diff, zero further change).

**Frontend (new views, ticket-12/16 shell extended, Experiments untouched):**
- `GridLabAnalysis.tsx` (new) — price+EMA overlay, RSI/ADX/ATR/volatility panels, regime
  timeline, clickable transition markers showing `decision_outcome`/gates/reason, a gate
  outcome table (`GridLabGateEvidence`), exposure-blocked period highlighting
  (`BLOCK_EXPOSURE`/policy-restricted actions), inventory/late-fill detail per transition,
  and an epoch duration/transition-frequency summary computed purely by counting/diffing
  the backend-returned `bar_index`/`activation_bar_index` integers (pure arithmetic over
  already-authoritative values, not a new financial calculation).
- `GridLabComparison.tsx` (new) — submits real `fixed`/`legacy_price_drift`/`regime_aware`
  runs against the same dataset/range via the EXISTING `/api/studio/gridlab/runs` route (no
  new execution path), polls all three, and renders a side-by-side table of each run's
  authoritative `engine.metrics`/`final_equity`/`fees_paid`, with clearly-labeled raw `a-b`
  deltas only — no new metric is computed.
- Evidence-incomplete state: reuses ticket-16's `provenance.computed`/`unverified_sections`
  fields directly; a visible "Evidence incomplete" banner is shown and empty
  charts/tables are not silently rendered as zero/complete.
- Experiments impact: `App.test.tsx`'s existing 48 tests (Experiments/production/candidate-
  selection etc.) all pass unchanged; no Experiments component/schema/route was touched.

**Independent verification (performed by me):**
- Backend: `pytest gridlab-studio/tests/ -k "ticket16 or ticket17"` → 11/11 (run myself).
  Regression subset `-k "ticket10 or ticket11 or ticket16 or ticket17 or ticket40 or
  ticket41 or experiments"` → 34/34 (run myself — the implementing agent had not rerun
  this after its last change, so I ran it directly rather than trusting the gap in its
  report). Full suite `gridlab/tests/ gridlab-studio/tests/` → exit code 0.
- Frontend: `pnpm run typecheck` → clean. `pnpm run test` → 56/56 (all vitest suites,
  including the pre-existing `App.test.tsx` regression). `pnpm run build` → clean, rebuilt
  `frontend-typed-dist` before any Playwright run.
- Browser: `ticket-12-grid-lab-shell.spec.ts` (2/2) and `migrated-backtest.spec.ts` (2/2)
  green. The two new real-backend-gated specs
  (`ticket-17-gridlab-analysis.spec.ts`/`ticket-17-gridlab-comparison.spec.ts`, gated by
  `GRIDLAB_REAL_GRIDLAB_BROWSER=1`, matching the existing `real-production-data.spec.ts`
  convention) initially showed one failure when I ran them concurrently with my own
  full backend-suite verification pass on the same machine (a real job legitimately
  timed out under that CPU contention, not a product defect) — re-ran the analysis spec
  in isolation afterward and it passed cleanly (31.5s); re-confirmed the comparison spec
  passed on the first (also isolated-enough) run (6.7 min for two real backend jobs).
  Recorded this as a verification-process note, not a code defect, per this project's
  established practice of distinguishing genuine regressions from my own test-environment
  contention.

**Existing Experiments impact:** none.
**Existing ticket-16 evidence-contract impact:** additive only (`indicator_snapshots`);
no existing field removed or renamed.
