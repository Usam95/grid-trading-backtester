# 115 — Preserve side-specific activation-rung prices in canonical grid plans

**Type:** correctness / canonical plan / execution provenance

**What to build:** Retain the logical target of an inactive activation rung and derive its exact executable price when an order side becomes authoritative. Align historical strategy and canonical exact-plan semantics using one tick-rounding authority, versioned identities, and safe replay of existing plans.

**Blocked by:** 112 — Align canonical paired-cycle obligations with venue-accepted rung prices (resolved and integrated).

**Blocks:** No remaining implementation edge: the side-specific price contract is merged. Ticket 108 retains the exact ongoing order-decision and Paper-economic work, tracked separately through Ticket 117.

**Status:** resolved

## Evidence

Ticket 112 follow-up found that `GridStrategy._candidate_plan` rounds an activation level with `side=None`; the initially inactive rung can later become a paired SELL in `_react_to_fills`. Logical target `100.2` on tick `1` becomes scalar `100`, while SELL-side quantization of the target yields `101`. Re-rounding `100` cannot recover the target. Existing `GridOrderIntent.paired_price` and `bind_paired_order_batch` correctly require exact accepted-price equality.

Historical `GridPlan` uses float levels and an epoch identity distinct from `canonical.plan.GridPlanEpoch`, whose `QuantizedRung` stores one exact scalar price. Ticket 108's `RuntimeSeed` uses the latter. A historical-strategy-only fix cannot unblock online execution.

## Acceptance criteria

- [x] Specify whether the canonical plan retains the unquantized logical activation target with derived directional executable prices or stores exact BUY and SELL prices. State when side becomes authoritative; an inactive rung creates no executable bootstrap order.
- [x] Reuse `ExchangeQuantizer` as the sole tick-rounding authority. Prove plan admission and order construction do not independently round or substitute prices.
- [x] A `100.2` logical target on tick `1` yields paired SELL `101`, not `100`; high `100.3` leaves it unfilled. Cover BUY target `100.8` rounding to `100`, aligned ticks, and rules-disabled behavior.
- [x] Preserve exact epoch, rung, origin-order, lot, paired-obligation, accepted-order, and completed-cycle provenance. Retain accounting's strict accepted-price checks; no tolerances or price-derived identities.
- [x] Version any changed `GridPlanEpoch`/`DerivedGridPlan` schema and content identity. Existing v1 plans, journal entries and historical artifacts remain immutable; no silent v1-to-v2 conversion.
- [x] Inspect all `RuntimeSeed`, journal, snapshot and recovery codecs before deciding migration. A persisted v1 active run that cannot safely execute under the revised contract starts frozen pending explicit reconciliation.
- [x] Prove deterministic serialization/replay and identity changes for directional prices, including epoch transition and restart cases.
- [x] Preserve Ticket 112 accepted-price mismatch, computed-zero, native-fee and ledger regressions. Unsupported partial-fill paired-cycle evidence stays explicitly unavailable.
- [x] Run focused engine/canonical/accounting tests and bounded pre-holdout verification only where the existing acceptance contract requires it. Do not inspect holdout values, rewrite historical artifacts, or claim broad requalification.

## Ownership

Likely files: `gridlab/strategy/grid.py`, `gridlab/execution/exchange_rules.py`, `gridlab/canonical/plan.py`, canonical initial-epoch admission, and focused tests. Change `engine/engine.py` only for an evidenced no-substitution guard. Do not relax `accounting/allocation.py` or `engine/projection_accounting.py` checks. Justify each edited file and avoid another rounding algorithm.

Ticket 108 consumes the corrected contract after integration and separately owns the online strategy-to-runtime bridge, Paper accepted terms, persistence and economic effects. Tickets 109–111 retain their existing blockers.

## Completion evidence

Record the schema/identity compatibility matrix, source and test diff, focused commands/results, bounded before/after reproduction, affected historical evidence identities, and integration commit. A strategy-only correction that leaves the canonical exact plan inconsistent does not resolve this ticket.

### Implementation evidence (pending human review)

