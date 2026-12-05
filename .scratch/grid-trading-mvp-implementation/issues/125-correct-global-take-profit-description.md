# 125 — Describe `take_profit_frac` as a global exit

**Type:** correctness / Studio configuration declaration

**Blocked by:** None

**Status:** resolved

**Source:** CR-07 Item 1; confirmed label mismatch in current main.

## Why this ticket exists

The research configuration catalogue calls `grid.take_profit_frac` a
per-rung take-profit offset applied to paired rung exits. The engine instead
places one reduce-only global exit based on the grid upper bound and all
current base holdings. This user-facing description misstates which orders
the parameter affects.

## Acceptance criteria

- [x] Label the field “Global take-profit fraction”.
- [x] Explain that it places an optional reduce-only exit for all base holdings
      at a fraction above the grid upper bound.
- [x] Update increase/decrease help text to describe distance from the upper
      bound.
- [x] Update any generated contract through the established generator only if
      it contains the stale text.
- [x] The focused catalogue assertion fails against the old label and passes
      with the new declaration.

## Files and verification

- Change: `gridlab-studio/backend/research_configurations.py` and its focused
  catalogue test; generated outputs only if the existing build process
  requires them.
- Run only that focused catalogue test; no broad frontend or backend suite.

## Answer

The catalogue now calls `grid.take_profit_frac` “Global take-profit fraction”
and describes its reduce-only exit for all base holdings above the grid upper
bound. The increase/decrease help describes distance from that upper bound.
The checked OpenAPI contracts contain schemas, not dynamic catalogue copy, so
the established OpenAPI generator had no stale text to update.

- `python -m pytest gridlab-studio/tests/test_ticket54_research_configuration.py::test_spot_catalogue_and_backend_owned_input_safety -q` — 1 passed.

Commit: `9a7ef71a16289b7c6fb2aaba87e3fe4cfebcbba9` (`docs: clarify grid execution descriptions`).
