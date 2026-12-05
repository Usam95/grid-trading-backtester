# 128 — Quantize Spot reduce-only quantities to venue steps

**Type:** correctness / Spot execution / venue quantity rules

**Blocked by:** 119 (resolved; Ticket 119's exit-priority invariant unblocked
venue-step residual handling)

**Status:** resolved

**Owner decision:** Floor Spot reduce-only SELL order and actual matched
quantities to the configured venue step, cap fills at owned base, and preserve
any remainder visibly. Never round up or automatically dispose of a residual.

## Why this ticket exists

Spot base holdings and reduce-only exit orders can be fractional even when the
venue accepts quantities only in configured steps. Rounding up can oversell;
leaving untradeable base implicit can hide retained exposure. A venue-valid
close must preserve both the no-short invariant and the exact residual.

## Acceptance criteria

- [x] With Spot venue rules enabled, reduce-only SELL order and matched
      quantities are floored to the configured step and capped at owned base.
- [x] If step flooring or minimum quantity/notional prevents a fill, create no
      fill, retain the residual, and expose rejection or pending state.
- [x] Keep fractional residuals visible in ledger/results; do not auto-dispose
      or round up.
- [x] Without a configured quantity step, exact-close quantities remain valid.
- [x] Futures and ordinary non-reduce-only orders retain their prior quantity
      behavior.
- [x] Regression coverage proves step-aligned orders/fills, fractional
      residuals, no Spot short, and reference/compiled parity where applicable.

## Files and verification

- `gridlab/src/gridlab/engine/engine.py`
- `gridlab/src/gridlab/strategy/grid.py`
- `gridlab/tests/test_ticket119_128_exit_safety.py`
- No automatic terminal disposal, Futures behavior change, broad replay,
  benchmark, or holdout work.

## Answer

Spot reduce-only sell quantities are floored to the configured venue step at
order and fill time, bounded by owned base. When the remaining quantity cannot
meet venue rules, the engine leaves it visible as residual inventory with
rejection/pending state; it does not round up or auto-dispose. With no step,
exact close quantity is preserved. Futures and ordinary order paths remain
unchanged. Ticket 119 established the Spot exit-priority invariant before this
venue-quantization policy was applied.

- Selected Ticket 128 regression cases — 6 passed.
- Follow-up no-participation and participation-capped regressions — 2 passed.

Implementation commits: `b86074c` (`Quantize Spot reduce-only exits`) and
`42c6af2` (`Quantize Spot reduce-only fills`).