- Compatibility: `grid-plan/v1` and `grid-plan-epoch/v1` retain their original scalar-price payload and identity namespace. New canonical plans use v2 and bind exact BUY and SELL rung prices alongside each logical target; the active order side selects the executable price. Historical strategy plans retain their v1 default-construction behavior.
- Runtime recovery: persisted active v1 epochs preserve the original initial projection, fingerprint, and seed identity. Reads expose a frozen/interlocked overlay, and dispatch stays blocked pending explicit reconciliation; no implicit v1-to-v2 migration is written.
- Regression: logical target `100.2` at tick `1` resolves to paired SELL `101`; a high of `100.3` leaves it unfilled. Directional BUY rounding, aligned ticks, disabled venue rules, exact accepted-price/accounting checks, and v2 identity/replay/epoch-transition behavior are covered by focused tests. Historical evidence artifacts were not rewritten or requalified; no holdout values were accessed.
- Latest verification after the v1 replay correction: `gridlab/tests/test_ticket21_online_runtime.py` passed (14 tests); Ruff passed for every changed Python source/test file; `git diff --check` passed. The focused canonical, strategy, Ticket 112 accounting, and dependent runtime regression modules also passed earlier in this implementation pass. Integration base: `e2dba3af9e13aa627b6985c7d6a7d958e867d46f`; implementation remains uncommitted pending human review.

### Answer

Ticket 115 is implemented with canonical directional prices and versioned identities. The accepted SELL price for a logical activation target of `100.2` with tick size `1` is `101`; the inactive rung has no bootstrap order, and a high of `100.3` does not fill that SELL. V1 plan/epoch identity remains unchanged. Persisted v1 active runtimes retain the original initial projection and fingerprint while the effective projection freezes dispatch pending reconciliation.

Focused recovery verification used the shared repository Python environment because this isolated worktree has no local `.venv`:

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
$env:PYTHONPATH='C:\Users\W4TV5V8\PROJECTS\Codex\.codex-home\worktrees\ticket-115-activation-prices\backtester\gridlab\src'
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m pytest gridlab/tests/test_ticket21_online_runtime.py -q --tb=short -p no:cacheprovider
```

Result: 14 passed. Ruff and whitespace verification used:

```powershell
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m ruff check gridlab/src/gridlab/canonical/initial_epoch.py gridlab/src/gridlab/canonical/plan.py gridlab/src/gridlab/execution/exchange_rules.py gridlab/src/gridlab/runtime/isolated.py gridlab/src/gridlab/strategy/grid.py gridlab/src/gridlab/strategy/policies/base.py gridlab/tests/_ticket22_fixtures.py gridlab/tests/test_canonical_adaptive.py gridlab/tests/test_initial_epoch.py gridlab/tests/test_ticket112_venue_quantized_paired_cycles.py gridlab/tests/test_ticket21_online_runtime.py
git diff --check
```

Earlier focused regression runs passed for canonical adaptive/initial-epoch behavior, Ticket 112 accepted-price/accounting behavior, epoch transitions, and dependent Ticket 21/22/23/24/27/30 runtime behavior. Verification was bounded to these affected modules; no broad baseline, historical artifact requalification, or holdout inspection was performed. Implementation base: `e2dba3af9e13aa627b6985c7d6a7d958e867d46f`.


### Resolution closeout — 2026-12-03

The operator confirmed the locally merged Ticket 115 implementation may be marked complete. Implementation `6ebe23e2e6945ac30a2fe21077dc61b73c0ed3c9` is an ancestor of integration merge `0e83e823aa1de1cea3313930aeb13d5589502d51` and Azure merge `7f06359210033ede454d936db66e0de44b64338a`. The focused Ticket 112/115, canonical epoch, accounting, and runtime recovery regressions passed during integration; the later Azure price/epoch focused rerun passed. This closes the side-specific activation-price contract only. Ticket 117 owns the exact ongoing strategy decision producer; Ticket 108 retains Paper effects and remains claimed. No remote push, live feed, Paper runtime, or Azure action occurred.
