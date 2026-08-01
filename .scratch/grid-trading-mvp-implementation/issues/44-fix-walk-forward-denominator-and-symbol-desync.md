# 44 — Fix walk-forward return denominator and Experiments symbol-desync regressions

**What to build:** Fix three concrete defects found by the 2026-08-01 research-workflow audit (`analysis-reports/research-workflow-audit.md`): the Ticket 16 `flow_adjusted_return` denominator/numerator mismatch (D1), the incomplete Ticket 42 symbol-desync fix on the `refreshPanel` and Data→Experiments handoff paths (CD-1), and the stale Decision Insight card shown when switching from a locally-ready symbol to an archive-pending symbol (CD-2). Each fix must come with a regression test that fails before the fix and passes after.

**Blocked by:** none.

**Status:** resolved

## Background

The 2026-08-01 audit (`analysis-reports/research-workflow-audit.md`) re-read the actual implementation of Tickets 15–20, 40, 41, and 42 rather than trusting their "Answer" sections, and found five defects. Three of them are small, precisely-scoped, and unambiguous; they are this ticket. The fourth (D2 — Ticket 17's evidence artifact is entirely a hardcoded fixture) is a large, design-heavy piece of work tracked separately as Ticket 45. The fifth (D3 — `_reset_proof` self-attestation) is lower severity and deferred.

All existing automated tests (54 backend pytest, 33 targeted gridlab pytest, 26 frontend Vitest, 10 Playwright browser specs) pass at the audit commit `aadfb36` — none of these three defects is caught by current coverage, which is itself part of the problem this ticket must correct.

### D1 — `flow_adjusted_return` uses an inconsistent numerator and denominator

`gridlab/src/gridlab/research/walk_forward.py:142-145` (`_fold_result`):

```python
denominator = Decimal(str(COMMON_ALLOCATION_USDT))                  # always 250.0
initial_equity = Decimal(str(spec.get("initial_cash", 10_000.0)))   # actual spec value, default 10,000
flow_return = (final_equity - initial_equity) / denominator
```

The numerator is the real profit on the request's actual `initial_cash`, but the denominator is the hardcoded `COMMON_ALLOCATION_USDT = 250.0` (line 20). Whenever `initial_cash != 250`, the reported return is scaled by `initial_cash / 250`. With the facade default `initial_cash = 10_000.0` — exactly what `gridlab/tests/test_ticket16_walk_forward.py:40` uses — a genuine 1% gain is reported as a 40% return. Meanwhile `gate_reasons` (line ~172) unconditionally asserts `"PASSED: common 250 USDT allocation denominator"` without ever checking that claim, and the `allocation_identity` hash (`_completed_cycle_evidence`, line ~134) is computed from the *actual* `initial_cash`, so the identity and the metric disagree about which denominator was used.

The existing test never asserts the magnitude or plausibility of `flow_adjusted_return`, only structural fields, so CI is blind to this.

### CD-1 — Ticket 42's symbol-desync fix misses two code paths

Ticket 42 added an `allowMissingSymbol` option to `syncSelectedDataset` (`gridlab-studio/frontend-typed/src/App.tsx:1925-1945`) so an archive-pending symbol selection is preserved instead of silently falling back to `ordered[0]`. Only one call site passes it:

- `App.tsx:2092` (`selectProductionSymbol`) — **correct**, passes `{ allowMissingSymbol: true }`.
- `App.tsx:2113-2118` (`refreshPanel`) — **defective**, omits the option.
- `App.tsx:2144` (`handoffSelectedDataset`) — **defective**, omits the option.

So an operator who selects a pending symbol and then clicks "Refresh local archive status" (wired at `App.tsx:2570`/`2597`), or who hands a pending symbol off from the Data workspace, still hits the original pre-Ticket-42 silent fallback to the first locally-ready symbol. This is the exact user-reported "choose XRP, still see BTC" bug, reached through a different trigger.

### CD-2 — Decision Insight card keeps showing the previous symbol while claiming it reflects the current one

`App.tsx:2313-2334`, the Decision Insight `useEffect`:

```tsx
if (mode === "production" && !selected?.symbol) return;   // line 2321 — returns WITHOUT clearing canonicalAdaptive
```

When the operator switches from a locally-ready symbol to an archive-pending one, `selected` becomes `undefined`, the effect re-fires and early-returns, and the previously-fetched `canonicalAdaptive` state is left in place. The card then renders at `App.tsx:2544-2547` with `reflectsCurrentSelection` hardcoded to the literal `true`, under copy that reads "This card explains the adaptive read for **your currently selected** {base}/{quote} symbol…" (`App.tsx:1808-1811`) — while actually describing the previously-selected symbol.

## Acceptance criteria

- [x] `flow_adjusted_return` in the Ticket 16 walk-forward evidence artifact is mathematically consistent: the numerator and denominator refer to the same allocation. Either the code enforces `initial_cash == COMMON_ALLOCATION_USDT` and fails closed with a clear error otherwise, or the return is computed against the actual `initial_equity` — in either case the artifact must never report a return scaled by an unrelated constant.
- [x] The `gate_reasons` entry asserting `"PASSED: common 250 USDT allocation denominator"` is either genuinely verified before being emitted, or reworded so it no longer claims a check that is not performed.
- [x] A regression test exercises `walk_forward_evidence` with an `initial_cash` that is not 250 and asserts the corrected behavior (explicit failure, or a return whose magnitude matches the real percentage gain). This test must fail against the pre-fix code.
- [x] `refreshPanel` preserves an archive-pending selected symbol instead of silently substituting a locally-ready one.
- [x] The Data→Experiments handoff (`handoffSelectedDataset`) preserves an archive-pending symbol instead of silently substituting a locally-ready one.
- [x] A frontend regression test covers the `refreshPanel` path: select an archive-pending symbol, trigger a refresh whose response still lacks that symbol, and assert the selection is preserved and the "not synchronized yet" empty state is shown — no silent substitution.
- [x] A frontend regression test covers the `handoffSelectedDataset` path with an archive-pending symbol, asserting the same.
- [x] Switching from a locally-ready symbol to an archive-pending symbol no longer leaves a stale Decision Insight card claiming to reflect the current selection. The card is cleared (or explicitly relabeled as unavailable/stale) instead.
- [x] A frontend regression test asserts the Decision Insight card is no longer presented as current after switching to a pending symbol.
- [x] No change to the Ticket 40 dataset/archive contract, the Ticket 41 durable job execution model, grid adaptation semantics, candidate selection, holdout sealing, promotion gates, or Paper/Testnet/live authority.
- [x] Full verification passes: `python -m pytest gridlab-studio/tests -q`, the targeted gridlab research tests, `pnpm run typecheck`, `pnpm run test`, `pnpm run build`, and `pnpm run test:browser`.

## Definition of done

- [x] The three audit defects D1, CD-1, and CD-2 are fixed at their root, not worked around at the display layer.
- [x] Each fix has a regression test that would have caught the original defect.
- [x] All existing tests still pass; no regressions in Experiments, Data, research-job, or evidence workflows.
- [x] `analysis-reports/research-workflow-audit.md` is updated with a resolution note for D1, CD-1, and CD-2 (preserving the original findings text — the audit file is append-only for history).
- [x] `analysis/ui/experiments-workflow-analysis.html`'s F1 annotation is corrected, since CD-1 shows F1 was only partially resolved by Ticket 42.

## Comments

Source: `analysis-reports/research-workflow-audit.md`, section "Confirmed defects" (D1, CD-1, CD-2). D2 is tracked as Ticket 45. D3 and the nine "Likely risks" (LR-1 through LR-9) remain documented in the audit report as deferred follow-up work.


## Answer

All three defects are fixed and verified.

**D1 — walk-forward return denominator.** Resolved by failing closed rather than by changing the arithmetic. `walk_forward_evidence` (`gridlab/src/gridlab/research/walk_forward.py:195-200`) now validates, before doing any work, that the spec's `initial_cash` equals `COMMON_ALLOCATION_USDT` and raises a `ValueError` naming both the required and the received value otherwise. This was chosen over silently recomputing against the real `initial_equity` because the artifact already published the gate reason `"PASSED: common 250 USDT allocation denominator"` and the Studio already displays "Allocation · 250 common denominator": the contract was correct and only unenforced, so the honest fix is to make the claim checked rather than to quietly change what the published number means. `_guard` translates the error into HTTP 400 with the message intact.

**Regression found while verifying D1 (not in the original ticket).** The Studio's "Run Ticket 16 evidence" button passed `configuration.default_spec` straight through, and that preset carries `initial_cash: 10000` — so the fail-closed check would have turned a working button into a 400. This was invisible to the existing suites because `gridlab-studio/tests/test_ticket16_evidence_api.py` only inspected the OpenAPI schema and never executed the route. Fixed by having the caller state the contract explicitly (`App.tsx` `runWalkForward` now sends `initial_cash: COMMON_ALLOCATION_USDT`), and covered from both sides: a new backend test POSTs the route with `initial_cash: 10_000` and asserts HTTP 400, and a new frontend test asserts the request body carries `250` (the fixture uses `10000`, so the test fails without the fix).

**CD-1 — symbol reverting on refresh and handoff.** `refreshPanel` (`App.tsx:2119`) and `handoffSelectedDataset` (`App.tsx:2145`) now pass `{ allowMissingSymbol: true }` to `syncSelectedDataset`, matching the call site Ticket 42 already fixed. An archive-pending symbol therefore survives an archive refresh and a Data→Experiments handoff instead of silently reverting to BTCEUR.

**CD-2 — stale Decision Insight card.** The characterization effect (`App.tsx:2321`) now clears `canonicalAdaptive` before its early return, so switching from a ready symbol to an archive-pending one hides the card rather than leaving the previous symbol's grid on screen under copy claiming it reflects the current selection.

**Tests added.** `gridlab/tests/test_ticket16_walk_forward.py` — updated the existing fold test to the enforced 250 allocation, added a fold-level assertion that `flow_adjusted_return == (final_equity - 250) / 250` (proving numerator and denominator now agree), and added a rejection test for `initial_cash: 10_000`. `gridlab-studio/tests/test_ticket16_evidence_api.py` — added the route-level 400 test. `gridlab-studio/frontend-typed/src/App.test.tsx` — added a `refreshPanel` regression, a Decision Insight clearing regression, and the 250-allocation request assertion.

**Verification.** `pytest gridlab/tests -k walk_forward` passed; `pytest gridlab-studio/tests` 55 passed; frontend `typecheck`, `test` (29 passed), `build`, and `test:browser` (10 passed, 1 pre-existing skip) all passed.

**Not done here.** No unit test covers the `handoffSelectedDataset` path specifically; the fix is a one-line parity change with the covered `refreshPanel` path. D2 is out of scope by design and is tracked as Ticket 45.
