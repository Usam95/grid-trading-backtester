# 123 — Release reservations for partially filled orders

**Type:** correctness / order reservation / capital availability

**Blocked by:** None

**Status:** ready-for-agent

**Source:** CR-07 Item 3, F7; confirmed against local `main` SHA
`399fbf9a5879e25309c69c2be486e634ff4f76e0`.

## Why this ticket exists

After a partial fill, the engine keeps the full original quote/base reservation
until the order completes. This can reject affordable orders. The effect is a
conservative capacity restriction, not profit inflation.

Reproduction: zero fees/slippage, initial quote 100, resting BUY 1 @90,
50%-volume participation. A gap-down opens at 80 and fills 0.5 @80. At the next
decision, quote balance is 60 and remaining quantity is 0.5. Correct remaining
principal reserve is 45, leaving 15 uncommitted quote. A second BUY 0.2 @50
needs 10 and should be accepted. Current code retains reserve 90 (available
quote -30) and rejects that second order as `insufficient_cash`.

## Acceptance criteria

- [ ] After a partial fill, resize the order's reservation to its unfilled
      quantity before the next decision sees available balances.
- [ ] For a limit order, use its original limit price as the reserve basis; do
      not substitute a later candle's `price_ref`.
- [ ] Spot BUY/SELL reservations track remaining quote/base quantities;
      futures margin reservation tracks remaining notional without changing
      leverage semantics.
- [ ] Keep any modeled fee reserve separate and covered; do not release fee
      coverage needed by the remaining order.
- [ ] The price-improved partial-buy scenario fails before the fix and accepts
      the second order afterward.
- [ ] For a partial regular Spot SELL, update its reservation before any
      exit-driven reservation-coverage repair in Ticket 119.
- [ ] Prove exact reference/compiled parity if the changed execution path is
      kernel eligible.

## Files and verification

- Change: reservation accounting in `gridlab/src/gridlab/engine/engine.py`.
- Test: focused engine regression, with a forced-kernel case only if this
  scenario reaches the kernel.
- No broad suites, benchmarks, research replay, or holdout access.
