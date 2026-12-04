# 117 — Emit exact canonical grid order decisions for historical and online execution

**Type:** canonical strategy / exact order provenance / historical-online parity

**What to build:** One deterministic, mode-independent strategy decision seam that emits exact, fully provenanced grid order intents for initial placement and ongoing fill reactions. The historical engine and future online Paper runtime must consume the same authoritative decisions without duplicating sizing, filtering, pairing, or rounding policy.

**Blocked by:** 112 — Align canonical paired-cycle obligations with venue-accepted rung prices (resolved). Ticket 115's side-specific price implementation is already merged into the local integration and Azure branches; consume that exact contract at the implementation worktree tip. Ticket 115 is resolved; its merged exact price contract is available to this producer work.

**Blocks:** 108 — Implement isolated ENGINEERING_PAPER runtime, specifically C intent parity, production order placement, accepted-order processing, and Paper economic effects. Ticket 108's existing non-economic connector, context, and recovery work may continue independently.

**Status:** claimed

## Why this ticket exists

Ticket 108's fail-closed criterion requires stopping if only the float-valued historical order path exists. At the Azure checkpoint `ba124e6`, `GridPlanEpoch` v2 has exact, side-specific rung prices and static obligations, but `GridStrategy` still emits float-valued `EngineAction` / `GridOrderIntent` order terms and owns ongoing sizing, filtering, direction, and fill-reaction choices. The runtime has no authoritative source joining those decisions to its exact epoch, rung, allocation, lot, and paired-obligation identities. Converting a historical float after the decision or coding a second strategy in the runtime would not establish parity. See `analysis-reports/azure-infra/reports/ticket108-exact-online-producer-blocker-2026-12-03.md` on `codex/azure-infra`.

Ticket 115 resolved the activation-price discrepancy; it did not create an order producer. Ticket 112's accepted-price and paired-obligation checks remain strict. This ticket supplies the strategy decision source; Ticket 108 separately owns simulated acceptance/fills, SQLite economic persistence, and recovery.

## Required public decision contract

Before implementation, document one chosen public seam and its versioned input/output identity. Prefer evolving the existing canonical/strategy order decision boundary; introduce a new type only when the existing `GridOrderIntent` / `EngineAction` float contract cannot safely carry the exact facts. There must be one source of strategy policy, not one historical and one online implementation.

The producer must take immutable strategy configuration and identity; exact active `GridPlanEpoch` including Ticket 115 directional prices and current venue/fee rules; an ordered, source-identified canonical market or fill cause; and the minimum typed prior state needed for sizing and policy decisions: open managed orders, grid allocation, base/quote holdings, inventory lots, outstanding paired obligations, fee asset/amount, and epoch-transition state. Specify which inputs are needed for bootstrap, initial ladder, and each fill reaction. No absent allocation, lot, accepted-fill, order, or run identity may be inferred from symbol text, price, historical tags, or a default balance.

For each input/state, emit an ordered batch of zero or more exact **requested** order intents, plus explicit no-action/refusal reason where applicable. Each intent must bind a deterministic strategy-intent ID, run/config/epoch identity, rung and paired rung, role/side, exact requested base quantity and price, fixed quote principal or other declared sizing basis, venue-rule/fee-policy identities, causal event/decision, and required origin-order, lot, paired-obligation, and cycle references. Requested intent identity must not depend on a dispatch attempt, reconnect generation, or price alone. Venue-shaped accepted order ID and exact accepted terms are *later* Ticket 108 facts, never invented by this producer. Preserve the market observation's generation identity on its causal evidence, without making reconnect change a stable run or allocation identity.

The decision must be pure and deterministic for the same versioned input and prior-state fingerprint. It must not dispatch, mutate SQLite, book a fill, or grant Paper/Testnet/live authority. A missing, conflicting, stale, unsupported-version, or non-viable input returns an explicit refusal/safety consequence before any executable intent is exposed. Maintain Ticket 115's rule that an inactive activation rung has no initial order; when it later gains a side, use its exact side-specific price. Current `BOOTSTRAP_BUY` has no proven rung: do not synthesize one or exempt it. Either provide real canonical rung provenance from admitted plan evidence, or keep bootstrap placement blocked and document the resulting run limitation.

