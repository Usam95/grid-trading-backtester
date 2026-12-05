# 120 — Reject short bootstrap configuration for Spot

**Type:** correctness / Spot configuration invariant

**Blocked by:** None

**Status:** ready-for-agent

**Source:** CR-09, new finding N1; confirmed against local `main` SHA
`399fbf9a5879e25309c69c2be486e634ff4f76e0`.

## Why this ticket exists

`BacktestConfig` rejects Spot leverage and `margin.allow_short`, but it accepts
`BootstrapConfig(base_fraction=.5, side=PositionSide.SHORT)`. On a one-candle
Spot run with initial quote 1000 and open 100, this creates a bootstrap SELL of
5 base without holdings. The ledger opens a short lot and Spot equity ignores
that liability, reporting equity 1500.

Expected: reject the invalid config before a run. Actual: config accepted,
bootstrap SELL 5 @100, base `-5`, final equity `1500`. This is a high-impact
artificial return and directly violates the declared Spot-only/no-short
boundary.

## Acceptance criteria

- [ ] `BacktestConfig` rejects Spot `BootstrapConfig.side=SHORT` with
      `ValueError("SPOT market cannot bootstrap a short position")`.
- [ ] Spot LONG bootstrap remains unchanged.
- [ ] Futures bootstrap behavior remains unchanged.
- [ ] A focused config/engine regression fails before the guard and passes
      afterward.
- [ ] No changes to fill-time exit clamping; Ticket 119 owns that separate
      account-level invariant.

## Files and verification

- Change: `gridlab/src/gridlab/config/config.py`.
- Test: one focused test in the existing configuration or engine test module.
- Run only that test and the smallest directly affected test if necessary.
- No full suites, benchmarks, research replay, or holdout access.
