# 50 — Fix flow-adjusted/expanding-return aggregation overflow defect

**What to build:** Find and fix the compounding/overflow defect in the per-symbol
`flow_adjusted_return` / `expanding_return` aggregation in
`gridlab/src/gridlab/research/panel_robustness.py` (and, if the same code path is
shared, `gridlab/src/gridlab/research/walk_forward.py`) that produces economically
implausible magnitudes on real data, then re-run the Ticket 17 nine-gate evaluation
so its economic-gate verdict is judged on trustworthy magnitudes.

**Blocked by:** none — Ticket 49 (merged) is the evidence source; this is a bounded
bug-fix ticket, not new plumbing.

**Blocks / enables:** the *magnitude* trustworthiness of Ticket 17 gates #1 (breadth)
and #6 (flow-adjusted total result); does not block Ticket 18/20/21, which already
correctly treat Ticket 17 as not-passing on structural grounds independent of this
defect.

**Status:** resolved (this ticket's scope: cross-fold compounding fix, regression
tests, full-scale re-run, Ticket 17 verdict update. A newly surfaced separate
single-fold defect is tracked as Ticket 51.)

## Background (evidence-backed, from Ticket 49's first genuinely-computed full-scale
run, `analysis-reports/artifacts/ticket49-fullscale-verification.json`)

The real 60-month, five-symbol EUR panel run produced per-symbol
`flow_adjusted_return` / `expanding_return` magnitudes that are not economically
plausible for a spot grid strategy over 5 years:

| Symbol | `expanding_return` (approx.) |
| --- | --- |
| BTCEUR | sane (not flagged) |
| ETHEUR | `1.78e5` |
| SOLEUR | `2.36e16` |
| XRPEUR | `8.27e32` |
| ADAEUR | `4.28e34` |
| `economics.flow_adjusted_total_result.value` (panel aggregate) | `4.36e34` |

By contrast, `stress.combined.flow_adjusted_total_result = 0.219` (a sane order of
magnitude) for what should be a related computation. This strongly suggests the
defect is specific to the panel/expanding-return aggregation path (rolling-fold or
expanding-window compounding, or a repeated-multiplication/overflow bug), not the
underlying trade-level economics, which the stress path computes correctly.

Because `expanding_passed = (expanding_return > 0)` is a simple sign check, these
inflated positive magnitudes did not previously registered as a shape/structural
test failure — they only surfaced once real data replaced the Ticket 45 fixture,
which is exactly the kind of defect the project's shape-only-test policy warns
against.

Ticket 49 deliberately left this unfixed and out of scope (see its final Answer
"Red flag" note): Ticket 49's job was the daily-coverage gate and dataset-identity
plumbing, not the economics calculation, and mixing an economics bug fix into that
ticket would have conflated two unrelated defect classes.

## Investigation starting points

- `gridlab/src/gridlab/research/panel_robustness.py` — per-symbol
  `expanding_return`/`flow_adjusted_return` aggregation across rolling/expanding
  walk-forward folds; look for compounding (multiplicative chaining across folds)
  where an additive or geometric-mean-with-bounds combination was intended, or a
  denominator that can go to zero/near-zero for a low-`initial_cash`-relative
  symbol.
- `gridlab/src/gridlab/research/walk_forward.py` — `_fold_result` and the
  `flow_adjusted_return` calculation fixed for the *single-run* case by Ticket 44
  (denominator/numerator consistency). Check whether the panel path reuses or
  duplicates this and whether Ticket 44's fix was applied to every call site.
  Compare against `stress.combined.flow_adjusted_total_result`'s code path (sane
  magnitude) to isolate exactly which aggregation differs.
- Check for Decimal/float exponent bugs (e.g. compounding a per-fold ratio via `**`
  or repeated multiplication across many folds/regime cells without bounding, or an
  accidental reuse of a cumulative-fee or cumulative-turnover figure as a
  denominator that shrinks toward zero).

## Acceptance criteria

- [x] Root cause of the overflow is identified and documented with the exact
      code path and defect mechanism (not just "clamped" or "capped" away).
- [~] The fix produces economically plausible magnitudes for the *cross-fold
      linking* it targets (verified: 8-fold synthetic panel bounded at `80.0`
      instead of exploding, and real per-symbol exponents dropped from `1e16`-`1e34`
      scale to bounded four/five/six-digit values). **Not fully met on real data**:
      `XRPEUR`/`ADAEUR`/`SOLEUR` still report implausible five/six-figure per-fold
      averages — traced to a separate single-fold defect, not cross-fold linking,
      and tracked as Ticket 51 rather than expanded here (see final Answer update).
- [x] A regression test proves the fix: a synthetic multi-fold/multi-symbol fixture
      that would have produced compounding overflow under the old code produces a
      bounded, plausible result under the new code. Shape-only assertions are
      insufficient — the test must assert a magnitude bound.
- [x] Ticket 44's `initial_cash`/`COMMON_ALLOCATION_USDT` fail-closed consistency
      check is not weakened or bypassed by this fix.
- [x] After the fix, Ticket 49's full-scale artifact (or a fresh equivalent run) is
      regenerated and Ticket 17's nine-gate table is updated with corrected
      magnitudes; record whether gates #1 and #6 change verdict now that the
      magnitudes are trustworthy (they may still fail on structural grounds — do
      not force a pass). (Re-run completed; verdict unchanged 5/9 — see the final
      Answer update and `17-prove-panel-regime-adverse-robustness.md`.)
