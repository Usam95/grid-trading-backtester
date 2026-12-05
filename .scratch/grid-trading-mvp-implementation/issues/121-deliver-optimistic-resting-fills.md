# 121 — Deliver optimistic resting-order fills to the next strategy decision

**Type:** correctness / replay orchestration

**Blocked by:** None

**Status:** resolved

**Source:** CR-04, F4; confirmed against local `main` SHA
`399fbf9a5879e25309c69c2be486e634ff4f76e0`.

## Why this ticket exists

In optimistic mode, `BacktestEngine.run` passes an empty `fills_this_bar` to
`on_bar`, then matches resting orders. The resulting resting fills are never
delivered to a later callback. `GridStrategy` therefore buys at a rung but
does not create its paired sell or re-buy.

The deterministic 5-level 90–110 zero-cost run produced a BUY @95 and no
`grid:2` pair in optimistic mode. Conservative mode produced BUY @95 and its
paired SELL @100. Severity is medium and limited to explicitly optimistic
runs; no effect on default conservative evidence was shown.

## Design and acceptance criteria

- [x] Buffer fills created by resting-order matching in optimistic mode and
      deliver each exactly once to the next strategy decision boundary.
- [x] If the final bar has pending resting-match fills, deliver them to
      `on_finish` without adding another callback after the run.
- [x] The invariant covers non-bootstrap resting-match fills only. Immediate
      market fills and fills caused by `on_finish` actions are excluded unless
      a separate callback/event contract is designed.
- [x] Optimistic mode retains its declared same-bar matching bias and one
      `on_bar` callback per candle.
- [x] A regression creates the paired rung sell for the deterministic case
      and fails against current main.
- [x] A focused 12-level 80–120 case forces the compiled kernel and proves
      exact reference/compiled parity.
- [x] Conservative economic fingerprints remain unchanged.

## Files and verification

- Change: optimistic branch and `on_finish` context in
  `gridlab/src/gridlab/engine/engine.py`.
- Test: focused engine regression; compiled parity only where the matcher is
  exercised.
- No full suites, benchmarks, research replay, or holdout access.

## Answer

Optimistic resting-order fills are delivered once to the next strategy callback;
final-bar fills reach `on_finish` without an extra callback. The deterministic
grid pairing regression, final-bar boundary, 12-level forced-kernel parity,
and conservative fingerprint checks are included in the focused engine suite.

- `python -m pytest gridlab/tests/test_tickets121_124_engine.py gridlab/tests/test_strategy.py::test_long_only_grid_pairs_sell_after_buy -q` — 11 passed.

Implementation is included in `bad3eb9` (`Fix engine replay fill boundaries`).
