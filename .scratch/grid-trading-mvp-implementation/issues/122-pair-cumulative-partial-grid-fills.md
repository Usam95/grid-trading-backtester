# 122 — Pair cumulative partial grid fills

**Type:** correctness / grid inventory / partial fills

**Blocked by:** None

**Status:** resolved

**Source:** CR-07 Item 5; missed defect found while verifying F7 against local
`main` SHA `399fbf9a5879e25309c69c2be486e634ff4f76e0`.

## Why this ticket exists

When a first partial BUY fill creates a resting paired rung SELL, a later BUY
slice at that rung sees the existing `grid:{rung}` tag and emits no action. The
paired order therefore remains smaller than the cumulative unpaired base
acquired at the rung.

Minimal deterministic strategy reproduction: first BUY slice `0.25` at rung 1
creates SELL `grid:2` qty `0.25`; a second BUY slice `0.15` while that paired
SELL remains open produces no resize or additional paired obligation. Expected
cumulative paired quantity is `0.40`; actual remains `0.25`. The remaining
`0.15` base is unpaired. This can miss later cycle opportunities and prolong
base exposure, but the reproduction does not show profit inflation or an
unbacked sale.

## Acceptance criteria

- [x] After each partial BUY fill, the rung's paired SELL plus explicitly
      tracked pending paired quantity covers cumulative still-unpaired base.
- [x] Prior paired SELL fills are subtracted exactly once; no paired quantity
      is duplicated or silently discarded.
- [x] Preserve the domain's single active rung occupancy; if a resting sell
      must change size, cancel/replace it deterministically.
- [x] Venue minimums and pending untradeable quantity remain visible.
- [x] A regression using slices 0.25 then 0.15 fails against current main and
      proves cumulative coverage of 0.40 after the fix.
- [x] Any engine/matcher behavior change retains exact reference/compiled
      parity in a kernel-forced case.

## Files and verification

- Change: `gridlab/src/gridlab/strategy/grid.py` and only the engine seam needed
  to resize/replace a resting paired order.
- Test: focused strategy/engine regression; do not run broad suites.
- No changes to participation limits, exit policies, or terminal disposal.

## Answer

Partial BUY fills now resize/replace the paired SELL to cover cumulative
unpaired quantity, while subtracting prior paired SELL fills once and
preserving a single active rung order. Venue constraints and pending quantity
remain explicit.

- `python -m pytest gridlab/tests/test_tickets121_124_engine.py gridlab/tests/test_strategy.py::test_long_only_grid_pairs_sell_after_buy -q` — 11 passed.
- `python -m pytest gridlab/tests/test_tickets121_124_engine.py::test_partial_paired_sell_is_subtracted_once_before_a_later_buy_slice -q` — 1 passed.

Implementation is included in `bad3eb9` (`Fix engine replay fill boundaries`).