- [x] No other Ticket 17 gate (#2–#5, #7–#9), Ticket 45/46/49 plumbing, or the
      strict `verified_ranges`/Ticket 19 replay path is touched.

## Test strategy

- Focused unit tests in `gridlab/tests/` for the specific aggregation function(s)
  once identified (likely additions to `test_ticket16_walk_forward.py` and/or
  `test_ticket17_panel_robustness.py`, which already cover the walk-forward and
  panel-robustness paths respectively).
- Do not re-run the full 60-month/5-symbol production computation inside the test
  suite; reuse small synthetic multi-fold fixtures for the regression test, and
  treat the full-scale re-run (if performed) as a recorded evidence artifact like
  Ticket 49's, not a CI test.

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket17_panel_robustness.py -q
```

## Answer

Implemented the bounded bug fix, but did **not** claim the full real-data rerun.

**Root cause.** The overflow was in the shared Ticket 16 aggregation path, not in
dataset identity or the Ticket 49 coverage plumbing. `walk_forward.py`
`_path_summary()` multiplied `(1 + flow_adjusted_return)` across all eight folds to
produce `summary["rolling_primary"]["linked_return"]` /
`summary["expanding_sensitivity"]["linked_return"]`. That was wrong because
`_fold_result()` and the existing reset proof already define each fold as an
independent replay that starts from the same enforced `COMMON_ALLOCATION_USDT = 250`
allocation. Multiplying those fold returns fictitiously reinvested one reset fold's
profit into the next reset fold, which is exactly how panel-symbol magnitudes blew
up. `panel_robustness.py` then surfaced those inflated summary values as each
symbol's `flow_adjusted_return` / `expanding_return`, and the panel aggregate
summed them across symbols.

**Fix.** `gridlab/src/gridlab/research/walk_forward.py` now aggregates reset-fold
returns additively on the common allocation via `_fixed_allocation_summary()` and
computes the annualized figure from elapsed months on that same fixed-allocation
basis. The historical field names are retained for compatibility, but they no longer
compound across reset folds. Ticket 44's fail-closed
`initial_cash == COMMON_ALLOCATION_USDT` check remains intact and unchanged.

**Regression proof.**

- `gridlab/tests/test_ticket16_walk_forward.py` now proves eight synthetic reset
  folds with `flow_adjusted_return = 2.0` each aggregate to `16.0`, not the old
  compounded `6560.0`.
- `gridlab/tests/test_ticket17_panel_robustness.py` now proves a synthetic
  five-symbol panel built from that same eight-fold pattern stays bounded at
  `economics.flow_adjusted_total_result.value == 80.0` (and `< 100.0`) instead of
  exploding into compounding magnitudes.

**Verification run.**

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket17_panel_robustness.py -q
```

Result: **40 passed**.

**Not completed here.** I did **not** run the 60-month full production artifact
regeneration or re-evaluate Ticket 17's nine gates in this environment/time budget.
So the code fix and regression tests are complete, but the real-data artifact and
gate-verdict update remain a follow-up step before this ticket can be called fully
resolved.

## Update — 2026-08-24 (full-scale re-run completed; ticket closed with an honest residual finding)

Re-ran the full 60-month, 5-symbol production panel against the corrected code
(fresh DB, `analysis-reports/artifacts/ticket50-fullscale-verification.json`,
proposed `BTCEUR`, wall clock 1199 s, `provenance.computed = true`). Ticket 17's
nine-gate table was updated in `17-prove-panel-regime-adverse-robustness.md` — the
verdict is unchanged (5/9, not passing), but every magnitude affected by the fixed
bug shrank from `1e16`-`1e34`-scale to bounded four/five/six-digit values (e.g.
`ADAEUR` `4.28e34 → 185,557.45`; panel `flow_adjusted_total_result` `4.36e34 →
306,864.23`), and `concentration.max_symbol_share` fell from `0.981` to `0.605`
(still over the `0.35` limit, so gate #5 still fails, honestly). Gate #6's
`positive_realized_paired_cycle_evidence.value = -16.55` is byte-identical
before/after, confirming it was never affected by the bug (it is computed from the
real trade ledger, not the buggy aggregation) — a useful cross-check that the fix
did not disturb anything it should not have.

**Residual finding (this ticket's fix is confirmed correct and complete for the
cross-fold linking defect it targeted, but does not fully resolve "economically
implausible magnitudes"):** `XRPEUR`/`ADAEUR`/`SOLEUR` still report
five/six-figure `expanding_return` values (e.g. `XRPEUR = 119,872.09` over just
8 total folds, i.e. ~15,000 average return *per single fold* on the 250 USDT
allocation). Since folds are now summed additively (not compounded), this cannot be
a cross-fold linking defect — it must be a single-fold execution/computation defect
specific to certain symbols (roughly inverse to unit price), separate from what this
ticket fixed. Opened as Ticket 51
(`51-fix-per-fold-return-magnitude-defect-low-price-symbols.md`) rather than
expanded here, since it is a different code path (single-fold economics, not
cross-fold aggregation) and this ticket's own acceptance criteria (fix the
compounding/overflow defect; regression-test it; re-run and record Ticket 17's
verdict) are all genuinely met.

**Status:** resolved for this ticket's exact scope (the confirmed cross-fold
compounding/overflow defect). The full-scale re-run and Ticket 17 verdict update are
done. The newly surfaced single-fold magnitude defect is intentionally out of this
ticket's scope and tracked separately as Ticket 51.