## Acceptance criteria

- [ ] Define the chosen public decision API, exact numeric representation, schema/version/identity, input ownership, output ordering, refusal states, and migration/replay behavior. Record why it is the single strategy authority and how the historical and online adapters consume it.
- [ ] Produce the initial executable ladder from the admitted exact epoch and explicit allocation/inventory state. Each BUY/SELL uses the correct Ticket 115 directional rung price, exact venue quantity step/minimums and fixed-principal obligation. Inactive rungs create no order; bootstrap without real rung provenance stays blocked.
- [ ] Produce ongoing BUY-fill → paired-rung SELL and SELL-fill → replacement BUY decisions from the same strategy policy. Bind origin order, lot, paired obligation, fee asset/amount, net acquired or released base quantity, backing inventory, and causal event; reject unlinked or over-allocated sells. No price-derived identity or synthetic lot/obligation.
- [ ] Preserve strategy sizing, filter, direction, regime/adaptation, exit, and order-limit choices across equivalent historical and online inputs. Use `ExchangeQuantizer`/canonical plan admission as the price/quantity authority; do not add another rounding algorithm or weaken Ticket 112 exact accepted-price checks.
- [ ] Demonstrate material behavioral parity for one initial placement and a full buy-fill → paired-sell → replacement-buy cycle, including base-fee and quote-fee cases, outer/activation rung, no-action, and epoch-transition cases. Compare exact decisions and provenance, not merely totals or schema shapes. If the historical engine cannot consume the shared decision without changing behavior, report the mismatch and stop rather than add a second online policy.
- [ ] Identical ordered inputs and prior state reproduce byte-stable decision identity and intent order. Changed price/quantity, policy, epoch, causal fill, or allocation produces the appropriate changed decision/identity. Duplicate, reordered, stale, cross-epoch, conflicting, unsupported-version, and missing-provenance inputs fail closed.
- [ ] Keep existing v1 plan/epoch/journal/historical artifacts immutable. New or changed payloads use versioned identities and codecs. Persisted v1 or incompatible active runtime state remains frozen pending explicit reconciliation; no implicit remap, rewrite, or retroactive Research artifact requalification.
- [ ] Preserve canonical exact accounting and paired-cycle invariants. `bind_paired_order_batch` and `AllocationProjection` remain the binding/checking authority after an order is accepted; this producer does not create postings, fees, balances, or completed cycles. Unsupported partial grid fills remain explicit and blocked unless separately specified and proved.
- [ ] Run focused strategy, Ticket 112/115, canonical epoch, allocation, and parity regressions. Record exact commands/results and any intentional historical-output/identity changes. No holdout access, full-panel Search, or formal qualification claim is needed for this prerequisite.

## Red/green behavior seams

1. A deterministic exact initial plan with BUY, SELL, and inactive activation rungs emits only executable, correctly rounded and identified intents; missing allocation or bootstrap rung produces a refusal.
2. An accepted origin BUY fill, including explicit fee asset, produces the correct paired SELL with existing origin/lot/obligation references and exact net inventory; a later SELL fill produces the policy-sized replacement BUY.
3. The same ordered cause/state through historical and online adapters yields identical canonical decision/intent IDs and exact terms. A deliberately different filter, fee asset, fill quantity, or epoch changes the decision where required.
4. Reordered/duplicate/conflicting causes, stale venue rules, mismatched epoch, missing lot/obligation, unsupported partial fill, and unsupported v1 active state expose no new order intent.
5. Serialize/reload/replay the versioned decision; ensure unchanged identities and frozen recovery for incompatible stored state.

## Ownership and integration

