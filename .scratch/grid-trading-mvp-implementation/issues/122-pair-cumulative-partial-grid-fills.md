# 122 — Pair cumulative partial grid fills

**Type:** correctness / grid inventory / partial fills

**Blocked by:** None

**Status:** ready-for-agent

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

- [ ] After each partial BUY fill, the rung's paired SELL plus explicitly
      tracked pending paired quantity covers cumulative still-unpaired base.
- [ ] Prior paired SELL fills are subtracted exactly once; no paired quantity
      is duplicated or silently discarded.
- [ ] Preserve the domain's single active rung occupancy; if a resting sell
      must change size, cancel/replace it deterministically.
- [ ] Venue minimums and pending untradeable quantity remain visible.
- [ ] A regression using slices 0.25 then 0.15 fails against current main and
      proves cumulative coverage of 0.40 after the fix.
- [ ] Any engine/matcher behavior change retains exact reference/compiled
      parity in a kernel-forced case.

## Files and verification

- Change: `gridlab/src/gridlab/strategy/grid.py` and only the engine seam needed
  to resize/replace a resting paired order.
- Test: focused strategy/engine regression; do not run broad suites.
- No changes to participation limits, exit policies, or terminal disposal.
