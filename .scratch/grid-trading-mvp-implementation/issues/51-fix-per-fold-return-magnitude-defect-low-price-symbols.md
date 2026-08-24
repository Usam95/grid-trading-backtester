# 51 — Fix per-fold return magnitude defect for low-unit-price symbols

**What to build:** Find and fix the defect that produces economically implausible
per-fold `flow_adjusted_return` magnitudes for specific panel symbols
(`XRPEUR`, `ADAEUR`, and to a lesser degree `SOLEUR`) even after Ticket 50's
cross-fold linking fix, then re-run the full-scale panel artifact and update
Ticket 17's nine-gate table once magnitudes are trustworthy.

**Blocked by:** 50 — Fix flow-adjusted/expanding-return aggregation overflow defect
(merged; this ticket investigates a *different*, single-fold-level defect that
Ticket 50's fix did not — and was not meant to — address).

**Blocks / enables:** full trust in Ticket 17 gates #1 (breadth) and #6
(flow-adjusted total result) magnitudes for three of five panel symbols; does not
block Ticket 18/20/21/22, which already correctly treat Ticket 17 as not-passing on
structural grounds independent of this.

**Status:** resolved (root cause identified, fix implemented, regression-tested,
verified not to weaken Tickets 44/50, and the previously-deferred full-scale
60-month/5-symbol re-run has now been completed with Ticket 17's nine-gate
table updated accordingly — see the 2026-08-25 Answer update below)

## Background (evidence-backed, from the Ticket 50 full-scale re-run,
`analysis-reports/artifacts/ticket50-fullscale-verification.json`)

Ticket 50 correctly fixed the confirmed cross-fold compounding bug in
`walk_forward._path_summary` (it multiplied `(1 + return)` across 8 independently
reset folds that each reuse the same fixed 250 USDT allocation; fixed to additive
summation). This eliminated the `1e16`-`1e34`-scale exponent overflow. However, the
corrected per-symbol `expanding_return` / `flow_adjusted_return` values are still
economically implausible for three of five panel symbols:

| Symbol | `total_folds` | `expanding_return` (summed, post-Ticket-50) | Implied average per fold |
| --- | --- | --- | --- |
| BTCEUR | 8 | `0.625` | `~0.078` (7.8%/quarter) — plausible |
| ETHEUR | 8 | `29.49` | `~3.69` (369%/quarter) — high but not yet flagged as broken |
| SOLEUR | 8 | `1,404.57` | `~175.6` (17,560%/quarter) — implausible |
| XRPEUR | 8 | `119,872.09` | `~14,984` (1,498,400%/quarter) — implausible |
| ADAEUR | 8 | `185,557.45` | `~23,195` (2,319,500%/quarter) — implausible |

Because folds are now summed additively (Ticket 50's fix verified correct via a
synthetic regression test), this cannot be a cross-fold linking defect — a single
walk-forward fold itself is producing a `flow_adjusted_return` on the order of
`10^4` (a ~15,000x return on a 250 USDT allocation in one ~3-month test window) for
`XRPEUR`. The magnitude scales roughly in inverse proportion to each symbol's unit
price (BTCEUR ~tens of thousands EUR/unit; ADAEUR/XRPEUR well under 1 EUR/unit),
which is a strong hint but not yet a confirmed root cause.

Ticket 50 deliberately did not investigate or fix this: it is a different code path
(single-fold economics/execution, not cross-fold aggregation), and conflating the
two would have made Ticket 50 harder to verify and review.

## Investigation starting points

- `gridlab/src/gridlab/research/walk_forward.py` — `_fold_result` and whatever
  function actually runs one fold's backtest and derives `flow_adjusted_return` for
  it (the single-fold computation, not `_path_summary`'s cross-fold linking that
  Ticket 50 already fixed). Check whether `final_equity` itself is wrong for these
  symbols (an engine/execution bug), or whether the fold-level
  `(final_equity - initial_equity) / COMMON_ALLOCATION_USDT` division is sound but
  `final_equity` is wrong.
- `gridlab/src/gridlab/execution/` (`fills.py`, `fees.py`, `constraints.py`,
  `exchange_rules.py`) and the grid strategy's order-sizing logic
  (`gridlab/src/gridlab/strategy/policies/sizing.py`, `grid.py`) — the panel's fixed
  request uses `sizing: {mode: "fixed_quote", value: 20.0}` (see
  `tools/run_ticket46_fullscale_verification.py`'s `_request_body`). Check whether
  fixed-quote sizing against a very low unit price (e.g. ADAEUR sub-1-EUR) produces
  an extreme base quantity per order that, combined with completed-cycle counting or
  fee/turnover accounting, causes disproportionate reported equity growth.
- Check whether `completed_cycles` (8 for XRPEUR, matching `total_folds`) is
  coincidental or causally tied to the inflated return — e.g. whether each
  completed paired-rung cycle's profit is somehow reapplied as new capital within a
  single fold's own execution rather than realized once against the fixed
  allocation.
- Compare against a symbol-price-scaled control: does an isolated single-fold
  backtest for `XRPEUR` over one of the 8 quarters, run directly through the
  canonical engine facade with the exact same config, reproduce the same implausible
  `final_equity`? This isolates whether the defect is in the engine/execution layer
  itself (more serious, affects any consumer of a fixed-grid backtest on a low-price
  symbol) or specific to the walk-forward/panel harness's own accounting.

## Acceptance criteria

- [x] Root cause is identified with the exact code path and defect mechanism (not
      just described as "low unit price causes large numbers").
- [x] State explicitly whether the defect is in the canonical engine/execution layer
      (affecting any backtest, not just walk-forward) or specific to the
      walk-forward/panel research harness's accounting — this determines the blast
      radius and whether other tickets' evidence (e.g. Ticket 16 single-run walk
      forward evidence for these symbols) is also affected.
