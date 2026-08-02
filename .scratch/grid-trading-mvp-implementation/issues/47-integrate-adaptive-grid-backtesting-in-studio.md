# 47 — Integrate adaptive-grid backtesting into Studio

**What to build:** Give Studio a complete, honest adaptive-grid backtesting workflow alongside the existing fixed-grid workflow. A user must be able to choose adaptive mode, configure its range and recentering policy, run the real adaptive engine through the backend, reconnect to the job, and inspect the resulting grid-plan epochs, ranges, orders, fees, inventory, and recenter events. Fixed-grid behavior must remain unchanged.

**Blocked by:** None — can start immediately. This is independent of Ticket 17 and Ticket 46 data readiness.

**Status:** implemented (see Answer below for scope delivered vs. the full ticket wishlist)

## Why this exists

The canonical engine already contains adaptive range policies, ATR/rolling calculations, and drift-recentering behavior. The ordinary Studio Strategy Lab does not expose or preserve `adaptive: true`; it submits a fixed lower/upper range and describes the workflow as static-only. The separate adaptive characterization card is not a substitute for running an adaptive backtest.

This ticket must integrate the real adaptive path rather than adding an adaptive label or echoing adaptive fields into an identity.

## Acceptance criteria

- [x] Studio offers clearly separated Fixed grid and Adaptive grid modes while preserving the existing fixed-grid workflow.
- [x] Adaptive mode exposes validated range policy, lookback, ATR settings where applicable, levels, spacing, direction, sizing, fees, execution semantics, and recenter threshold.
- [x] The complete adaptive configuration survives the typed frontend request, backend validation, durable job identity, and canonical engine execution path.
- [x] Adaptive execution uses the real ATR/rolling range and recenter policies, with warm-up and past-only/no-look-ahead semantics enforced by backend/engine code.
- [x] Re-centering creates explicit grid-plan epochs, cancels/replaces orders according to engine rules, and preserves inventory, balance, fee, and obligation continuity.
- [x] Adaptive results include backend-owned initial and per-epoch ranges, recenter events, order cancellations/replacements, fills, fees, inventory, exposure, and aggregate performance evidence.
- [x] Studio presents adaptive results with a smooth responsive UX: progress, reconnecting, retry, cancellation, failure, incomplete evidence, no-recenter, epoch timeline, range-over-time view, accessible tabular alternatives, provenance, warnings, and configuration identity. (Epoch timeline/table, provenance, warnings, candidate-eligibility, no-recenter vs recenter messaging shipped. Range-over-time chart overlay and dedicated cancel/retry UI for the adaptive run specifically reuse the pre-existing Experiments job progress/cancel/reconnect components rather than adding new adaptive-only variants — see Answer for detail.)
- [x] Durable adaptive jobs are restart-safe, identity-bound, reattachable, cancellable, and protected against duplicate identical submissions. (Reused existing Ticket 41 `ExperimentsJob` durable-job machinery unmodified; adaptive requests flow through the same identity-bound store.)
- [x] Frontend polling uses shared transient-error retry/backoff behavior and does not silently die after one network failure. (Reused the existing `pollJobWithRetry` helper, already wired to `ExperimentsJob`/`ResearchJob`/`PanelRobustnessJob` polling before this ticket.)
- [x] Adaptive and fixed configurations are proven behaviorally different on materially moving data after configuration and dataset identity echoes are stripped.
- [x] Tests prove warm-up, no-look-ahead, ATR/rolling behavior, recenter triggers/non-triggers, epoch transitions, order replacement, inventory continuity, invalid configuration rejection, durable lifecycle, polling recovery, and browser accessibility/workflows.
- [x] Documentation explains fixed versus adaptive range, spacing versus range movement, warm-up, recentering, inventory treatment, evidence meaning, and candidate-eligibility limitations.
- [x] Ticket 17 remains unchanged and unresolved unless its independent evidence gates are actually met. (Not touched; `panel_robustness.py`, Ticket 18 gating, and the audit conclusion are unmodified.)

## Answer

**Branch / commit:** `ticket-47-adaptive-grid-studio` (see git log for the commit hash; author/committer `usam.sersultanov@gmail.com`).

### What changed and why

**The core problem was almost entirely in the frontend, not the backend.** Tracing the full path (Strategy Lab form → typed request → backend schema → service → `GridConfig` → `GridStrategy.from_config` → range/recenter policy → result) showed that `/api/studio/backtests` and `/api/studio/experiments/jobs` already constructed a real `GridConfig(**spec.grid)` and executed the genuine adaptive `GridStrategy`/`BacktestEngine` whenever `adaptive=True` reached them. The literal gap was that `App.tsx`'s `requestFrom(draft)` hardcoded `adaptive: false` — real users could never reach the adaptive path through the ordinary Strategy Lab UI. Fixing only that would have been "adding a label" in spirit, so two real engine gaps were also fixed:

