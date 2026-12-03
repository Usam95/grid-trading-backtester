# 115 — Preserve side-specific activation-rung prices in canonical grid plans

**Type:** correctness / canonical plan / execution provenance

**What to build:** Retain the logical target of an inactive activation rung and derive its exact executable price when an order side becomes authoritative. Align historical strategy and canonical exact-plan semantics using one tick-rounding authority, versioned identities, and safe replay of existing plans.

**Blocked by:** 112 — Align canonical paired-cycle obligations with venue-accepted rung prices (resolved and integrated).

**Blocks:** 108 — Implement isolated ENGINEERING_PAPER runtime, specifically accepted-order and Paper economic effects. Independent no-op ingress and context work may continue.

**Status:** ready-for-agent

## Evidence

Ticket 112 follow-up found that `GridStrategy._candidate_plan` rounds an activation level with `side=None`; the initially inactive rung can later become a paired SELL in `_react_to_fills`. Logical target `100.2` on tick `1` becomes scalar `100`, while SELL-side quantization of the target yields `101`. Re-rounding `100` cannot recover the target. Existing `GridOrderIntent.paired_price` and `bind_paired_order_batch` correctly require exact accepted-price equality.

Historical `GridPlan` uses float levels and an epoch identity distinct from `canonical.plan.GridPlanEpoch`, whose `QuantizedRung` stores one exact scalar price. Ticket 108's `RuntimeSeed` uses the latter. A historical-strategy-only fix cannot unblock online execution.

## Acceptance criteria

- [ ] Specify whether the canonical plan retains the unquantized logical activation target with derived directional executable prices or stores exact BUY and SELL prices. State when side becomes authoritative; an inactive rung creates no executable bootstrap order.
- [ ] Reuse `ExchangeQuantizer` as the sole tick-rounding authority. Prove plan admission and order construction do not independently round or substitute prices.
- [ ] A `100.2` logical target on tick `1` yields paired SELL `101`, not `100`; high `100.3` leaves it unfilled. Cover BUY target `100.8` rounding to `100`, aligned ticks, and rules-disabled behavior.
- [ ] Preserve exact epoch, rung, origin-order, lot, paired-obligation, accepted-order, and completed-cycle provenance. Retain accounting's strict accepted-price checks; no tolerances or price-derived identities.
- [ ] Version any changed `GridPlanEpoch`/`DerivedGridPlan` schema and content identity. Existing v1 plans, journal entries and historical artifacts remain immutable; no silent v1-to-v2 conversion.
- [ ] Inspect all `RuntimeSeed`, journal, snapshot and recovery codecs before deciding migration. A persisted v1 active run that cannot safely execute under the revised contract starts frozen pending explicit reconciliation.
- [ ] Prove deterministic serialization/replay and identity changes for directional prices, including epoch transition and restart cases.
- [ ] Preserve Ticket 112 accepted-price mismatch, computed-zero, native-fee and ledger regressions. Unsupported partial-fill paired-cycle evidence stays explicitly unavailable.
- [ ] Run focused engine/canonical/accounting tests and bounded pre-holdout verification only where the existing acceptance contract requires it. Do not inspect holdout values, rewrite historical artifacts, or claim broad requalification.

## Ownership

Likely files: `gridlab/strategy/grid.py`, `gridlab/execution/exchange_rules.py`, `gridlab/canonical/plan.py`, canonical initial-epoch admission, and focused tests. Change `engine/engine.py` only for an evidenced no-substitution guard. Do not relax `accounting/allocation.py` or `engine/projection_accounting.py` checks. Justify each edited file and avoid another rounding algorithm.

Ticket 108 consumes the corrected contract after integration and separately owns the online strategy-to-runtime bridge, Paper accepted terms, persistence and economic effects. Tickets 109–111 retain their existing blockers.

## Completion evidence

Record the schema/identity compatibility matrix, source and test diff, focused commands/results, bounded before/after reproduction, affected historical evidence identities, and integration commit. A strategy-only correction that leaves the canonical exact plan inconsistent does not resolve this ticket.