Implement in an isolated `codex/` worktree from a verified clean local integration tip; leave active Research worktrees and the primary checkout untouched. Read `AGENTS.md`, `CONTEXT-MAP.md`, Ticket 112/115, the current Ticket 108 contract and report, and relevant domain ADRs. Confirm the global Ticket 117 issue/map copy is present on that worktree before editing. Expected ownership is canonical strategy/order-decision code and focused tests, with the narrow historical adapter required for parity. Do not edit Ticket 108's SQLite runtime, Paper adapter, Binance connector, Operations, Linux release, Azure IaC, or formal research gates in this ticket. Avoid broad strategy rewrites when a deep shared decision seam suffices.

Ticket 108 consumes the exact decision output only after this ticket is integrated and reviewed. It must separately bind simulated Paper accepted terms, eligible aggregate-trade fill evidence, and canonical allocation postings in one SQLite runtime transaction; BBO remains non-liquidity. Do not mark Ticket 108 or Tickets 109–111 complete from this ticket. No live feed, Paper runtime start, exchange credentials/orders, Azure mutation, candidate promotion, or qualification credit is authorized.

## Completion evidence

Before claiming resolution, record the selected API/schema and identity-lifetime decision, changed files, a concrete historical-versus-online intent comparison, exact positive/negative test commands and results, v1 migration/replay treatment, remaining bootstrap/partial-fill limitations, review outcome, and commit/integration SHAs. If full ongoing parity cannot be demonstrated safely, leave this ticket unresolved and provide the smallest specific blocker rather than a static-ladder-only success claim.

## Parity gate checkpoint — 2026-12-03

Three independent `gpt-6-luna` reviews and coordinator source inspection found a material input and identity split before implementation:

- `GridStrategy._maybe_build_and_seed` constructs the historical float `GridPlan` and hashes a separate epoch from float bounds, directional arrays, and bar index (`gridlab/src/gridlab/strategy/grid.py`). `canonical.plan.GridPlanEpoch` hashes exact configuration, observation, decision, venue rules, causation, and plan. Ticket 115 aligns directional prices but does not make these epochs or decisions identical.
- `StrategyContext` exposes candle, account, open orders, fills, and bar index, without the canonical epoch, run/allocation identity, immutable allocation projection, lots, paired obligations, or source-identified cause. `_draft_seed_actions` and `_react_to_fills` apply the historical filter, direction, and sizing policies to that context. SELL-fill replacement sizing is a new policy decision, not a conversion of an existing exact obligation.
- The historical `GridOrderIntent`/`EngineAction` contract carries float order terms and lacks the exact strategy-intent, allocation, lot, obligation, and causal identities required here. `GridProjectionAccounting` owns the allocation projection after engine acceptance/fills; the strategy does not receive its immutable prior-state snapshot. The engine's bootstrap fill also has no rung provenance.
- `api/canonical_translation.py::characterize_legacy_backtest` explicitly lists semantic differences between historical and canonical behavior, including capital envelope, venue rules, and adaptation transitions. Its characterization is evidence of the split, not a shared producer.