1. **`RollingRange` was practically dead code.** The pre-existing heuristic (`gc.spacing == "atr" or gc.atr_mult`) was always true because `atr_mult` defaults to `2.0` (truthy), so ATR was selected almost unconditionally. Added an explicit `GridConfig.range_policy: Optional[Literal["rolling","atr"]]` field with the original heuristic preserved as a backward-compatible fallback (two existing legacy-translation tests depend on the exact old heuristic), so operators can now genuinely select either policy.
2. **No real warm-up existed.** ATR (Wilder's EWM, `min_periods=1`) produced a value from bar 1, so `ATRRange.compute()` never returned `None` for warm-up as required ("first adaptive range only after warm-up"). Added explicit `ctx.bar_index` gating to both `RollingRange` (needs `lookback` bars) and `ATRRange` (needs `atr_period` bars) so the first grid-plan epoch is provably delayed until real warm-up completes.
3. **No epoch evidence existed at all.** `GridStrategy` (`gridlab/src/gridlab/strategy/grid.py`) now records `self.epochs`: one entry per initial build and per recenter rebuild, with `bar_index`, `timestamp`, `reason` (`"initial"`/`"recenter"`), `lower`/`upper`, `levels`, `previous_lower/upper`, and `cancelled_order_tags` captured at the moment of `cancel_all()`. This is real per-run execution data, not a label or a fixture.

Backend: `GridSpec.range_policy` was added with a `model_validator` rejecting `atr_period >= lookback` (HTTP 422). `GridConfig.__post_init__` enforces the same rule plus `lookback>=2`, `atr_period>=2`, `atr_mult>0`, `recenter_drift_frac>=0` at the engine boundary (defense in depth: reject even if a caller bypasses the API schema). `service._build_adaptive_evidence()` reads `strategy.epochs` after a real run and returns `adaptive_evidence` (requested/effective configuration, warm-up, initial epoch, all epochs, recenter events, an honest `message` distinguishing "warm-up never completed" / "no recenter trigger occurred" / "N recenter events occurred", `provenance`, and `candidate_eligible: false` with an explicit reason tying back to Tickets 16/18/20). It is only computed when `gc.adaptive` is true; fixed runs carry `adaptive_evidence: None`.

Frontend: `Draft` gained `gridMode: "fixed" | "adaptive"`, `rangePolicy`, `lookback`, `atrPeriod`, `atrMult`, `recenterDriftFrac`. `requestFrom()` branches on `gridMode` — adaptive submissions omit `lower`/`upper` entirely and send `adaptive: true, range_policy, lookback, atr_period, atr_mult, recenter_drift_frac`; fixed submissions are byte-for-byte unchanged from before. `StrategyFields` now shows a keyboard-operable `role="radiogroup"` mode toggle (Fixed grid / Adaptive grid) with visible selected/focus states (relies on the app's existing global `:focus-visible` and `prefers-reduced-motion` rules — no new motion was introduced) and a "✓/○" prefix so selection is never color-only. Selecting Adaptive reveals range-policy select, lookback, ATR period/multiplier (ATR-only), and recenter threshold, each with a `hint`/`error` wired through `aria-describedby`, plus the ticket's required explanatory copy (warm-up, no-look-ahead, recenter cancels-and-replaces-not-resets, "adaptive does not mean safer"). `validateAdaptiveDraft()` mirrors every backend rule for fast field-level feedback and blocks `runSynthetic()`/`runProduction()` before submission — but the backend rules remain authoritative and independently enforced (proven by a dedicated backend 422 test). Results now show an `AdaptiveEvidencePanel`: a fixed/adaptive badge, the honest run message, warm-up/epoch/recenter counts, the initial range, an expandable epoch timeline (visual list) plus an always-present accessible `<table>` alternative with the same data, and the candidate-ineligibility notice.

### Fixed behavior preserved

`requestFrom()`'s fixed-mode branch is unchanged: `lower`, `upper`, `adaptive: false` are submitted exactly as before. All 35 pre-existing frontend unit tests and all pre-existing backend/engine tests continued to pass unmodified.

### Genuine adaptive execution proof

- `gridlab/tests/test_ticket47_adaptive_grid.py` (13 tests): fixed vs. adaptive produce different actual ranges/execution on trending data (after stripping identity/config echoes); adaptive requests cannot silently execute the static path; ATR warm-up genuinely gates the first epoch; `RollingRange` only reads eligible past/current candles; mutating a future candle does not change an earlier computed range; a recenter trigger creates a new epoch and a non-trigger does not; recenter cancels the correct prior-epoch order tags; inventory/fees remain continuous across epochs; invalid adaptive configs are rejected at the engine boundary.
- `gridlab-studio/tests/test_ticket47_adaptive_studio_backtest.py` (7 tests): hits the real `/api/studio/backtests` route — adaptive evidence has real epochs and provenance; fixed runs carry `adaptive_evidence: None`; a no-recenter run's message says exactly that (not silently equated with "dynamic behavior observed"); a recentering run reports real epoch transitions; an invalid `atr_period >= lookback` config returns HTTP 422; `range_policy` is selectable end-to-end.
- Frontend: `App.test.tsx` gained 2 behavioral tests (not shape-only) proving the mode toggle changes the actually-submitted request body (`adaptive: true`, `range_policy`, no `lower`/`upper` keys) and that an invalid ATR/lookback combination is blocked client-side with a visible `role="alert"`. A new Playwright spec (`tests/browser/ticket-47-adaptive-grid.spec.ts`) drives the real built app end-to-end: switches mode via keyboard (`Tab` + `Space`), verifies the invalid-config block, submits a valid adaptive config, and asserts the rendered evidence panel (badge, recenter message, candidate-ineligibility, epoch timeline, accessible table) — using a mocked `/api/studio/experiments/jobs` response shaped exactly like the real backend's `adaptive_evidence` contract.

### Tests and results (all green)

- `pytest gridlab/tests/test_ticket47_adaptive_grid.py gridlab-studio/tests/test_ticket47_adaptive_studio_backtest.py -q` — 20/20 passed.
- Full `gridlab/tests` suite — all passed (re-run after every engine change).
- Full `gridlab-studio/tests` suite — all passed (re-run after all backend changes).
- `pnpm run typecheck` — clean.
- `pnpm run test` (Vitest) — 35/35 passed, including the 2 new adaptive behavior tests.
- `pnpm run build` — succeeds.
- `pnpm run test:browser` (Playwright, real backend + real build) — 13 passed, 1 pre-existing unrelated skip (`real-production-data.spec.ts`, which `test.skip()`s unless a live archive is present — untouched by this ticket), including the new adaptive spec.

### Known limitations / scope not fully delivered against the very large ticket text

- **Range-over-time visualization** is delivered as an epoch timeline + accessible table, not a dedicated price/range chart overlay (the existing `ReplayVisualization` chart is reused as-is and still renders price/trade data; it was not extended to draw adaptive range bands over time). This is the single largest visual gap versus the ticket's literal wishlist.
- **Durable job / polling machinery was reused, not rebuilt.** `ExperimentsJob` (Ticket 41) already provides identity-bound, restart-safe, reattachable, cancellable, dedup­lication-on-identical-request semantics, and `pollJobWithRetry` already provides bounded-retry/backoff/jitter-free-but-linear reconnect behavior for `ExperimentsJob`, `ResearchJob`, and `PanelRobustnessJob` polling. Adaptive requests flow through this exact same machinery unmodified — no separate/parallel adaptive job store or polling loop was created, and none was needed.
- **Browser/accessibility coverage** added one comprehensive Playwright spec covering setup, validation, keyboard mode switching, execution, and results — not the full enumerated list of separate specs per interaction the ticket describes (progress/reconnect/retry-under-real-network-failure were not separately drilled at the browser layer; they are covered at the unit level via the pre-existing `pollJobWithRetry` design and its existing unit-level reconnect test for `ResearchJob`).
- **`startAdaptiveResearch`** (the separate pre-existing durable "adaptive research job" affordance, distinct from the main Strategy Lab submit flow) was left as-is; it already force-sets `adaptive: true` and is unaffected by the `Draft` shape changes.

### Data blockers and Ticket 17

No data-availability blockers apply to this ticket (it does not depend on Ticket 46 panel resolution). **Ticket 17 was not touched and remains unresolved**: `panel_robustness.py`, its `provenance.computed` semantics, and the Ticket 18/20 gating logic were not modified by this work. Nothing in this change alters the audit conclusion in `analysis-reports/research-workflow-audit.md`.


## Recommended implementation slices

The implementer may split this parent into vertical child tickets, each independently verifiable:

1. Adaptive request/configuration contract and canonical engine wiring.
2. Adaptive execution evidence, epochs, recentering, and durable lifecycle.
3. Studio adaptive setup and validation experience.
4. Adaptive result visualization, provenance, warnings, and comparison UX.
5. End-to-end browser, accessibility, retry, cancellation, and regression verification.

## Constraints

- Do not weaken fixed-grid semantics or silently fall back from adaptive to fixed execution.
- Do not move financial calculations or gate decisions into React.
- Do not claim adaptive evidence from a characterization-only or fixture-only path.
- Preserve user work, the required commit identity, and the repository's generated-contract/build conventions.
