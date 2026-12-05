# 125 — Describe `take_profit_frac` as a global exit

**Type:** correctness / Studio configuration declaration

**Blocked by:** None

**Status:** ready-for-agent

**Source:** CR-07 Item 1; confirmed label mismatch in current main.

## Why this ticket exists

The research configuration catalogue calls `grid.take_profit_frac` a
per-rung take-profit offset applied to paired rung exits. The engine instead
places one reduce-only global exit based on the grid upper bound and all
current base holdings. This user-facing description misstates which orders
the parameter affects.

## Acceptance criteria

- [ ] Label the field “Global take-profit fraction”.
- [ ] Explain that it places an optional reduce-only exit for all base holdings
      at a fraction above the grid upper bound.
- [ ] Update increase/decrease help text to describe distance from the upper
      bound.
- [ ] Update any generated contract through the established generator only if
      it contains the stale text.
- [ ] The focused catalogue assertion fails against the old label and passes
      with the new declaration.

## Files and verification

- Change: `gridlab-studio/backend/research_configurations.py` and its focused
  catalogue test; generated outputs only if the existing build process
  requires them.
- Run only that focused catalogue test; no broad frontend or backend suite.