The focused baseline command below passed three tests. It verifies existing historical/canonical characterization and Ticket 112/115 accepted-price behavior; it does **not** establish Ticket 117 parity:

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
$env:PYTHONPATH='C:\Users\W4TV5V8\PROJECTS\Codex\.codex-home\worktrees\ticket-115-activation-prices\backtester\gridlab\src'
& 'C:\Users\W4TV5V8\PROJECTS\Codex\backtester\.venv\Scripts\python.exe' -m pytest gridlab/tests/test_canonical_adaptive.py::test_existing_backtest_translation_reports_explicit_semantic_differences gridlab/tests/test_ticket112_venue_quantized_paired_cycles.py::test_venue_quantized_rungs_bind_paired_cycle_obligations_exactly gridlab/tests/test_ticket112_venue_quantized_paired_cycles.py::test_activation_rung_sell_does_not_fill_below_its_side_specific_tick_price -q --tb=short
```

The ticket's explicit stop condition applies to a post-hoc float conversion or a static-ladder-only producer. The smallest architecture decision is whether to introduce an additive exact canonical decision path consumed by a new historical adapter and future Paper, preserving old historical runs and artifacts, or migrate the existing historical strategy to exact decisions with a declared historical-output/identity change. Until that choice is made, no order producer or economic code is written, and no acceptance box is checked. No runtime, public feed, credentials, Azure action, push, or merge occurred.

## Architecture direction — 2026-12-04

The operator authorized the additive exact path recommended above, with Luna subagents and coordinator-owned quality/validation. New exact decisions must be one authoritative policy path for both an opt-in historical adapter and future Paper, while existing historical artifacts retain their prior schema and interpretation. This authorizes Ticket 117 code and focused tests, not Ticket 108 Paper economics, runtime operation, Azure actions, or historical artifact requalification. The full-cycle parity and fail-closed acceptance criteria above remain mandatory; a static ladder alone cannot resolve this ticket.

## Implementation checkpoint — 2026-12-04 (unresolved)

The isolated `codex/ticket-117-exact-canonical-order-decisions` branch implements an additive `gridlab.canonical.order_decisions` v1 seam. An `OrderDecisionInput` binds a v2 exact epoch, immutable `AllocationProjection`, run/allocation/fee policy, explicit initial roles, and a source-identified cause. `decide_initial_orders` and `decide_fill_reaction` return exact requested intents or an explicit refusal. Content identities bind the decision input and each intent; the intent ID is independent of reconnect generation. Decision/intent payload codecs verify identities when loaded. The producer uses the shared exact ExchangeQuantizer price rule and never accepts, fills, posts, or dispatches orders.

An opt-in `BacktestEngine.run(exact_order_decision_provider=...)` exposes its current allocation snapshot to a caller-supplied source/epoch provider. `GridStrategy` consumes only the shared producer in exact mode; the legacy mode and historical v1 artifacts remain unchanged. Exact intents retain the declared fixed quote principal and strategy intent ID through `GridOrderIntent` and canonical allocation accounting. Historical float actions are emitted only after exact round-trip and venue-rule checks. Bootstrap without rung provenance is rejected before the engine changes holdings. Prior-epoch effective orders, partial fills, stale/reordered/conflicting causes, mismatched exact terms, and unsupported policies fail closed.

The focused real-engine scenario accepts an initial BUY, fills it, places an exact paired SELL on the previously inactive activation rung, completes the cycle, and binds a replacement BUY. It covers base-asset and quote-asset BUY fees and compares the historical trace with direct canonical producer decisions from the same captured inputs. A separate test uses the real allocation reducer for paired-order and replacement-order facts. These tests use deterministic local market fixtures; they are not online-runtime or live-feed evidence.

**Do not resolve this ticket or unblock Ticket 108's economic path yet.** The opt-in historical adapter currently admits only validated static-range, fixed-quote, long, BUY-initial, no-filter/no-exit/no-recenter/no-regime policy. It deliberately refuses the regime/adaptation configuration that Ticket 108 ultimately needs. No online adapter consumes the decision contract, and no historical-versus-online side-by-side intent comparison or admitted epoch-transition execution has been proved. A caller-supplied provider still owns exact epoch and source-cause construction. The smallest remaining work is to bind the existing canonical adaptation/epoch-transition policy and cause cursor to both historical and online decision inputs, prove the same full-cycle intent sequence across the two adapters, and extend or explicitly constrain the supported policy matrix without weakening refusals. Ticket 108 remains non-economic until that evidence exists.

Focused verification on the final tree: `pytest` over `test_ticket117_historical_adapter.py`, `test_ticket117_engine_context.py`, `test_ticket117_order_decisions.py`, `test_engine_projection_accounting.py`, `test_ticket112_venue_quantized_paired_cycles.py`, `test_initial_epoch.py`, and `test_engine.py` passed (104 tests); targeted Ruff and `git diff --check` passed. No holdout, full Search, Paper runtime, public feed, credentials, Azure, push, or merge was used. Independent Luna review found the remaining policy/online parity gap and recommended keeping this ticket unresolved.
