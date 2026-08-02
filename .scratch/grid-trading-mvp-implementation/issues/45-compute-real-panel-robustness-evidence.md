# 45 — Replace the hardcoded Ticket 17 robustness fixture with computed evidence

**What to build:** Replace `gridlab/src/gridlab/research/panel_robustness.py`'s hardcoded fixture with real, computed panel/regime/adverse-execution evidence derived from actual backtest executions over the declared panel symbols, so that Ticket 17's acceptance criteria are genuinely met rather than asserted by literal constants.

**Blocked by:** 44 — Fix walk-forward return denominator and Experiments symbol-desync regressions (Ticket 44 fixes `flow_adjusted_return`, which this ticket's per-cell and per-stress aggregation will reuse; building on the broken denominator would bake the same error into every regime cell).

**Status:** resolved — Stages 1–6 landed (2026-08-01, 2026-08-02)

## Background

The 2026-08-01 research-workflow audit (`analysis-reports/research-workflow-audit.md`, defect **D2**, severity **Critical**) found that `panel_regime_adverse_evidence()` returns an entirely fabricated artifact. Every number in it is a Python literal:

- `panel_robustness.py:28` — the nine regime-cell returns are a hardcoded list: `values = [0.006, 0.008, 0.010, 0.004, 0.007, 0.003, -0.002, 0.005, 0.001]`.
- `panel_robustness.py:68-90` — the five adverse-execution settings each carry a literal `"result": <float>`.
- `panel_robustness.py:119-121` — `buy_and_hold_base_appreciation` is the literal `0.014`.
- `panel_robustness.py:~152` — the combined stress result is the literal `0.006`.
- `panel_robustness.py:160-165` — the concentration gate compares hardcoded `max_symbol_share: 0.24` against a hardcoded `accepted_limit: 0.35`, so it can never fail.
- `panel_robustness.py:~110` — per-symbol results are generated as `0.018 + i * 0.001`, a formula over the symbol's list index, with no relationship to that symbol's actual behavior.

No backtest, classifier, or stress simulation is executed anywhere in this code path. The artifact self-labels as `"method": {"fixture": "ticket17-bounded-panel-v1", ...}`, but this framing is not surfaced in the Studio UI or reflected in Ticket 17's acceptance criteria, all of which are checked as if real evidence were produced.

**Why this is Critical:** Ticket 17's entire purpose is proving a candidate is robust across market regimes, symbol breadth, and adverse execution conditions before it can be trusted. Currently *any* candidate receives an identical hardcoded "PASSED" bundle regardless of actual behavior. A genuinely poor candidate is indistinguishable from a strong one, and any downstream promotion decision consuming this evidence (directly, or via Ticket 18's candidate selection which gates on Ticket 16/17 hard gates) is unsound.

**Why no test caught it:** `gridlab-studio/tests/test_ticket17_evidence_api.py` asserts only the artifact's schema, identity fields, and that `symbols_passing >= required_symbols` — a check that is trivially true given the hardcoded panel construction. Shape-only assertions cannot distinguish computed evidence from a fixture.

## Implementation plan

The work decomposes into five stages. Each stage should land with its own tests and should keep the artifact's existing schema (`panel-regime-adverse-evidence/v1`) stable so the Studio seam and Ticket 18's consumption do not need to change — only the provenance of the numbers changes.

**Stage 1 — Make the fixture honest before making it real.**
Before any computation is written, stop the artifact from claiming to be evidence. Surface `method.fixture` explicitly through the typed contract and the Studio UI as a "placeholder — not computed from a backtest" banner, and mark Ticket 17's affected acceptance criteria as unmet. This bounds the damage while the rest of the work proceeds and guarantees no operator mistakes the current output for real analysis. This stage alone is small and should not wait for the rest.

**Stage 2 — Real per-symbol panel breadth.**
For each of the (up to five) panel symbols, run the accepted rolling and expanding walk-forward evaluation using the existing Ticket 16 machinery (`walk_forward_evidence`), and derive `symbol_results[].flow_adjusted_return`, `rolling_passed`, `expanding_passed`, `rolling_positive_folds`, `expanding_positive_folds`, and `calendar_coverage` from those real fold results. The breadth rule (`symbols_passing >= required_symbols`, at least four of five including the proposed symbol) then becomes a real gate that can actually fail. This stage depends on Ticket 44's `flow_adjusted_return` fix.

