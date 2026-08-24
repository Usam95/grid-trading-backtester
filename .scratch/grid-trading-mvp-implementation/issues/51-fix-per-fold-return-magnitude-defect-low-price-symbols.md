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

**Status:** ready-for-agent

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

- [ ] Root cause is identified with the exact code path and defect mechanism (not
      just described as "low unit price causes large numbers").
- [ ] State explicitly whether the defect is in the canonical engine/execution layer
      (affecting any backtest, not just walk-forward) or specific to the
      walk-forward/panel research harness's accounting — this determines the blast
      radius and whether other tickets' evidence (e.g. Ticket 16 single-run walk
      forward evidence for these symbols) is also affected.
- [ ] The fix produces per-fold and per-symbol magnitudes in a plausible range for a
      spot grid strategy (order of magnitude comparable to `BTCEUR`/`ETHEUR` and to
      `stress.combined.flow_adjusted_total_result = 0.219`), verified on real data.
- [ ] A regression test reproduces the defect on a synthetic low-unit-price
      fixture and proves the fix bounds the result — not shape-only.
- [ ] Ticket 44's and Ticket 50's existing fixes/consistency checks are not
      weakened or bypassed.
- [ ] After the fix, the full-scale panel artifact is regenerated once more and
      Ticket 17's nine-gate table is updated with the corrected magnitudes; record
      pass/fail honestly (still expected to fail on structural grounds — do not
      force a pass).
- [ ] No other Ticket 17 gate, or the Ticket 45/46/49/50 plumbing, dataset identity,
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
