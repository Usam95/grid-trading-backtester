# 127 — Price gap-through STOP fills from open

**Type:** correctness / execution pricing / reference-compiled parity

**Blocked by:** None

**Status:** resolved

**Owner decisions:** D1 retains the engine's current conservative fill
defaults. For Ticket 127, the owner chose the gap-open reference: for a
triggered gap-through STOP, use `min(stop, open)` for SELL and
`max(stop, open)` for BUY, then apply existing adverse slippage. An intrabar
trigger uses the stop price. This rule is independent of `fill_gaps_at_open`;
STOP_LIMIT and resting-limit gap behavior remain unchanged.

## Why this ticket exists

The engine previously priced every triggered stop-market order from its stop,
even when the candle opened beyond that stop. That understated SELL losses and
BUY costs in gap-through cases. OHLC data supplies the opening observation but
does not prove that the order could execute at that price or that liquidity was
available.

## Acceptance criteria

- [x] Gap-through SELL STOP reference is `min(stop, candle.open)`.
- [x] Gap-through BUY STOP reference is `max(stop, candle.open)`.
- [x] Apply adverse slippage after selecting the reference; intrabar triggers
      use the stop price.
- [x] Stop-gap pricing is independent of `fill_gaps_at_open`; STOP_LIMIT and
      resting-limit gap rules are unchanged.
- [x] Reference and compiled arithmetic have exact fill/economic parity; bump
      `KERNEL_VERSION` to `gridlab-numba-resting-order-match/v4`.
- [x] Focused unit coverage includes SELL/BUY gaps, intrabar, no-trigger,
      `fill_gaps_at_open=False`, and slippage from the selected reference.

## Files and verification

- `gridlab/src/gridlab/execution/fills.py`
- `gridlab/src/gridlab/engine/compiled.py`
- Focused fill and kernel-forced reference/compiled tests.
- No accounting, broad replay, benchmark, holdout, or optimization changes.

## Answer

Implemented the directional gap-open reference in the Python resolver and
compiled kernel, preserving the stop reference for intrabar triggers. The
forced-kernel differential verifies positive `compiled_kernel_calls`, exact
reference/compiled outputs, and expected fill prices. Gap-down SELL proceeds
are lower; gap-up BUY costs are higher. Candle OHLC alone does not establish
available liquidity.

- `python -m pytest gridlab/tests/test_execution.py -q` — 19 passed.
- `python -m pytest gridlab/tests/test_ticket77_compiled_kernel.py::test_gap_open_stop_pricing_has_forced_kernel_reference_parity gridlab/tests/test_ticket77_compiled_kernel.py::test_adversarial_gap_partial_fill_stop_and_fee_path_has_parity gridlab/tests/test_ticket77_compiled_kernel.py::test_kernel_identity_changes_without_changing_economic_fingerprint -q` — 3 passed.

Commit: `5db76eb109bc2d4269f39abb45e07e4ad45f9802` (`fix: price stop gaps from candle open`).