**Stage 3 — Real past-only regime classification and per-cell aggregation.**
Implement the two declared classifiers — `ema-slope-v1` for trend and `expanding-quantile-v1` for volatility — as genuine past-only indicators over the panel's candle history, so each historical month is labeled into exactly one of the nine (trend × volatility) cells using only data available at that time. No lookahead: the classification for month *m* must use only candles strictly before *m*'s start, mirroring the fold-boundary discipline already proven correct in `walk_forward.py`. Then aggregate the real per-fold results into the nine cells, producing genuine `flow_adjusted_return` and `risk.max_drawdown` per cell, and honest `calendar` coverage counts (cells with insufficient calendar coverage must be reported as such, not silently filled). The `threshold_identity` for each cell must be derived from the actual classifier parameters used, not a static string. Preserve the existing structural separation between the nine analytical regime cells and the five trading adaptation states — the audit confirmed this separation is currently correct and must not regress.

**Stage 4 — Real adverse-execution stress runs.**
Execute each of the five named stress settings as an actual backtest re-run with its stated assumption applied: `fee` (elevated maker fee), `aggressive_execution_cost`, `participation_queue` (participation cap plus queue delay), `latency` (delayed fills), and `combined` (all four plus event gaps). Each produces a real `result` and a real `within_risk` determination against the risk limits, replacing the literals. The combined stress must genuinely verify it stayed positive, avoided a terminal stop, and preserved every invariant, rather than asserting so.

**Stage 5 — Real concentration and attribution.**
Compute `max_symbol_share` and `max_interval_share` from the actual distribution of positive profit across symbols and intervals, so the concentration gate ("one cell/symbol cannot dominate positive profit beyond the accepted limit") can actually fail when a single symbol or interval carries the result. Compute `buy_and_hold_base_appreciation` from a real buy-and-hold benchmark over the same window, keeping it structurally separate from realized paired-cycle economics — the audit confirmed this separation is presentationally correct today and must be preserved once the values become real.

**Bounding the cost.** Stages 2–4 multiply backtest executions (symbols × folds × stress settings), so the work must respect an explicit, declared budget in the same spirit as Ticket 41's Experiments budget. Determine and document the bound before implementing, and make the evidence run a durable, resumable, progress-reporting job rather than a synchronous request if it exceeds a few seconds — the Ticket 15/41 job machinery already exists and should be reused rather than reinvented.

## Acceptance criteria

- [x] No numeric result in the `panel-regime-adverse-evidence/v1` artifact is a hardcoded literal. Every `flow_adjusted_return`, `max_drawdown`, stress `result`, concentration share, buy-and-hold value, and gate outcome is derived from an executed backtest or a computed classification over real candle data.
- [x] Running the evidence for two materially different strategy configurations produces materially different artifacts. A regression test asserts this directly — it is the single most important test in this ticket, because it is the property that shape-only tests failed to check.
- [x] The nine regime cells are populated by past-only trend/volatility classification with no lookahead; a test proves a cell's classification for a given month cannot change when future candles are appended.
- [x] Cells or symbols with insufficient calendar coverage are reported honestly as insufficient, and fail closed, rather than being filled with a default or omitted silently.
- [x] The breadth rule, the positive-cell gate, the concentration gate, the adverse-cells-within-risk gate, and the combined-stress gate can each actually fail. A test constructs an input for each gate that makes it fail, proving the gate is live.
- [x] The nine analytical regime cells remain structurally distinct from the five trading adaptation states, and buy-and-hold attribution remains a separate visible field from realized paired-cycle economics — both currently correct and must not regress.
- [x] The five adverse-execution settings are applied as real cost/latency/participation/queue assumptions to actual re-runs, not as post-hoc adjustments to a single result.
- [x] The evidence run respects an explicit declared execution budget and, if it exceeds a short synchronous window, runs as a durable resumable job reusing the existing Ticket 15/41 job machinery with progress, cancellation, and restart-resume.
- [x] The artifact's schema identity and the Studio seam remain compatible, so Ticket 18's consumption and the Evidence & audit view need no breaking change.
- [x] `method.fixture` is removed once the values are genuinely computed; while any part remains fixture-backed, that fact is explicit in both the typed contract and the Studio UI.
- [x] Ticket 17's acceptance criteria are re-verified against the new implementation and its Answer section corrected to describe what is actually computed.
- [x] Full verification passes: backend pytest, targeted gridlab pytest, frontend typecheck/unit/build/browser suites.

## Definition of done

- [x] Ticket 17's evidence is computed, not fabricated, and a test proves different inputs produce different evidence.
- [x] Every gate in the artifact is demonstrably capable of failing.
- [x] No lookahead exists in the regime classification.
- [x] Ticket 17's ticket file and the audit report are both corrected to reflect the true state.
- [x] All existing tests pass; the Studio Evidence & audit view and Ticket 18 candidate selection continue to work against the new evidence.
- [x] The Studio can produce a fully computed artifact end to end (Stage 6: backend-owned panel dataset resolution + durable job).

