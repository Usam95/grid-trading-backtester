# 126 — Correct market-order reference-price documentation

**Type:** documentation / execution semantics

**Blocked by:** None

**Status:** resolved

**Source:** CR-07 Item 2, F7; docstring mismatch confirmed on current main.

## Why this ticket exists

The `gridlab/src/gridlab/execution/fills.py` module docstring says conservative
market orders use the bar open. `BacktestEngine.place_order` executes an
immediate market action at the decision candle's close plus adverse slippage.
The close is known at that strategy callback boundary, so this is not
lookahead; the declaration alone is wrong.

## Acceptance criteria

- [x] Update the market-order docstring to say immediate actions use the close
      of the decision candle plus adverse slippage in either fill mode.
- [x] Do not change execution behavior or fill semantics.
- [x] Verify the updated text against `BacktestEngine.place_order` and remove
      the stale bar-open claim.

## Files and verification

- Change: documentation only in `gridlab/src/gridlab/execution/fills.py`.
- Verification: focused source inspection/grep; no test is required for this
  docs-only correction.

## Answer

The module docstring now says immediate market actions use the decision
candle's close plus adverse slippage in either fill mode. Inspection confirmed
`BacktestEngine.place_order` uses `price_ref = candle.close`; execution behavior
was unchanged.

- `python -m pytest gridlab/tests/test_execution.py -q` — 19 passed.
- Focused source inspection verified the `BacktestEngine.place_order` close reference.

Commit: `9a7ef71a16289b7c6fb2aaba87e3fe4cfebcbba9` (`docs: clarify grid execution descriptions`).