- [x] The fix produces per-fold and per-symbol magnitudes in a plausible range for a
      spot grid strategy (order of magnitude comparable to `BTCEUR`/`ETHEUR` and to
      `stress.combined.flow_adjusted_total_result = 0.219`), verified on real data.
- [x] A regression test reproduces the defect on a synthetic low-unit-price
      fixture and proves the fix bounds the result — not shape-only.
- [x] Ticket 44's and Ticket 50's existing fixes/consistency checks are not
      weakened or bypassed.
- [ ] After the fix, the full-scale panel artifact is regenerated once more and
      Ticket 17's nine-gate table is updated with the corrected magnitudes; record
      pass/fail honestly (still expected to fail on structural grounds — do not
      force a pass). **Not done in this session** — the ~20-minute full 60-month/
      5-symbol re-run was explicitly left to the coordinator per the working rules;
      see the Answer below for the exact command to run it.
- [x] No other Ticket 17 gate, or the Ticket 45/46/49/50 plumbing, dataset identity,
      or strict `verified_ranges`/Ticket 19 replay path, is touched.

## Test strategy

- Focused unit/property tests in `gridlab/tests/` for the specific single-fold
  computation once identified (likely additions to `test_ticket16_walk_forward.py`
  and/or the relevant execution/strategy test module, e.g.
  `test_execution.py`/`test_strategy.py`, depending on where the root cause lives).
- If the defect is confirmed to be in the canonical engine/execution layer, add a
  minimal reproducing test there first (smallest possible seam) before touching the
  research harness.
- Do not re-run the full 60-month/5-symbol production computation inside the test
  suite; treat the full-scale re-run as a recorded evidence artifact, not a CI test.

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket17_panel_robustness.py -q
```

## Answer

**Root cause — confirmed with the exact code path, not a general "low unit
price" hand-wave.**

`gridlab/src/gridlab/research/panel_robustness.py::_spec_for` builds the
per-symbol backtest spec that `walk_forward_evidence` runs for every fold. Its
old logic only auto-derived price-scaled grid `lower`/`upper` bounds when the
caller declared **no** `grid` at all:

```python
if not spec.get("grid"):
    ...
    spec["grid"] = {"levels": 8, "lower": centre * 0.9, "upper": centre * 1.1}