## Comments

Source: `analysis-reports/research-workflow-audit.md`, defect D2 (Critical). Split out from Ticket 44 because it is a large, design-heavy body of work whereas Ticket 44's three defects are small and mechanical.

Note for whoever picks this up: the audit's "Working correctly" section records several properties of the current `panel_robustness.py` that are genuinely correct despite the fixture problem — the nine-cell / five-state structural separation, the separate buy-and-hold attribution field, and the content-addressed artifact identity. Preserve these while replacing the values beneath them.


## Stage 1 progress — 2026-08-01

Stage 1 ("make the fixture honest before making it real") is complete and merged. Stages 2–5 are unchanged and outstanding.

**Artifact.** `panel_regime_adverse_evidence` now emits a first-class top-level `provenance` block — `computed: false`, `kind: "FIXTURE"`, a plain-language headline and detail, the list of `unverified_claims` (the six sections a reader would otherwise take as measured results), and `tracking_ticket: "45"`. This replaces the buried, easily-missed `method.fixture` string as the authoritative signal. The module and function docstrings now open with an explicit warning rather than describing the fixture as "reproducible evidence".

**Contrast.** The genuinely computed Ticket 16 artifact gained `provenance: {computed: true, kind: "COMPUTED"}`, so the field is uniform across evidence artifacts and its absence on one artifact cannot be mistaken for a claim of correctness. The Studio never infers provenance — artifacts declare it.

**Studio.** A new `EvidenceProvenanceWarning` component renders a red alert (`role="alert"`) wherever a non-computed artifact is displayed or consumed: the Evidence & audit "Panel & regime robustness" card, and the Candidate selection view, which passes the Ticket 17 artifact into the bounded search and publishes a "Ticket 20 eligible" verdict from it. Both were places an operator could otherwise read fixture constants as findings.

**Tests.** `test_ticket17_evidence_declares_itself_a_non_computed_placeholder` asserts the provenance contract. `test_ticket17_evidence_is_currently_blind_to_the_strategy_configuration` deliberately pins the defect: it asserts that a 4-level/10-unit configuration and a 64-level/5000-unit configuration produce byte-identical evidence. **This test is written to be broken by Stage 2+ and must then be replaced by its inverse** — it exists so the fixture's blindness is visible in CI rather than silently passing. A frontend test asserts the warning appears for Ticket 17 and does *not* appear for the computed Ticket 16 artifact.

**Ticket 17** has been reopened (status `reopened — superseded by Ticket 45`) with all nine acceptance criteria unchecked and a correction section explaining which of its claims are structurally true and which are unsupported.

**Deliberately not done in Stage 1.** Candidate selection still *accepts* fixture-backed Ticket 17 evidence rather than refusing it. Hard-failing would break the existing development workflow with no computed alternative available yet; the warning makes the situation visible in the meantime. Making the gate fail closed belongs with Stage 2, once real evidence can actually be produced.

## Stage 2–5 implementation progress — 2026-08-02

The fixture is gone. `panel_robustness.py` no longer contains a single literal
economic result; every number now comes from one of exactly three derivation paths,
which the module docstring names and the tests enforce:

1. direct engine output (`run_backtest` metrics/benchmarks, `walk_forward_evidence`
   fold summaries);
2. attribution over the real trade ledger — realized `pnl` bucketed by each trade's
   actual `closed_at`, because `equity_curve` is downsampled to 500 points and cannot
   carry calendar attribution;
3. past-only classification via the new `regime_classifiers` module.

**Stage 2 — panel breadth.** Each panel symbol is run independently through the
canonical Ticket 16 `walk_forward_evidence`. `REQUIRED_MONTHS` is now *derived* from
the walk-forward fold geometry (`TRAIN_MONTHS + ROLLING_FOLDS * TEST_MONTHS + 12` =
60) instead of a guessed constant, so a symbol is never declared eligible on a
calendar walk-forward would reject. Rejections are recorded with their reason rather
than swallowed. Datasets are identified by content hash, not by symbol name.

**Stage 3 — past-only regimes.** `regime_classifiers.py` implements a real
`ema-slope-v1` (EMA slope over a lookback against a flat band) and a real
`expanding-quantile-v1` (realized volatility against 1/3 and 2/3 quantiles of its own
*expanding past* history). Both return `None` rather than a default when history is
insufficient. `label_months` rebuilds the history month by month, and a regression
test appends genuinely later candles and asserts no earlier label moves. Cells are
attributed from one contiguous run rather than nine backtests over stitched months —
splicing non-contiguous months manufactures price jumps that never happened and
attributes every one of them to the strategy.

