# 126 — Correct market-order reference-price documentation

**Type:** documentation / execution semantics

**Blocked by:** None

**Status:** ready-for-agent

**Source:** CR-07 Item 2, F7; docstring mismatch confirmed on current main.

## Why this ticket exists

The `gridlab/src/gridlab/execution/fills.py` module docstring says conservative
market orders use the bar open. `BacktestEngine.place_order` executes an
immediate market action at the decision candle's close plus adverse slippage.
The close is known at that strategy callback boundary, so this is not
lookahead; the declaration alone is wrong.

## Acceptance criteria

- [ ] Update the market-order docstring to say immediate actions use the close
      of the decision candle plus adverse slippage in either fill mode.
- [ ] Do not change execution behavior or fill semantics.
- [ ] Verify the updated text against `BacktestEngine.place_order` and remove
      the stale bar-open claim.

## Files and verification

- Change: documentation only in `gridlab/src/gridlab/execution/fills.py`.
- Verification: focused source inspection/grep; no test is required for this
  docs-only correction.