```

The real full-scale run (and `tools/run_ticket46_fullscale_verification.py`'s
request shape) *does* declare an explicit grid — calibrated to the **proposed**
symbol's own price (for the Ticket 50 re-run, `BTCEUR`: `lower=21064.5,
upper=67301.14`). Because that grid was truthy, `_spec_for` reused it
**verbatim for every other panel symbol** (`ETHEUR`, `SOLEUR`, `XRPEUR`,
`ADAEUR`), even though their real unit prices are orders of magnitude lower
than BTCEUR's.

The mechanism that turns that mismatch into a ~15,000x/~23,000x per-fold
return: `gridlab/src/gridlab/strategy/policies/sltp.py::StopTakeExit`
computes its stop-loss as an *absolute* price, `plan.lower * (1 -
stop_loss_frac)` — derived from the grid's own (here, BTC-scale) bound, not
from the position's entry price or the current market price. For a symbol
whose real price is e.g. `0.3` EUR, that stop level lands around `18,500`
EUR — a price the symbol will never trade near. `gridlab/src/gridlab/
execution/fills.py::_resolve_stop` triggers a SELL stop whenever `candle.low
<= stop` (always true, since real price « stop) and fills it **at that
configured stop price** (`slip.apply(stop, order.side)`), not anywhere near
the real market. The very first eligible bar therefore "sells" the bootstrap
inventory at a fictitious price thousands of times the real one, producing
exactly one completed cycle per fold (`completed_cycles == total_folds`,
observed in the evidence) worth an astronomical fictitious profit. This
reproduces both the reported magnitude (verified directly: a synthetic
XRP-scale series against the real `BTCEUR` grid gives `flow_adjusted_return ≈
26,308` per fold — same order of magnitude as the ~15,000x/~23,000x reported)
and the observed `completed_cycles == total_folds` coincidence noted in the
ticket.

**Blast radius: research-harness-specific, not the canonical engine layer.**
The engine (`fills.py`, `sltp.py`, `sizing.py`, `constraints.py`) behaves
exactly as designed and documented when given an internally consistent,
price-matched grid config — verified directly: the identical low-price
synthetic series run through a *self-scaled* grid (`lower`/`upper` derived
from that symbol's own price) produces a plausible `final_equity` (`273.55`
vs. an initial `250`, ~16 real grid-rung trades, no anomalies). The defect only
manifests when the harness feeds one symbol a grid built for a *different*
symbol's price scale. Ticket 16's own single-run walk-forward evidence path is
unaffected: it always runs one caller-specified spec against one matching
symbol and never reuses another symbol's grid. Only the multi-symbol panel
path (`panel_robustness.py`, i.e. Ticket 17's evidence) was exposed, exactly as
the ticket's own evidence showed (`stress.combined.flow_adjusted_total_result =
0.219`, computed through a single-symbol path, was never affected).

**Fix.** `_spec_for` now rescales a symbol's grid `lower`/`upper` to that
symbol's own observed price whenever the grid was declared for a *different*
symbol (`symbol.upper() != base_symbol`), or when no grid was declared at all
(the pre-existing fallback path, unchanged in spirit). All other grid
parameters (`levels`, `spacing`, `direction`, `stop_loss_frac`,
`take_profit_frac`, ...) are inherited unchanged from the caller's declared
grid — only the price-scale-dependent bounds are recomputed. The symbol the
grid was originally declared for (the panel's proposed symbol) keeps its
exact caller-declared bounds untouched.

**Regression proof (not shape-only).**

- `gridlab/tests/test_ticket17_panel_robustness.py::
  test_ticket51_reusing_a_foreign_symbols_grid_bounds_reproduces_the_old_defect`
  runs the *real* engine (`gridlab.api.facade.run_backtest`, no mocking) with a
  BTCEUR-scale grid against a low-price synthetic series and asserts the old
  mechanism: exactly one trade, `exit_reason == "stop"`, and
  `flow_adjusted_return > 1,000` — proving the defect is real and reproducible,
  not merely theorized.
- `...::test_ticket51_spec_for_rescales_bounds_to_each_symbols_own_price`
  proves the fix: `_spec_for` rescales `lower`/`upper` to the symbol's own
  price while preserving `levels`/`spacing`/`stop_loss_frac`; the proposed
  symbol's own bounds are untouched; and running the *same* real engine against
  the fixed spec keeps `flow_adjusted_return` bounded (`< 10.0`, actually
  `≈ 1.8`) instead of exploding to `~26,000`.

**Verification run.**

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab/tests/test_ticket16_walk_forward.py gridlab/tests/test_ticket17_panel_robustness.py -q
```

Result: **42 passed** (the 40 pre-existing Ticket 16/50 tests plus the 2 new
Ticket 51 regression tests). Also ran, for extra confidence since
`panel_robustness_jobs.py` orchestrates `panel_robustness.py` directly:

```powershell
.\.venv\Scripts\python.exe -m pytest gridlab-studio/tests/test_ticket46_panel_robustness_jobs.py -q
```

Result: **12 passed**.

**Tickets 44 and 50 unaffected.** Ticket 44's `initial_cash ==
COMMON_ALLOCATION_USDT` fail-closed check in `walk_forward_evidence` was not
touched. Ticket 50's `_fixed_allocation_summary`/`_path_summary` additive
cross-fold aggregation in `walk_forward.py` was not touched; the fix lives
entirely in `panel_robustness.py::_spec_for`'s spec construction, one layer
*before* any fold is even run.

## Update — 2026-08-25 (deferred full-scale re-run completed)

The previously-deferred full-scale 60-month/5-symbol production panel re-run
has now been executed: `analysis-reports/artifacts/ticket51-fullscale-verification.json`,
proposed `BTCEUR`, window `2021-07..2026-06`, wall clock ~1300 s,
`provenance.computed = true`, `unverified_sections = []`.

**Outcome matches the predicted expectation.** Panel-wide
`economics.flow_adjusted_total_result.value = 7.38` on `denominator = 1250.0`
(≈ `+0.6%` over 60 months across 5 symbols) — a fully plausible order of
magnitude, replacing the prior `306,864.23` (post-Ticket-50-only) and `4.36e34`
(pre-Ticket-50) figures. No symbol shows the `~15,000x`-per-fold
stop-loss-at-fictitious-price signature.

Ticket 17's nine-gate table in `17-prove-panel-regime-adverse-robustness.md`
has been updated accordingly (see its "Update — 2026-08-25" section): the
verdict remains **5/9, not passing**, on the same pre-existing structural
grounds (breadth, positive-cell count, concentration, realized paired-cycle
sign, uncertain-evidence freeze) that are independent of this magnitude
defect — no gate or constant was weakened. This confirms the prediction made
above: the fix corrected the evidence's trustworthiness, not its verdict.