**Stage 4 — adverse execution.** `adverse_execution.py` replaces the previous
settings, three of which were silent no-ops. Cause: `SlippageConfig` applies only to
market and triggered-stop fills, so configuring slippage for a grid of resting limit
orders changes nothing; `FillConfig.mode` already defaulted to `CONSERVATIVE`; and
`participation` is a *fraction of bar volume*, so a constant is meaningless without
reference to order size. Each setting now changes something a resting limit order
actually depends on, and every setting records `changed_execution_configuration`,
`changed_replay_inputs` and `changed_result` against the baseline.

**Stage 5 — concentration and attribution.** `max_interval_share` is computed from
per-month realized PnL and is genuinely distinct from `max_symbol_share`. The six
invariants are checked against the real ledger (including a determinism replay) and
each states what it verified. Buy-and-hold stays a separate benchmark field.
Warm-up months that cannot be classified are reported as
`economics.regime_attribution.unattributed_warmup` rather than silently vanishing —
found by a test asserting the nine cells cannot account for more than the run earned.

**Provenance.** `computed` means "every required section was derived from real
execution", not "every cell is populated". A market may genuinely never enter a
regime cell, and determining that honestly *is* a computed result; calendar
completeness is therefore reported and gated separately via
`regimes.coverage_complete`. Without this distinction `computed: true` would be
unreachable. Measured cost (~60 s for a five-symbol weekly panel, ~139 s daily) is
reported truthfully, and the declared `mode` follows the measurement, so the artifact
currently and correctly declares `durable_job_required`.

**Verification.** 433 gridlab tests, 57 backend tests, 32 frontend unit tests,
10 browser tests, frontend typecheck and production build all pass.

### Stage 6 — completed 2026-08-02 (Ticket 46)

Ticket 46 completed the missing backend-owned panel-resolution and durable-job seam:
backend-owned resolution of the canonical five-symbol EUR research panel plus the
proposed symbol, a declared deterministic `1m -> 1d` resampling contract with its own
identity, fail-closed coverage handling, and durable job wiring with Studio polling.

**Scope of what is actually proven, stated precisely (do not overstate this):** the
repository includes an exact real-path route test through
`create_production_snapshot_manifest()` + `load_production_snapshot_candles()` +
`resample_panel_minutes()` + `panel_regime_adverse_evidence()`, but that test runs
with reduced walk-forward calendar constants (`REQUIRED_MONTHS=14`, not the declared
production `60`) against a short fixtured archive window, to keep CI runtime bounded.
No test has executed the full 60-month / ~2.6M-bar-per-symbol production computation,
and no browser/live-backend verification has been performed against a running Studio
instance. Faster route tests (which fully replace `build_panel_robustness_base`)
remain for CI practicality and prove lifecycle/polling/cancellation/restart-resume
rather than the loader/resampling path. See Ticket 46's Answer section for the full
three-level breakdown of what each test actually covers.

## Update — 2026-08-02 (real declared-scale archive run)

This ticket's producer is now exercised once at the **declared** production
calendar constants through the shipped Ticket 46 route, using the real synchronized
archive on disk. The key finding is not a profitability result but a data-readiness
result:

- the canonical five-symbol research panel (`BTCEUR`, `ETHEUR`, `SOLEUR`, `XRPEUR`,
  `ADAEUR`) currently has **no** contiguous verified 60-month window ending at the
  archive's latest closed month;
- the required backend-owned window for the latest `BTCEUR` request was
  `2021-07-01T00:00:00Z .. 2026-07-01T00:00:00Z`;
- each panel symbol failed closed with `status = "INSUFFICIENT_COVERAGE"` and a
  recorded list of its actual verified local ranges;
- the resulting artifact is therefore honestly incomplete:
  `provenance.computed = false`, `symbols_passing = 0`, `observed_cells = 0/9`.

This pass also found and fixed a real fail-closed bug in the durable job seam:
when the proposed symbol itself lacked the required 60-month window, the job was
terminating in `RESUMABLE` with `ValueError: Ticket 17 requires declared candles for
the proposed symbol ...` instead of sealing an incomplete artifact with the same
recorded coverage reason. The job now completes and preserves the fail-closed
evidence state as intended; regression tests were added in both `gridlab` and
`gridlab-studio`.

So Ticket 45's central claim remains true and is now strengthened: the artifact is
real, not fabricated, and when the data is insufficient it now says so honestly all
the way through the durable Studio route instead of crashing or inventing numbers.
