# 119 — Prevent global exits from overselling Spot holdings

**Type:** correctness / Spot inventory / accounting

**Blocked by:** 123 (resolved; Ticket 123 unblocked exit-priority reservation restoration)

**Status:** resolved

**Owner decision:** Option A — exit priority. Reduce-only Spot SELL fills are
capped at current base holdings; regular SELL reservations that become
unbacked are cancelled deterministically. Ticket 123 must resize partial-fill
reservations before this repair runs.

**Source:** CR-01, F1; confirmed against local `main` SHA
`399fbf9a5879e25309c69c2be486e634ff4f76e0`.

## Why this ticket exists

A global `grid:take` or `grid:stop` can remain open after a paired rung sell
returns Spot base holdings to zero. A later exit fill sells the stale quantity.
The engine bypasses insufficient-base checks for reduce-only orders, `_execute`
does not cap Spot SELL fills to owned base, and the Spot ledger opens a short
lot whose delivery liability is not included in Spot equity.

Minimal reproduction: initial quote 1000, zero fees/slippage, fixed quote 100,
five grid levels 90–110, take-profit fraction .05, and candles
`[(100,100,100,100),(100,100,94,98),(98,101,97,100),(100,101,99,100),(100,116,100,100)]`.
Actual: BUY 1.052631579 @95 on bar 1, paired SELL @100 on bar 2, stale take
SELL @115.5 on bar 4; final base `-1.052631579`, equity `1126.842105`.
Expected Spot final base/equity at close 100: `0` / `1005.263158`.

The return inflation is high when the configured global exit remains
executable after inventory changes. Do not claim every run with an exit
configured oversells; the stale order must survive and later trigger. Shorting
or borrowing is outside the Spot domain.

## Owner decision required before implementation

Choose how exits interact with base reserved for paired rung sells:

- **A:** exit priority. Clamp reduce-only sell fills to current holdings, cancel
  regular sell orders whose base reservations become unbacked, and guard the
  ledger.
- **B:** limit exits to unreserved base. This preserves existing paired sell
  backing but may leave a stop unable to close the reserved portion.
- **C:** fix exit cancellation/resizing in the strategy only. This does not
  establish the account invariant against other strategies or stale orders.

Do not implement Option A until the owner records the choice. If A is chosen,
resize the partially filled order's reservation before restoring reservation
coverage. Ticket 123 is the dependency for that sequence.

## Acceptance criteria

- [x] After the owner choice, no Spot fill can create negative base holdings or
      a Spot short lot.
- [x] The stale-take reproduction and a matching stale-stop case reconcile
      quote, base, fees, and final equity.
- [x] Exit orders are cancelled at zero holdings and resized when holdings
      change, if that is part of the selected policy.
- [x] Any sell reservation made unbacked by an exit is handled deterministically
      under the selected policy.
- [x] Reference and forced-kernel compiled runs agree exactly for affected
      fills, fees, ledger state, and final equity.
- [x] The ledger oversell guard rejects before mutating fees or lots.

## Files and verification

Likely changes: `gridlab/src/gridlab/engine/engine.py`,
`gridlab/src/gridlab/accounting/ledger.py`, and
`gridlab/src/gridlab/strategy/grid.py`; focused engine, ledger, and strategy
tests only. Do not change futures behavior, stop-gap pricing, or Studio
projection-accounting scope. Test in both reference and kernel-forced compiled
paths where the changed matching path applies.

No production code or tests were changed as part of this verification.

## Answer

Implemented with the owner-selected exit-priority policy. Stale global take and
stop fills are capped to owned Spot base, and exit priority deterministically
cancels regular sell orders whose reservations become unbacked. The ledger
rejects an oversell before fees or lots mutate. Ticket 123 was completed first
and unblocked this reservation repair.

- `python -m pytest gridlab/tests/test_ticket119_128_exit_safety.py -q` — 5
  passed before the direct clamp regression was added.
- `python -m pytest gridlab/tests/test_ticket119_128_exit_safety.py::test_reduce_only_spot_sell_fill_is_clamped_to_owned_base -q` — 1 passed.
- Reference and compiled stale-exit cases are covered by
  `test_stale_global_exit_cannot_create_spot_short_and_has_kernel_parity`.

Implementation commit: `7e4901e` (`Prevent Spot exit oversells`). Later venue
step handling is recorded under Ticket 128.
